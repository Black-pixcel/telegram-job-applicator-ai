"""Single durable ledger outside the replaceable history. No prompt, key or response text."""
from decimal import Decimal
import logging
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .process import identify
from .quotas import counters, scopes
from ..util import canonical, read_json


@dataclass(frozen=True)
class Denied:
    reason: str
    until: float | None = None
    detail: str = ""


class Ledger:
    def __init__(self, config, wall=time.time, monotonic=time.monotonic):
        self.ai = config.ai
        self.path = Path(config.data_dir) / "ai-usage.sqlite3"
        self.clock = monotonic
        self.origin = wall() - monotonic()

    def now(self):
        return self.origin + self.clock()

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("Недопустимый файл учёта ИИ")
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                id TEXT PRIMARY KEY, at REAL, run TEXT, profile TEXT, provider TEXT, quota_group TEXT,
                model TEXT, operation TEXT, reasoning TEXT, retry INT, items INT, tokens INT, pid INT,
                state TEXT, billing TEXT, amount TEXT, reserve TEXT, info TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS usage_time ON attempts(at)")
            db.execute("CREATE INDEX IF NOT EXISTS usage_run ON attempts(run)")
            db.execute("CREATE INDEX IF NOT EXISTS usage_state ON attempts(state)")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                at REAL, run TEXT, provider TEXT, quota_group TEXT, model TEXT,
                operation TEXT, kind TEXT, reason TEXT, until REAL, items INT)""")
            db.execute("CREATE INDEX IF NOT EXISTS event_time ON events(until)")
            checked = {}
            for row in db.execute("SELECT id,pid,info FROM attempts WHERE state IN ('reserved','sent')").fetchall():
                try:
                    stamp = read_json(row["info"]).get("owner_created")
                except (TypeError, ValueError, AttributeError):
                    continue
                if not isinstance(stamp, str) or not stamp:
                    continue  # Legacy attempt without verifiable ownership.
                owner = row["pid"], stamp
                if owner not in checked:
                    checked[owner] = identify(*owner).status
                if checked[owner] in ("gone", "reused"):
                    db.execute("""UPDATE attempts SET state=CASE state WHEN 'reserved' THEN 'unsent' ELSE 'unknown' END
                               WHERE id=? AND state IN ('reserved','sent')""", (row["id"],))
            yield db

    def backup(self):
        from uuid import uuid4
        target = self.path.with_name("ai-usage-" + uuid4().hex + ".sqlite3")
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(target)) as dest:
            src.backup(dest)
            if dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Ошибка копии журнала ИИ")
        return target

    def rows(self, db, run, now):
        return db.execute("""SELECT at,run,provider,quota_group,model,operation,tokens,retry,state,billing,amount
            FROM attempts WHERE state!='unsent' AND (at>=? OR run=? OR (at>=? AND billing='paid')
            OR state IN ('reserved','sent','unknown')) ORDER BY at""",
            (now-26*3600, run, now-32*86400)).fetchall()

    def event(self, request, kind, denial, count):
        route = request.route
        with self.transaction() as db:
            db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (self.now(), request.run_id, route.provider, route.group, route.model,
                        request.operation, kind, denial.reason, denial.until, count))

    def check_quota(self, db, request, now, rows, tokens, retry):
        route, op = request.route, request.operation
        cap = getattr(self.ai, "_period_request_cap", None)
        if cap is not None and db.execute(
                "SELECT count(*) FROM attempts WHERE run=? AND state!='unsent'", (request.run_id,)).fetchone()[0] >= cap:
            return Denied("quota_exhausted", detail="max_requests_per_run")
        for _, _, limit in scopes(self.ai, route, op):
            if limit.allowed_operations is not None and op not in limit.allowed_operations:
                return Denied("operation_forbidden")
        cooldown = db.execute("""SELECT * FROM events WHERE kind='cooldown' AND until>? AND
            ((reason IN ('quota_exhausted','authentication','rate_limit','invalid_api_key','permission_denied')
            AND quota_group=?) OR (reason NOT IN ('quota_exhausted','authentication','rate_limit',
            'invalid_api_key','permission_denied') AND model=?)) ORDER BY until DESC LIMIT 1""",
            (now, route.group, route.model)).fetchone()
        if cooldown:
            return Denied(cooldown["reason"], cooldown["until"])
        blocked = [c for c in counters(self.ai, route, op, request.run_id, now, rows, tokens, retry)
                   if c["blocked"]]
        if blocked:
            worst = max(blocked, key=lambda c: c["next_at"] or float("inf"))
            return Denied("quota_exhausted", worst["next_at"], worst["limit"])

    def sent(self, request_id):
        with self.transaction() as db:
            if db.execute("UPDATE attempts SET state='sent' WHERE id=? AND state='reserved'",
                          (request_id,)).rowcount != 1:
                raise RuntimeError("Нет действующего резерва ИИ")

    def release(self, request_id):
        with self.transaction() as db:
            db.execute("UPDATE attempts SET state='unsent' WHERE id=? AND state='reserved'", (request_id,))

    def reserve(self, req, inputs, retry=False, *, requested=None, reason=None, switches=0, switched=False):
        from .costs import balances, quote
        route, op = req.route, req.operation
        with self.transaction() as db:
            now = self.now()
            billing, amount, error = quote(self.ai, route, op, inputs, req.max_output_tokens, now)
            if error:
                return Denied(error)
            if db.execute("SELECT 1 FROM attempts WHERE id=?", (req.request_id,)).fetchone():
                return Denied("duplicate_request")
            rows = self.rows(db, req.run_id, now) if (billing=="paid" or
                any(scopes(self.ai,route,op))) else []
            tokens = inputs + req.max_output_tokens
            denial = self.check_quota(db, req, now, rows, tokens, retry)
            if denial:
                return denial
            warnings = []
            if billing == "paid":
                for balance in balances(self.ai.budgets, rows, req.run_id, now, route, op):
                    if amount > Decimal(balance["remaining"]):
                        return Denied("budget_exhausted", detail=balance["period"])
                    used = Decimal(balance["used"])
                    for threshold in self.ai.budgets.thresholds:
                        mark = Decimal(balance["maximum"])*threshold/100
                        if used < mark <= used+amount:
                            warnings.append((balance["name"],balance["period"],threshold))
            tariff = self.ai.tariffs.get(route.model) if billing != "subscription" else None
            for name, period, threshold in warnings:
                logging.getLogger(__name__).warning("ИИ · с резервом достигнут порог %s%% · %s · %s",
                                                    threshold, name, period)
            info = dict(owner_created=identify(os.getpid()).detail, inputs=inputs, outputs=req.max_output_tokens, requested=(requested or route).public(),
                        route=route.public(), reason=reason, switches=switches, switched=switched,
                        tariff=tariff.model_dump(mode="json", exclude_none=True) if tariff else None)
            value = str(amount) if amount is not None else None
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (req.request_id, now, req.run_id, self.ai.default_profile, route.provider,
                        route.group, route.model, op, req.reasoning, int(retry), len(req.items), tokens,
                        os.getpid(), "reserved", billing, value, value, canonical(info)))

    def finish(self, req, response, error=None, duration=0):
        from .costs import Tariff
        with self.transaction() as db:
            row = db.execute("SELECT * FROM attempts WHERE id=?", (req.request_id,)).fetchone()
            if not row or row["state"] != "sent":
                return
            info = read_json(row["info"])
            usage = {k:v for k,v in (response.usage or {}).items() if type(v) is int and v >= 0 and k in
                     ("input_tokens","output_tokens","cached_input_tokens","reasoning_output_tokens",
                      "cache_write_tokens","total_tokens")}
            complete = "input_tokens" in usage and "output_tokens" in usage
            tokens = usage["input_tokens"] + usage["output_tokens"] if complete else row["tokens"]
            tokens = max(tokens, usage.get("total_tokens", 0))
            state, amount = "finished", row["amount"]
            actual = response.actual_model
            if row["billing"] == "paid":
                price = Tariff.model_validate(info["tariff"]).price(usage)
                if (price is None or response.estimated_usage or
                    error and error.kind in ("timeout","cancelled","interrupted","transport") or
                    complete and tokens > usage["input_tokens"]+usage["output_tokens"] or
                    actual and actual not in (row["model"], row["model"].partition("/")[2])):
                    state = "unknown"
                    if price is not None:
                        amount = str(max(price, Decimal(amount)))
                else:
                    state, amount = "estimated", str(price)
            if state == "unknown":
                tokens = max(tokens, row["tokens"])
            info.update(usage=usage, duration=round(duration, 4), actual=actual,
                        error=error.kind if error else None, response_received=bool(response.raw_answer is not None
                        or response.structured is not None or usage), estimated_usage=response.estimated_usage,
                        overrun=bool(amount and Decimal(amount)>Decimal(row["reserve"])))
            if info["overrun"]:
                logging.getLogger(__name__).warning("Расход ИИ превысил резерв · %s · %s USD вместо %s",
                                                    req.request_id, amount, row["reserve"])
            db.execute("UPDATE attempts SET state=?,amount=?,tokens=?,info=? WHERE id=?",
                       (state, amount, tokens, canonical(info), req.request_id))
            if error:
                reason = {"quota":"quota_exhausted","auth":"authentication"}.get(error.kind,error.kind)
                seconds = error.retry_after or (3600 if reason in ("quota_exhausted","authentication",
                    "invalid_api_key","permission_denied","unsupported_model","unsupported_parameter") else 0)
                if seconds:
                    now = self.now()
                    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                               (now, req.run_id, row["provider"], row["quota_group"], row["model"],
                                row["operation"], "cooldown", reason, now+seconds, row["items"]))
            return info | dict(state=state, reserve=row["reserve"], amount=amount)

    def result(self, request_id, accepted, components, failures):
        with self.transaction() as db:
            db.execute("""UPDATE attempts SET info=json_set(info, '$.accepted',?, '$.components',?,
                        '$.failures',?) WHERE id=?""", (accepted, components, failures, request_id))

    def reconcile(self, request_id, amount):
        from .costs import money
        with self.transaction() as db:
            row = db.execute("""SELECT * FROM attempts WHERE id=? AND billing='paid'
                              AND state IN ('unknown','estimated')""", (request_id,)).fetchone()
            if not row:
                raise ValueError("Нет такого несверенного платного запроса")
            info = read_json(row["info"])
            total = money(amount)
            info.update(previous_amount=row["amount"], reconciled_at=self.now(),
                        overrun=total>Decimal(row["reserve"]))
            db.execute("UPDATE attempts SET state='confirmed',amount=?,info=? WHERE id=?",
                       (str(total), canonical(info), request_id))

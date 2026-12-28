"""Durable state shared by the two outbound workers and offline reports."""

from .telegram_sources import LABELS, source_actions
from .util import canonical

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbound_actions(
    id TEXT PRIMARY KEY,
    transport TEXT NOT NULL CHECK(transport IN ('telegram','email')),
    kind TEXT NOT NULL CHECK(kind IN ('apply','unsubscribe','membership','availability','block','unblock')),
    vacancy_id TEXT REFERENCES vacancies(id),
    source_id TEXT REFERENCES channels(id),
    contact TEXT NOT NULL,
    status TEXT NOT NULL,
    created REAL NOT NULL,
    started REAL,
    finished REAL,
    available REAL NOT NULL DEFAULT 0,
    dry_run INTEGER NOT NULL CHECK(dry_run IN (0,1)),
    fingerprint TEXT,
    review_version INTEGER,
    filename TEXT,
    subject TEXT,
    account TEXT,
    peer TEXT,
    message_id TEXT UNIQUE,
    remote_message TEXT,
    remote_thread TEXT,
    letter_message TEXT,
    attachment_message TEXT,
    write_step TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    generation TEXT,
    reconcile_requested INTEGER NOT NULL DEFAULT 0,
    CHECK ((kind='apply' AND vacancy_id IS NOT NULL AND source_id IS NULL)
        OR (kind!='apply' AND transport='telegram' AND vacancy_id IS NULL AND source_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS outbound_vacancy_reserved ON outbound_actions(vacancy_id)
    WHERE status IN ('queued','waiting','held','checking_history','sending','sent','partial_sent','delivery_unknown')
    AND vacancy_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS outbound_source_reserved ON outbound_actions(source_id,coalesce(account,''))
    WHERE status IN ('queued','waiting','held','checking_history','sending','delivery_unknown') AND source_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS outbound_queue ON outbound_actions(transport,status,created);
CREATE INDEX IF NOT EXISTS outbound_recipient ON outbound_actions(transport,account,peer,status);
CREATE UNIQUE INDEX IF NOT EXISTS outbound_recipient_written ON outbound_actions(transport,account,peer)
    WHERE kind='apply' AND dry_run=0 AND status IN ('sending','sent','partial_sent','delivery_unknown');
CREATE TABLE IF NOT EXISTS letter_edits(
    vacancy_id TEXT PRIMARY KEY REFERENCES vacancies(id), body TEXT NOT NULL,
    version INTEGER NOT NULL, fact_id TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS application_batches(
    id TEXT PRIMARY KEY, created REAL NOT NULL, confirmed REAL NOT NULL,
    policy TEXT NOT NULL CHECK(policy IN ('today','later')), deadline REAL,
    state TEXT NOT NULL CHECK(state IN ('active','paused','cancelled'))
);
CREATE TABLE IF NOT EXISTS application_items(
    batch TEXT REFERENCES application_batches(id), vacancy_id TEXT NOT NULL,
    title TEXT NOT NULL, transport TEXT, contact TEXT, reason TEXT,
    action TEXT UNIQUE REFERENCES outbound_actions(id), PRIMARY KEY(batch,vacancy_id)
);
CREATE TABLE IF NOT EXISTS outbound_transport(
    transport TEXT PRIMARY KEY,
    paused TEXT,
    available REAL NOT NULL DEFAULT 0,
    last_write REAL,
    last_kind TEXT,
    last_delay REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS outbound_writes(
    id INTEGER PRIMARY KEY,
    action TEXT NOT NULL REFERENCES outbound_actions(id),
    transport TEXT NOT NULL,
    kind TEXT NOT NULL,
    started REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outbound_daily ON outbound_writes(transport,kind,started);
CREATE TABLE IF NOT EXISTS outbound_events(
    id INTEGER PRIMARY KEY,
    action TEXT NOT NULL REFERENCES outbound_actions(id),
    status TEXT NOT NULL,
    at REAL NOT NULL,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS telegram_source_state(
    account TEXT NOT NULL, source_id TEXT NOT NULL,
    manual INTEGER NOT NULL DEFAULT 0 CHECK(manual IN (0,1)),
    blocked INTEGER CHECK(blocked IN (0,1)),
    availability TEXT NOT NULL DEFAULT 'unknown',
    updated REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(account,source_id)
);
CREATE TABLE IF NOT EXISTS telegram_membership(
    source_id TEXT PRIMARY KEY REFERENCES channels(id),
    status TEXT NOT NULL,
    updated REAL NOT NULL,
    left_at REAL,
    excluded INTEGER NOT NULL CHECK(excluded IN (0,1))
);
CREATE TABLE IF NOT EXISTS telegram_account_membership(
    account TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES channels(id),
    status TEXT NOT NULL,
    updated REAL NOT NULL,
    left_at REAL,
    excluded INTEGER NOT NULL CHECK(excluded IN (0,1)),
    PRIMARY KEY(account,source_id)
);
CREATE TABLE IF NOT EXISTS outbound_resume_blobs(
    sha256 TEXT PRIMARY KEY,
    content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS outbound_snapshots(
    action TEXT NOT NULL REFERENCES outbound_actions(id),
    revision INTEGER NOT NULL,
    metadata TEXT NOT NULL,
    resume_sha256 TEXT NOT NULL REFERENCES outbound_resume_blobs(sha256),
    PRIMARY KEY(action,revision)
);
CREATE TABLE IF NOT EXISTS outbound_network_writes(
    id INTEGER PRIMARY KEY,
    action TEXT NOT NULL REFERENCES outbound_actions(id),
    snapshot_revision INTEGER,
    step TEXT NOT NULL,
    started REAL NOT NULL,
    FOREIGN KEY(action,snapshot_revision) REFERENCES outbound_snapshots(action,revision)
);
CREATE TABLE IF NOT EXISTS outbound_write_receipts(
    network_write INTEGER PRIMARY KEY REFERENCES outbound_network_writes(id),
    remote_id TEXT NOT NULL,
    confirmed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outbound_network_action ON outbound_network_writes(action);
CREATE INDEX IF NOT EXISTS outbound_network_daily ON outbound_network_writes(started);
CREATE INDEX IF NOT EXISTS outbound_recent ON outbound_actions(created DESC);
"""

RESERVED = ('queued','waiting','held','checking_history','sending','sent','partial_sent','partial_closed','delivery_unknown')
PENDING = ('queued','waiting','held')
# Walk backwards from the canonical ID to include actions created before a merge.
VACANCY_ACTIONS = """
WITH RECURSIVE ids(id) AS (
    SELECT ? UNION SELECT a.alias FROM vacancy_aliases a JOIN ids ON a.canonical_id=ids.id
)
SELECT * FROM outbound_actions WHERE vacancy_id IN ids ORDER BY created DESC,rowid DESC
"""


def vacancy_actions(store, vacancy):
    return store.db.execute(VACANCY_ACTIONS, (store.resolve_vacancy(vacancy),))


def memberships(db, account=None):
    if not account:
        return {}
    return {row["source_id"]: dict(row) for row in db.execute(
        "SELECT * FROM telegram_account_membership WHERE account=?", (account,)
    )}


def public_action(row):
    data = {key: row[key] for key in (
        "id", "transport", "kind", "vacancy_id", "source_id", "contact", "status", "created",
        "started", "finished", "available", "dry_run", "filename", "subject", "error",
    )}
    data["account"] = row["account"]
    data["partial"] = bool(row["letter_message"] and not row["attachment_message"] and row["status"] != "sent")
    if row["kind"] == "apply" and row["remote_message"]:
        data["remote_message"] = row["remote_message"]
    if row["remote_thread"] and row["account"] and row["transport"] == "email":
        from urllib.parse import quote
        data["link"] = "https://mail.google.com/mail/u/" + quote(row["account"], safe="") + "/#all/" + quote(
            row["remote_thread"], safe="")
    elif row["transport"] == "telegram" and row["peer"] and row["kind"] == "apply":
        data["link"] = "tg://user?id=" + row["peer"]
    data["can_retry"] = row["status"] in {
        "failed", "cancelled", "auth_required", "rate_limited", "partial_sent"
    } and (row["kind"] != "apply" or bool(row["fingerprint"])) and (
        row["status"] != "partial_sent" or row["write_step"] == "file_rejected"
    )
    data["can_cancel"] = row["status"] in (*PENDING, "checking_history")
    data["can_reconcile"] = row["status"] in {"delivery_unknown", "partial_sent"}
    data["can_finish_partial"] = row["status"] == "partial_sent"
    data["can_confirm"] = row["kind"] == "apply" and data["can_reconcile"]
    return data


def application_summaries(store, vacancy=None, *, scope=None):
    if vacancy:
        scope = [vacancy]
    if scope is not None:
        rows = store.db.execute("""
            WITH RECURSIVE ids(id,canonical_id) AS (
                SELECT value,value FROM json_each(?) UNION
                SELECT a.alias,ids.canonical_id FROM vacancy_aliases a JOIN ids ON a.canonical_id=ids.id
            )
            SELECT a.*,ids.canonical_id FROM ids JOIN outbound_actions a ON a.vacancy_id=ids.id
            ORDER BY a.created DESC,a.rowid DESC
        """, (canonical(scope),))
        aliases = {}
    else:
        rows = store.db.execute("SELECT * FROM outbound_actions WHERE kind='apply' ORDER BY created DESC,rowid DESC")
        aliases = dict(store.db.execute("SELECT alias,canonical_id FROM vacancy_aliases"))
    found = {}
    for row in rows:
        key = row["canonical_id"] if scope is not None else row["vacancy_id"]
        if key in aliases:
            key = store.resolve_vacancy(key)
        old = found.get(key)
        if old is None or (old["status"] not in RESERVED and row["status"] in RESERVED):
            found[key] = public_action(row)
    return found


def source_summaries(db, account=None):
    if not account:
        return {}
    result = memberships(db, account)
    for row in db.execute("""SELECT s.*,coalesce(m.source_type,'unknown') AS source_type FROM telegram_source_state s
            JOIN channels c ON c.id=s.source_id LEFT JOIN source_metadata m ON m.channel_id=c.id WHERE s.account=?""", (account,)):
        item = result.setdefault(row["source_id"], {})
        item.update(manual=bool(row["manual"]), blocked=row["blocked"], availability=row["availability"],
                    source_type=row["source_type"], source_type_label=LABELS[row["source_type"]])
        if row["blocked"] and row["availability"] != "deleted":
            item["status"] = "blocked"
        elif row["availability"] in {"deleted", "unavailable", "check_error"} or (
                row["source_id"].startswith("u:") and row["availability"] == "available"):
            item["status"] = row["availability"]
    for row in db.execute("""
        SELECT * FROM (
            SELECT a.*,row_number() OVER (PARTITION BY source_id ORDER BY
                (status IN ('queued','waiting','held','checking_history','sending','delivery_unknown')) DESC,
                created DESC,rowid DESC) AS n
            FROM outbound_actions a WHERE source_id IS NOT NULL AND account=?
        ) WHERE n=1 ORDER BY source_id
    """, (account,)):
        item = result.setdefault(row["source_id"], {})
        item.setdefault("action", public_action(row))
    for item in result.values():
        if "source_type" in item:
            item["actions"] = source_actions(item["source_type"], item.get("status"))
    return result

"""Local limits. Each matching scope applies to the same physical attempt."""
from datetime import datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False)


Name = Annotated[str, Field(pattern=r"^[\w.-]{1,80}$")]
Count = Annotated[int, Field(ge=0)]
PROVIDERS = {"codex", "gemini", "openai", "anthropic", "openrouter", "deepseek", "ollama", "ollama_chat"}


class Limits(Strict):
    rpm: Count | None = None
    tpm: Count | None = None
    rpd: Count | None = None
    tpd: Count | None = None
    max_concurrent_requests: Count | None = None
    max_requests_per_run: Count | None = None
    max_tokens_per_run: Count | None = None
    max_requests_per_hour: Count | None = None
    max_tokens_per_hour: Count | None = None
    max_retries_per_run: Count | None = None
    allowed_operations: list[Name] | None = None
    reset_timezone: str = "UTC"
    reset_at: str = Field("00:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    day_window: Literal["calendar", "rolling"] = "calendar"

    @model_validator(mode="after")
    def valid_zone(self):
        try:
            ZoneInfo(self.reset_timezone)
        except ZoneInfoNotFoundError:
            raise ValueError("Неизвестный часовой пояс квоты") from None
        return self

    def day(self, now):
        if self.day_window == "rolling":
            return now - 86400, None
        local = datetime.fromtimestamp(now, ZoneInfo(self.reset_timezone))
        hour, minute = map(int, self.reset_at.split(":"))
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
        if start.timestamp() > now:
            start -= timedelta(days=1)
        return start.timestamp(), (start + timedelta(days=1)).timestamp()


class Group(Limits):
    provider: Name


def scopes(ai, route, operation):
    for key, value in (("provider", route.provider), ("quota_group", route.group),
                       ("model", route.model), ("operation", operation)):
        limit = getattr(ai, key + "s").get(value)
        if limit:
            yield key, value, limit


def counters(ai, route, operation, run, now, rows, tokens=0, retry=False):
    """Yield counters and the earliest known recovery time for a proposed request."""
    for key, value, limit in scopes(ai, route, operation):
        subset = [r for r in rows if r[key] == value]
        day, reset = limit.day(now)
        for name, seconds in (("rpm", 60), ("tpm", 60), ("max_requests_per_hour", 3600),
                              ("max_tokens_per_hour", 3600), ("rpd", 86400), ("tpd", 86400),
                              ("max_requests_per_run", 0), ("max_tokens_per_run", 0),
                              ("max_retries_per_run", 0), ("max_concurrent_requests", 0)):
            cap = getattr(limit, name)
            if cap is None:
                continue
            if seconds:
                cutoff = day if seconds == 86400 else now - seconds
                if seconds==86400 and reset:
                    selected = [r for r in subset if r["at"] >= cutoff]
                else:
                    selected = [r for r in subset if r["at"] > cutoff]
            elif name == "max_concurrent_requests":
                selected = [r for r in subset if r["state"] in ("reserved", "sent")]
            else:
                selected = [r for r in subset if r["run"] == run]
            field = "tokens" if name.startswith("t") or "_tokens_" in name else (
                "retry" if name == "max_retries_per_run" else None)
            adding = tokens if field == "tokens" else int(retry) if field else 1
            weights = [r[field] if field else 1 for r in selected]
            used = sum(weights)
            needed = used + adding - cap
            until = None
            if seconds and needed > 0 and adding <= cap:
                for row, weight in zip(selected, weights):
                    needed -= weight
                    if needed <= 0:
                        until = reset if seconds == 86400 and reset else row["at"] + seconds
                        break
            yield dict(scope=key, name=value, limit=name, maximum=cap, used=used,
                       remaining=max(0, cap-used), blocked=bool(adding and used + adding > cap),
                       next_at=until)

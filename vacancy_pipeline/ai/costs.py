"""USD only. All configured rates are explicit user estimates, never invoices."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .quotas import Strict

ZERO = Decimal(0)


def money(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Ожидается сумма USD") from None
    if not result.is_finite() or result < 0 or result > 10**9 or result.as_tuple().exponent < -15:
        raise ValueError("Недопустимая сумма USD")
    return result


class Tariff(Strict):
    billing: Literal["free", "paid"]
    currency: Literal["USD"] = "USD"
    unit: Literal[1, 1000, 1000000] = 1000000
    source: Literal["manual", "provider", "catalog"] = "manual"
    as_of: str
    valid_until: str | None = None
    up_to_input_tokens: int | None = Field(None, gt=0)
    input: Decimal | None = None
    output: Decimal | None = None
    cached: Decimal | None = None
    cache_write: Decimal | None = None
    reasoning: Decimal | None = None

    @field_validator("unit",mode="before")
    @classmethod
    def check_unit(cls,value):
        if type(value) is not int:
            raise ValueError("Единица тарифа должна быть целым числом")
        return value

    @field_validator("input", "output", "cached", "cache_write", "reasoning", mode="before")
    @classmethod
    def parse(cls, v):
        return None if v is None else money(v)

    @model_validator(mode="after")
    def validate_rate(self):
        start = date.fromisoformat(self.as_of)
        if self.valid_until and date.fromisoformat(self.valid_until) < start:
            raise ValueError("Период тарифа задан неверно")
        if self.billing == "paid" and not (self.input and self.output):
            raise ValueError("Укажите положительную цену входа и выхода")
        if self.billing == "free" and any((self.input, self.output, self.cached, self.cache_write, self.reasoning)):
            raise ValueError("Бесплатный тариф несовместим с ценой")
        return self

    def price(self, usage, *, reserve=False):
        if self.billing == "free":
            return ZERO
        inp, out = usage.get("input_tokens"), usage.get("output_tokens")
        if inp is None or out is None or self.up_to_input_tokens and inp > self.up_to_input_tokens:
            return None
        maximum_input = max(self.input, self.cached or ZERO, self.cache_write or ZERO)
        maximum_output = max(self.output, self.reasoning or ZERO)
        if reserve:
            return (maximum_input * inp + maximum_output * out) / self.unit
        cached = usage.get("cached_input_tokens", 0)
        written = usage.get("cache_write_tokens", 0)
        thinking = usage.get("reasoning_output_tokens", 0)
        if cached + written > inp or thinking > out:
            return None
        def rate(value, default):
            return default if value is None else value
        # Subsets are already included. Missing details use the higher applicable rate.
        base = maximum_input if "cache_write_tokens" not in usage or "cached_input_tokens" not in usage else self.input
        completion = maximum_output if "reasoning_output_tokens" not in usage else self.output
        return ((inp-cached-written)*base + cached*rate(self.cached, self.input)
                + written*rate(self.cache_write, self.input) + (out-thinking)*completion
                + thinking*rate(self.reasoning, self.output)) / self.unit


class Caps(Strict):
    max_cost_per_run: Decimal | None = None
    max_cost_per_day: Decimal | None = None
    max_cost_per_week: Decimal | None = None
    max_cost_per_month: Decimal | None = None

    @field_validator("*", mode="before")
    @classmethod
    def amount(cls, v, info):
        return money(v) if info.field_name.startswith("max_cost_") and v is not None else v


class Budgets(Caps):
    currency: Literal["USD"] = "USD"
    mode: Literal["mixed", "free_only", "subscription_only", "paid_allowed"] = "mixed"
    allow_paid_requests: bool = False
    unknown_price_policy: Literal["block"] = "block"
    thresholds: list[Annotated[int, Field(gt=0, le=100)]] = Field(default_factory=lambda: [50,80,90,100])
    margin_percent: int = Field(20, ge=0, le=500)
    providers: dict[str, Caps] = Field(default_factory=dict)
    models: dict[str, Caps] = Field(default_factory=dict)
    operations: dict[str, Caps] = Field(default_factory=dict)

    @model_validator(mode="after")
    def paid(self):
        if self.allow_paid_requests and (self.mode in ("free_only", "subscription_only")
                                         or self.max_cost_per_run is None
                                         or self.max_cost_per_day is None):
            raise ValueError("Для оплаты нужны разрешающий режим и бюджеты запуска и дня")
        return self


def periods(now):
    day = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return {"day": day.timestamp(), "week": (day-timedelta(days=day.weekday())).timestamp(),
            "month": day.replace(day=1).timestamp()}


def balances(policy, rows, run, now, route=None, op=None):
    windows = periods(now) | {"run": None}
    rules = [("global", "USD", policy)]
    for key, name in (("provider", route and route.provider), ("model", route and route.model), ("operation", op)):
        rules.extend((key, k, v) for k, v in getattr(policy, key+"s").items() if not name or k == name)
    for key, name, limits in rules:
        for period, start in windows.items():
            maximum = getattr(limits, "max_cost_per_" + period)
            if maximum is None:
                continue
            used = sum((Decimal(r["amount"]) for r in rows if r["billing"] == "paid"
                        and (key == "global" or r[key] == name)
                        and (r["run"] == run if period == "run" else
                             r["at"] >= start or r["state"] in ("unknown","reserved","sent"))), ZERO)
            yield dict(scope=key, name=name, period=period, maximum=str(maximum), used=str(used),
                       remaining=str(max(ZERO, maximum-used)),
                       warning=max((t for t in policy.thresholds if used*100 >= maximum*t), default=None))


def quote(ai, route, operation, inputs, outputs, now):
    from .quotas import scopes
    b = ai.budgets
    if route.backend == "codex":
        return ("subscription", None, None if b.mode != "free_only" else "subscription_forbidden")
    tariff = ai.tariffs.get(route.model)
    if b.mode == "subscription_only":
        return "blocked", None, "api_forbidden"
    if not tariff:
        return "unknown", None, "unknown_price"
    today = datetime.fromtimestamp(now, timezone.utc).date()
    if today < date.fromisoformat(tariff.as_of) or tariff.valid_until and today > date.fromisoformat(tariff.valid_until):
        return "unknown", None, "unknown_price"
    if tariff.billing == "free":
        if not any(l.rpd is not None for _, _, l in scopes(ai, route, operation)):
            return "free", None, "unknown_free_quota"
    elif not b.allow_paid_requests or b.mode == "free_only":
        return "paid", None, "paid_forbidden"
    amount = tariff.price(dict(input_tokens=inputs, output_tokens=outputs), reserve=True)
    if amount is None:
        return tariff.billing, None, "unknown_price"
    return tariff.billing, amount * (100 + b.margin_percent) / 100, None

"""Static operation routes. Credentials are resolved only by the selected backend."""
from typing import Literal

from pydantic import Field, model_validator

from .costs import Budgets, Tariff
from .quotas import Group, Limits, Name, PROVIDERS, Strict

def stages(stage):
    from ..models import DOCUMENT_SCHEMAS
    return ("1A", "1B") if stage == 1 else (*DOCUMENT_SCHEMAS, "claim_repair")



GEMINI = "gemini/gemini-4-hydrogen"
KEYS = {p: p.upper() + "_API_KEY" for p in ("gemini", "openai", "anthropic", "openrouter", "deepseek")}


class Route(Strict):
    quota_group: Name | None = None

    backend: Literal["codex", "litellm"] = "codex"
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")
    reasoning: Literal["minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    thinking_level: Literal["low", "medium", "high", "xhigh"] | None = None
    thinking_budget: int | None = Field(None, gt=0)
    timeout: int | None = Field(None, ge=1, le=3600)
    max_output_tokens: int = Field(gt=0)
    max_context_tokens: int = Field(gt=0)
    temperature: float | None = Field(None, ge=0, le=2)
    response_format: Literal["schema", "json", "text"] = "schema"
    api_key_env: str | None = Field(None, pattern=r"^[A-Z][A-Z0-9_]*_API_KEY$")
    api_base: str | None = Field(None, pattern=r"^https?://(localhost|127\.0\.0\.1|\[::1\]):[0-9]{1,5}(/[a-zA-Z0-9_/-]*)?$")

    @property
    def group(self):
        return self.quota_group or self.provider

    @property
    def provider(self):
        return "codex" if self.backend == "codex" else self.model.partition("/")[0]

    def public(self):
        return self.model_dump(exclude={"api_key_env", "quota_group"}, exclude_none=True) | {"provider": self.provider}

    def checked(self):
        if sum(x is not None for x in (self.reasoning, self.thinking_level, self.thinking_budget)) > 1:
            raise ValueError("Укажите только один параметр reasoning, thinking_level или thinking_budget")
        if self.backend == "codex":
            if (not self.reasoning or self.api_base or self.api_key_env or self.temperature is not None or self.thinking_level
                    or self.thinking_budget or self.reasoning == "minimal" or self.response_format != "schema"):
                raise ValueError("Несовместимые параметры Codex")
            return self
        p = self.provider
        if p not in (*KEYS, "ollama", "ollama_chat") or not self.model.partition("/")[2]:
            raise ValueError("Нужна модель с поддерживаемым префиксом LiteLLM")
        if self.model.split("/", 1)[1].startswith(("/", "http:", "https:")) or ".." in self.model:
            raise ValueError("Недопустимое имя модели")
        if self.api_base or p.startswith("ollama"):
            from urllib.parse import urlsplit
            if self.api_base and not urlsplit(self.api_base).port:
                raise ValueError("Некорректный порт api_base")
            if not self.api_base or p not in ("openai", "ollama", "ollama_chat") or self.api_key_env:
                raise ValueError("Локальному серверу нужен явный api_base без облачного ключа")
        else:
            if self.api_key_env in KEYS.values() and self.api_key_env != KEYS[p]:
                raise ValueError("Ключ принадлежит другому провайдеру")
            self.api_key_env = self.api_key_env or KEYS[p]
        if self.thinking_level and (p != "gemini" or not self.model.startswith(("gemini/gemini-3", "gemini/gemini-4"))):
            raise ValueError("thinking_level доступен для Gemini 3/4")
        if self.thinking_budget and (p != "anthropic" and not self.model.startswith("gemini/gemini-2.5")
                                     or self.thinking_budget >= self.max_output_tokens):
            raise ValueError("Неподдерживаемый thinking_budget для модели или лимита вывода")
        if self.reasoning and (p.startswith("ollama") or self.reasoning == "max" or
                               p == "gemini" and (self.reasoning == "minimal" or not self.model.startswith(("gemini/gemini-3", "gemini/gemini-4")))):
            raise ValueError("Неподдерживаемый reasoning")
        return self


class Profile(Strict):
    defaults: dict = Field(default_factory=dict)
    operations: dict[str, dict] = Field(default_factory=dict)


def builtins():
    gemini = dict(backend="litellm", model=GEMINI, api_key_env="GEMINI_API_KEY")
    levels = {"1A": "low", "1B": "medium", "complex_analysis": "high", "claim_repair": "high"}
    return {"codex": Profile(), "gemini": Profile(defaults=gemini | {"thinking_level": "medium"},
            operations={op: {"thinking_level": level} for op, level in levels.items()}),
            "hybrid": Profile(operations={op: gemini | {"thinking_level": levels.get(op, "medium")}
                                          for op in ("1A", "1B", "letter_only")})}


class Routing(Strict):
    fallback_enabled: bool = False
    allow_cross_provider_fallback: bool = False
    allowed_providers: list[Name] = Field(default_factory=list)
    fallback: dict[Name, list[dict]] = Field(default_factory=dict)
    reasons: list[Literal["quota_exhausted", "rate_limit", "provider_unavailable", "timeout",
                          "unsupported_model", "unsupported_parameter", "context_limit", "output_limit",
                          "invalid_json", "invalid_schema", "validation", "authentication",
                          "budget_exhausted", "unknown_price"]] = Field(default_factory=lambda: ["quota_exhausted"])
    max_switches: int = Field(1, ge=0, le=5)
    retries_before_switch: int = Field(1, ge=0, le=10)
    strategy: Literal["static", "priority", "lowest_estimated_cost", "prefer_free"] = "static"
    on_quota_exhausted: Literal["wait", "defer", "fallback", "stop"] = "defer"
    max_wait_seconds: int = Field(65, ge=0, le=86400)


class Settings(Strict):
    routing: Routing = Field(default_factory=Routing)
    budgets: Budgets = Field(default_factory=Budgets)
    tariffs: dict[str, Tariff] = Field(default_factory=dict)
    quota_groups: dict[Name, Group] = Field(default_factory=dict)
    providers: dict[Name, Limits] = Field(default_factory=dict)
    models: dict[str, Limits] = Field(default_factory=dict)
    operations: dict[Name, Limits] = Field(default_factory=dict)
    default_profile: str = Field("codex", pattern=r"^[\w-]+$")
    profiles: dict[Name, Profile] = Field(default_factory=dict)
    overrides: dict[str, dict] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_fields(self):
        operations = {*stages(1), *stages(2)}
        if (self.providers.keys() | self.budgets.providers.keys()) - PROVIDERS or (
                self.operations.keys() | self.budgets.operations.keys()) - operations:
            raise ValueError("Неизвестный провайдер или операция")
        for key, group in self.quota_groups.items():
            if group.provider not in PROVIDERS or key in PROVIDERS and key != group.provider:
                raise ValueError("Провайдер группы квот не совпадает")
        for rules in (self.quota_groups, self.providers, self.models, self.operations):
            for limit in rules.values():
                if set(limit.allowed_operations or ()) - operations:
                    raise ValueError("Неизвестная операция квоты")
        routing = self.routing
        if routing.fallback.keys()-operations or set(routing.allowed_providers)-PROVIDERS:
            raise ValueError("Неизвестная операция или провайдер fallback")
        if not routing.fallback_enabled and (routing.strategy != "static" or routing.on_quota_exhausted=="fallback"):
            raise ValueError("Сначала разрешите резервные маршруты")
        for chain in routing.fallback.values():
            for item in chain:
                if not item.get("model") or not item.get("backend"):
                    raise ValueError("Для резерва явно задайте backend и model")
                Route.model_validate({"max_output_tokens":10000, "max_context_tokens":120000} | item)
        # Even inactive profiles are present in effective configuration snapshots.
        blocks = list(self.overrides.values())
        for profile in self.profiles.values():
            if profile.operations.keys() - (operations|{"complex_analysis","retry_analysis","retry_document"}):
                raise ValueError("Неизвестная операция профиля")
            blocks.extend([profile.defaults, *profile.operations.values()])
        for block in blocks:
            Route.model_validate({"model": "placeholder", "max_output_tokens": 1, "max_context_tokens": 1} | block)
        return self

    def selected(self):
        profile = (builtins() | self.profiles).get(self.default_profile)
        if not profile:
            raise ValueError("Неизвестный профиль ИИ")
        allowed = {*stages(1), *stages(2), "complex_analysis", "retry_analysis", "retry_document"}
        if (self.overrides.keys() | profile.operations.keys()) - allowed:
            raise ValueError("Неизвестная операция ИИ")
        return profile

    def route(self, codex, stage, operation, retry=False, complex_analysis=False):
        profile = self.selected()
        model, effort = codex.operation(stage, retry=retry, complex_analysis=complex_analysis or operation == "1B")
        names = [operation]
        if stage == 1 and complex_analysis:
            names.append("complex_analysis")
        if retry:
            names.append("retry_analysis" if stage == 1 else "retry_document")
        values = {}
        for update in [profile.defaults, *(source.get(name, {}) for source in (profile.operations, self.overrides)
                                           for name in names)]:
            if (update.get("backend", values.get("backend", "codex")) != values.get("backend", "codex")
                    or "model" in update and "model" in values and
                    update["model"].split("/")[0] != values["model"].split("/")[0] and
                    values.get("backend") == "litellm"):
                values = {"backend": update.get("backend", values.get("backend", "codex"))}
            for key in ("thinking_level", "thinking_budget", "reasoning"):
                if key in update:
                    for old in ("thinking_level", "thinking_budget", "reasoning"):
                        values.pop(old, None)
                    break
            values.update(update)
        if values.get("backend", "codex") == "codex":
            values.setdefault("model", model)
            values.setdefault("reasoning", effort)
        values.setdefault("max_output_tokens", codex.max_output_tokens)
        values.setdefault("max_context_tokens", codex.max_context_tokens)
        try:
            route = Route.model_validate(values).checked()
            if route.quota_group and (route.group not in self.quota_groups or
                                      self.quota_groups[route.group].provider != route.provider):
                raise ValueError("Неизвестная или несовместимая quota_group")
            return route
        except (TypeError, ValueError) as exc:
            reason = "проверьте имена и значения параметров" if hasattr(exc, "errors") else str(exc)
            raise ValueError(f"Настройки ИИ {operation}: {reason}") from None

    def alternatives(self, codex, op, primary):
        seen = {(primary.backend, primary.model)}
        for item in self.routing.fallback.get(op, []):
            route = Route.model_validate(dict(max_context_tokens=codex.max_context_tokens,
                                              max_output_tokens=codex.max_output_tokens) | item).checked()
            identity = (route.backend, route.model)
            if identity in seen:
                raise ValueError("Цикл резервных маршрутов")
            seen.add(identity)
            if route.quota_group and (route.group not in self.quota_groups or
                                      self.quota_groups[route.group].provider != route.provider):
                raise ValueError("Неверная группа резерва")
            if route.provider not in self.routing.allowed_providers or (
                    route.provider != primary.provider and not self.routing.allow_cross_provider_fallback):
                raise ValueError("Передача данных резервному провайдеру не разрешена")
            yield route

    def validate_routes(self, codex):
        known = {GEMINI, codex.model}
        for stage in (1, 2):
            for name, primary in self.routes(codex, stage).items():
                known.add(primary.model)
                known.update(r.model for r in self.alternatives(codex, name.split(".")[0], primary))
        for profile in self.profiles.values():
            for block in (profile.defaults, *profile.operations.values()):
                if "model" in block:
                    known.add(block["model"])
                if "quota_group" in block and block["quota_group"] not in self.quota_groups:
                    raise ValueError("Неизвестная группа квот")
        if (self.models.keys() | self.tariffs.keys() | self.budgets.models.keys()) - known:
            raise ValueError("Неизвестная модель в тарифах или ограничениях")

    def routes(self, codex, stage):
        return {op + (".complex" if complex_ else "") + (".retry" if retry else ""):
                self.route(codex, stage, op, retry, complex_)
                for op in stages(stage) for complex_ in ((False, True) if stage == 1 else (False,))
                for retry in (False, True)}

"""Synchronous LiteLLM adapter. No scheduling, fallback or business validation."""
import json
import os
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from vacancy_pipeline.ai.base import AIError, AIResponse
from .process import communicate, launch
from vacancy_pipeline.util import canonical, read_json

INSTALL = "python -m pip install litellm==1.114.2"
FATAL = {"invalid_api_key", "permission_denied", "unsupported_parameter", "invalid_schema"}


def parameters(request):
    route = request.route
    params = dict(model=route.model, timeout=request.timeout, max_tokens=request.max_output_tokens,
                  num_retries=0, drop_params=False, stream=False)
    if route.api_base:
        params.update(api_base=route.api_base, api_key="local")
    if route.temperature is not None:
        params["temperature"] = route.temperature
    if route.reasoning or route.thinking_level:
        params["reasoning_effort"] = route.reasoning or route.thinking_level
    if route.thinking_budget:
        params["thinking"] = {"type": "enabled", "budget_tokens": route.thinking_budget}
    body = request.text
    if route.response_format == "schema":
        params["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "response", "strict": True, "schema": request.schema}}
    else:
        if route.response_format == "json":
            params["response_format"] = {"type": "json_object"}
        body = "Return only JSON conforming to this schema: " + canonical(request.schema) + "\n" + body
    return params | {"messages": [{"role": "user", "content": body}]}


def worker(request, params):
    with TemporaryDirectory(prefix="job-litellm-") as cwd:
        env = {"HOME": cwd, "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False",
               "LITELLM_LOG": "ERROR", "LANG": "en_US.UTF-8"}
        wire = SimpleNamespace(text=canonical(params), timeout=request.timeout, stop=request.stop,
                               max_output_bytes=request.max_output_bytes)
        if os.name == "nt":
            env.update(SYSTEMROOT=os.environ["SYSTEMROOT"], TEMP=cwd, TMP=cwd, USERPROFILE=cwd)
        proc = launch([sys.executable, "-I", str(Path(__file__).with_name("litellm_worker.py"))],
                                env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        out, _, problem = communicate(proc, wire, time.monotonic())
        if problem or proc.returncode:
            return {"error": problem or "transport"}
        return read_json(out.decode())


class LiteLLMBackend:
    compact_fact_ids = True

    def __init__(self, environment):
        try:
            dist = metadata.distribution("litellm")
        except metadata.PackageNotFoundError:
            raise AIError("unsupported_config", "Установите LiteLLM: " + INSTALL) from None
        self.version = "litellm/" + dist.version
        self.environment = environment
        path = Path(dist.locate_file("litellm/model_prices_and_context_window_backup.json"))
        self.catalog = json.loads(path.read_bytes()) if path.is_file() else {}

    def check(self, route):
        if route.api_key_env and not self.environment.get(route.api_key_env, "").strip():
            raise AIError("unsupported_config", "Не задана переменная " + route.api_key_env)
        info = {} if route.api_base else self.catalog.get(route.model, {})
        if info.get("supports_response_schema") is False and route.response_format == "schema":
            raise AIError("unsupported_parameter", "Модель не поддерживает JSON Schema", fatal=True)
        if ((route.reasoning or route.thinking_level or route.thinking_budget) and info.get("supports_reasoning") is False
                or (route.reasoning or route.thinking_level) == "xhigh" and not info.get("supports_xhigh_reasoning_effort")):
            raise AIError("unsupported_parameter", "Модель не поддерживает настройку рассуждений", fatal=True)
        return info

    def generate(self, request):
        started = time.monotonic()
        route = request.route
        response = AIResponse(provider=route.provider, metadata={"request_id": request.request_id})
        def fail(kind, delay=None):
            response.duration_seconds = time.monotonic() - started
            status = response.metadata.get("http_status")
            message = f"{route.model}: {kind}" + (f" (HTTP {status})" if status else "")
            if kind == "unsupported_config":
                message += " Проверьте конфигурацию и установку: " + INSTALL
            raise AIError(kind, message, fatal=kind in FATAL, response=response,
                          retry_after=delay) from None

        if request.stop.is_set():
            fail("cancelled")
        self.check(route)
        params = parameters(request)
        secret = self.environment.get(route.api_key_env) if route.api_key_env else None
        if secret:
            if secret in canonical(params):
                fail("unsupported_config")
            params["api_key"] = secret
        try:
            data = worker(request, params)
            if secret and secret in canonical(data):
                fail("permanent_error")
        except (ValueError, OSError, TypeError):
            fail("transport")
        response.duration_seconds = time.monotonic() - started
        if data.get("error"):
            response.metadata.update(http_status=data.get("status"), code=data["error"])
            fail(data["error"], data.get("retry_after"))
        response.provider_request_id = data.get("id")
        response.actual_model = data.get("model")
        usage = data.get("usage") or {}
        response.usage = {k: v for k, v in {
            "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "cache_write_tokens": usage.get("cache_creation_input_tokens"),
            "cached_input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            "reasoning_output_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        }.items() if type(v) is int and v >= 0} or None
        finish = data.get("finish")
        response.metadata["finish_reason"] = finish
        if data.get("refusal") or finish in ("content_filter", "refusal", "safety"):
            fail("refusal")
        limited = finish in ("length", "max_tokens")
        response.finish_reason = "output_limit" if limited else finish or "unknown"
        raw = data.get("content")
        if isinstance(raw, dict):
            raw = canonical(raw)
        if not isinstance(raw, str) or not raw.strip():
            fail("output_limit" if limited else "incomplete_response")
        if request.max_output_bytes and len(raw.encode()) > request.max_output_bytes:
            fail("output_limit")
        response.raw_answer = raw
        try:
            response.structured = read_json(raw)
        except ValueError:
            fail("output_limit" if limited else "invalid_json")
        if not isinstance(response.structured, dict):
            fail("invalid_schema_response")
        return response

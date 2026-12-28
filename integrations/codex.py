"""Codex CLI provider for isolated structured text requests."""

import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .process import capture_helper, communicate, launch, terminate
from vacancy_pipeline.ai.base import AIError, AIResponse
from .system_tools import codex_prefix
from vacancy_pipeline.util import canonical, read_json

DISABLED = (
    "shell_tool", "shell_snapshot", "shell_snapshot_v2", "hooks", "plugins", "remote_plugin",
    "multi_agent", "multi_agent_v2", "request_permissions_tool", "tool_suggest",
    "defer_goal_tools", "skill_mcp_dependency_install", "view_image", "unified_exec",
    "memories", "apps", "goals", "code_mode",
)
FLAGS = (
    "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
    "--strict-config", "--sandbox", "--output-schema", "--json",
)
OVERRIDES = (
    'forced_login_method="chatgpt"', 'approval_policy="never"', 'web_search="disabled"', "mcp_servers={}",
    "project_doc_max_bytes=0", 'shell_environment_policy.inherit="none"',
    'sandbox_workspace_write.network_access=false', 'model_reasoning_summary="none"',
    "otel.log_user_prompt=false", "hide_agent_reasoning=true",
)


def provider_environment(source):
    allow = ("HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
    if os.name == "nt":
        allow += ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")
    env = {key: source[key] for key in allow if key in source}
    home = source.get("CODEX_TEXT_HOME") or source.get("CODEX_HOME")
    if home:
        env["CODEX_HOME"] = str(Path(home).expanduser().resolve())
    return env


def _decode(value):
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value


def _parse_events(stdout, response):
    invalid_line, failure, notice, completed = None, None, None, False
    retained = []
    for number, line in enumerate((stdout or "").splitlines(keepends=True), 1):
        if not line.strip():
            retained.append(line)
            continue
        try:
            event = read_json(line)
            kind = event["type"]
            if completed:
                response.metadata["after_completion"] = True
            if kind == "thread.started":
                response.metadata["thread_id"] = event.get("thread_id")
            if kind in ("turn.started", "turn.completed"):
                response.actual_model = event.get("model") or response.actual_model
                response.provider_request_id = event.get("request_id") or response.provider_request_id
            item = event.get("item", {})
            if kind.startswith("item.") and item.get("type") == "reasoning":
                continue
            if kind == "item.completed" and item.get("type") == "agent_message":
                response.raw_answer = item.get("text")
            elif kind == "turn.completed":
                completed = True
                response.metadata["turn_completed"] = True
                usage = event.get("usage")
                if isinstance(usage, dict):
                    response.usage = usage
            elif kind == "turn.failed":
                failure = event.get("error") or event.get("message") or kind
            elif kind == "error":
                notice = event.get("message") or event.get("error") or kind
        except (AttributeError, TypeError, KeyError, ValueError):
            invalid_line = invalid_line or number
        retained.append(line)
    response.stdout = "".join(retained) if stdout is not None else None
    return invalid_line, failure or (notice if not completed else None)


def _classify(text):
    text = text.casefold()
    if re.search(r"workspace routing discovery timed out|service unavailable|\b50[234]\b|provider unavailable", text):
        return "provider_unavailable", False
    if re.search(r"insufficient_quota|quota exhausted|usage limit reached|out of credits|hit your usage limit", text):
        return "quota", True
    if re.search(r"(\b401\b|\b403\b|unauthori[sz]ed|not logged in|invalid api key|authentication|invalid_grant|token_expired)", text):
        return "auth", True
    if re.search(r"(context.window|context.length|maximum context|input is too long)", text):
        return "context_limit", False
    if re.search(r"(\b429\b|rate.limit|usage.limit|too many requests)", text):
        return "rate_limit", False
    if re.search(r"(model_not_found|unsupported model|model .*not supported|does not exist|model .*unavailable|unknown feature|unknown variant|unexpected argument|failed to load config|error loading config|invalid schema)", text):
        return "unsupported_config", True
    return "transport", False


class CodexBackend:
    compact_fact_ids = True

    def __init__(self, environment, settings):
        self.environment = provider_environment(environment)
        prefix = codex_prefix(self.environment.get("PATH"))
        self.executable = prefix[0] if prefix else None
        self.extra_args = prefix[1:]
        if not self.executable:
            raise AIError("unsupported_config", "Codex CLI отсутствует в PATH", fatal=True)
        self.version = self._probe(["--version"]).splitlines()[-1]
        help_text = self._probe(["exec", "--help"])
        missing = [flag for flag in (*FLAGS, "--model", "--disable") if flag not in help_text]
        features = {line.split()[0] for line in self._probe(["features", "list"]).splitlines() if line.strip()}
        missing.extend(feature for feature in DISABLED if feature not in features)
        if missing:
            raise AIError("unsupported_config", f"CLI не подтверждает параметры изоляции: {', '.join(missing)}",
                          fatal=True)
        catalog = read_json(self._probe(["debug", "models", "--bundled"]))
        self.available_models = {entry["slug"]: entry for entry in catalog["models"]}
        model = next((entry for entry in catalog["models"] if entry["slug"] == settings.model), None)
        if not model:
            raise AIError("unsupported_config", "Модель отсутствует в локальном каталоге Codex", fatal=True)
        efforts = {entry["effort"] for entry in model["supported_reasoning_levels"]}
        if {settings.stage1_reasoning_effort, settings.stage2_reasoning_effort} - efforts:
            raise AIError("unsupported_config", "Локальный каталог не подтверждает выбранные уровни reasoning",
                          fatal=True)
        self.catalog = {"models": [model | {
            "apply_patch_tool_type": None, "experimental_supported_tools": [],
            "include_skills_usage_instructions": False, "include_apps_usage_instructions": False,
            "include_plugin_usage_instructions": False,
        }]}

    def _probe(self, options):
        with TemporaryDirectory(prefix="job-ai-probe-") as directory:
            try:
                probe_environment = {
                    key: value for key, value in self.environment.items()
                    if key not in {"OPENAI_API_KEY", "CODEX_API_KEY"}
                }
                probe_environment["CODEX_HOME"] = directory
                result = capture_helper(
                    [self.executable, *self.extra_args, *options], cwd=directory, env=probe_environment, timeout=15,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise AIError("unsupported_config", "Локальная проверка Codex CLI не завершилась",
                              fatal=True) from exc
        if result.returncode:
            raise AIError("unsupported_config", "Локальная проверка Codex CLI завершилась ошибкой",
                          response=AIResponse(stdout=result.stdout, stderr=result.stderr,
                                              metadata={"returncode": result.returncode, "probe": options}),
                          fatal=True)
        return result.stdout

    def command(self, request, schema_path, catalog_path):
        command = [self.executable, *getattr(self, "extra_args", ()), "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
                   "--ignore-rules", "--strict-config", "--sandbox", "read-only", "--json"]
        for feature in DISABLED:
            command.extend(("--disable", feature))
        for setting in OVERRIDES:
            command.extend(("-c", setting))
        command.extend(("--model", request.model, "-c", "model_reasoning_effort=" + canonical(request.reasoning),
                        "-c", "model_catalog_json=" + canonical(str(catalog_path)),
                        "--output-schema", str(schema_path), "-"))
        return command

    def generate(self, request):
        started = time.monotonic()
        if request.stop.is_set():
            raise AIError("interrupted", "Запрос отменён до запуска")
        with TemporaryDirectory(prefix="job-ai-codex-") as directory:
            cwd = Path(directory)
            schema_path = cwd / "response.schema.json"
            schema_path.write_text(canonical(request.schema), encoding="utf-8")
            catalog_path = cwd / "model-catalog.json"
            catalog_path.write_text(canonical(self.catalog), encoding="utf-8")
            command = self.command(request, schema_path, catalog_path)
            response = AIResponse(provider="codex", metadata={"command": command, "provider_version": self.version})
            try:
                process = launch(
                    command, cwd=cwd, env=self.environment | {"TMPDIR": directory},
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    bufsize=0,
                )
            except OSError as exc:
                raise AIError("process_start_failed", "Не удалось запустить Codex CLI",
                              response=response, fatal=True) from exc
            try:
                self._communicate(process, request, started, response)
            finally:
                if process.poll() is None:
                    terminate(process)
                if result := getattr(process, "stop_result", None):
                    response.metadata["process_stop"] = vars(result)
                response.metadata["returncode"] = process.returncode
                response.duration_seconds = time.monotonic() - started
            return response

    def _communicate(self, process, request, started, response):
        stdout, stderr, problem = communicate(process, request, started)
        response.stderr = _decode(stderr)
        invalid_line, failure = _parse_events(_decode(stdout), response)
        # A complete, successful turn may precede a hung CLI shutdown.
        completed = (problem == "timeout" and response.metadata.get("turn_completed")
                     and not response.metadata.get("after_completion")
                     and not invalid_line and not failure and isinstance(response.raw_answer, str))
        if problem and not completed:
            raise AIError(problem, f"Codex: {problem}", response=response)
        if not completed and (process.returncode or failure):
            error_text = str(failure or response.stderr or "")
            kind, fatal = _classify(error_text)
            if kind == "transport" and process.returncode:
                kind = "process_exit_error"
            retry = re.search(r"retry[- ]after[:= ]+(\d{1,8})\b", error_text, re.I)
            raise AIError(kind, f"Codex завершил запрос с ошибкой ({kind})", response=response,
                          fatal=fatal, retry_after=int(retry[1]) if retry else None)
        if invalid_line:
            raise AIError("invalid_output", f"Невалидный JSONL, строка {invalid_line}", response=response)
        if not isinstance(response.raw_answer, str) or not response.raw_answer.strip():
            raise AIError("invalid_output", "Отсутствует итоговое сообщение Codex", response=response)
        try:
            if request.max_output_bytes and len(response.raw_answer.encode()) > request.max_output_bytes:
                raise AIError("output_limit", "Превышен размер ответа", response=response)
            response.structured = read_json(response.raw_answer)
            if completed:
                response.finish_reason = "timeout_after_completion"
        except ValueError as exc:
            raise AIError("invalid_output", "Итог Codex не является JSON", response=response) from exc

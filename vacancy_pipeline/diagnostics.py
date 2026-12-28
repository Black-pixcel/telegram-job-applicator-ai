"""Private error artifacts and per-attempt timing."""

import logging
import traceback
from dataclasses import replace
from pathlib import Path
from shutil import rmtree

from .external_links import redact_urls
from .util import read_json, write_json, write_text


class Diagnostics:
    def __init__(self, run_path, environment):
        self.root = Path(run_path) / "errors"
        self.inflight = Path(run_path) / ".inflight"
        secret_markers = ("PASSWORD", "TOKEN", "API_KEY", "API_HASH", "STRING_SESSION", "COOKIE", "SECRET")
        self.secrets = sorted(
            {value for key, value in environment.items()
             if len(value) >= 8 and any(marker in key.upper() for marker in secret_markers)},
            key=len, reverse=True,
        )

    def add_secret(self, value):
        if value and value not in self.secrets:
            self.secrets.append(value)
            self.secrets.sort(key=len, reverse=True)

    def redact(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[REDACTED]")
            return redact_urls(value)
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {self.redact(key): self.redact(item) for key, item in value.items()}
        return value

    @staticmethod
    def private_request(request):
        return any(item.get("personal_dialog") for item in request.items)

    def attempt(self, request, attempt, response, details):
        path = self.root / f"stage{request.stage}" / f"{request.request_id}-attempt-{attempt}"
        write_text(path / "request.txt", self.request_text(request))
        write_json(path / "schema.json", request.schema)
        for filename, content in {
            "stdout.jsonl": response.stdout, "stderr.txt": response.stderr,
            "answer.txt": response.raw_answer,
        }.items():
            if content is not None and not self.private_request(request):
                write_text(path / filename, self.redact(content))
        if request.stage == 2:
            ids = request.id_map.get("items", {})
            context = [{"vacancy_id": ids.get(item.get("vacancy_id"), item.get("vacancy_id")),
                        "components": item.get("components"), "mode": item.get("mode")}
                       for item in request.items]
            details = details | {"documents": context}
            trace = details.get("storage_error") or details.get("traceback")
            if trace:
                logging.getLogger(__name__).error("stage2 %s\n%s", self.redact(context), self.redact(trace))
        write_json(path / "diagnostic.json", self.redact(details | {
            "raw_answer_present": response.raw_answer is not None, "stdout_present": response.stdout is not None,
            "stderr_present": response.stderr is not None,
        }))
        return str(path.relative_to(self.root.parent))

    def begin(self, request, jobs):
        path = self.inflight / request.request_id
        write_text(path / "request.txt", self.request_text(request))
        write_json(path / "schema.json", request.schema)
        write_json(path / "diagnostic.json", {
            "stage": request.stage, "request_id": request.request_id, "model": request.model,
            "reasoning": request.reasoning, "timeout": request.timeout,
            "attempts": {job.item_id: job.attempts + 1 for job in jobs},
            "previous_requests": {job.item_id: job.last_request for job in jobs},
            "id_map": request.id_map,
        })

    def request_text(self, request):
        if self.private_request(request):
            return "[PRIVATE]"
        omit = {"professional_profile", "existing_resumes"}
        shared = {key: "[PRIVATE]" if key in omit else value for key, value in request.shared_data.items()}
        items = [
            {**item, "evidence": "[PRIVATE]", "fields": "[PRIVATE]"} if item.get("mode") == "claim_repair" else
            item | {"previous_letter": "[PRIVATE]", "evidence": "[PRIVATE]"} if item.get("previous_letter") else
            item | {"known_existing_resume": "[PRIVATE]"} if item.get("known_existing_resume") else item
            for item in request.items
        ]
        return self.redact(replace(request, shared_data=shared, items=items).text)

    def clear(self, request_id):
        path = self.inflight / request_id
        if path.is_dir():
            rmtree(path)

    def recover(self, requests):
        running = {row["id"] for row in requests}
        result = {}
        for row in requests:
            request_id = row["id"]
            path = self.inflight / request_id
            if not path.is_dir():
                continue
            details = read_json((path / "diagnostic.json").read_text(encoding="utf-8"))
            attempt = max(details["attempts"].values())
            target = self.root / f"stage{row['stage']}" / f"{request_id}-attempt-{attempt}"
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            details.update(state="interrupted", raw_answer_present=False, stdout_present=False,
                           stderr_present=False, message="Процесс завершился до фиксации ответа")
            details["diagnostic"] = str(target.relative_to(self.root.parent))
            if not target.exists():
                write_json(path / "diagnostic.json", details)
                path.rename(target)
            else:
                self.clear(request_id)
            result[request_id] = details
        if self.inflight.is_dir():
            for path in self.inflight.iterdir():
                if path.name not in running and path.is_dir():
                    self.clear(path.name)
        return result

    def operation(self, component, error, context):
        from uuid import uuid4

        path = self.root / component / f"{uuid4().hex}.json"
        details = self.redact({
            "type": type(error).__name__, "error": str(error),
            "traceback": "".join(traceback.format_exception(error)), "context": context,
        })
        if component == "stage2":
            logging.getLogger(__name__).error("stage2 %s %s\n%s", details["type"],
                                              {k: v for k, v in details["context"].items()
                                               if k in {"scope", "vacancy_id", "components", "mode", "component"}},
                                              details["traceback"])
        write_json(path, details)
        return str(path.relative_to(self.root.parent))

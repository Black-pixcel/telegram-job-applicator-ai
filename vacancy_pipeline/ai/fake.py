"""Deterministic, local provider for structural tests and benchmarking."""

import time

from .base import AIResponse
from ..util import canonical


class FakeBackend:
    version = "fake/1"

    def __init__(self, handler=None):
        self.handler = handler or self.default

    # No authentication, network, tools or side effects.
    def generate(self, request):
        start = time.monotonic()
        result = self.handler(request)
        if not isinstance(result, AIResponse):
            result = AIResponse(raw_answer=canonical(result), structured=result)
        result.provider = result.provider or "fake"
        if result.duration_seconds is None:
            result.duration_seconds = time.monotonic() - start
        return result

    @staticmethod
    def default(request):
        if request.stage == 1:
            return {"results": [
                {"post_id": item["post_id"], "kind": "non_vacancy", "vacancies": [],
                 "processing_status": "final", "external_requests": [],
                 "reason": "Синтетический ответ FakeBackend для проверки инфраструктуры"}
                for item in request.items
            ]}
        return {"results": [
            {"vacancy_id": item["vacancy_id"], "cover_letter": None, "resume": None,
             "selected_resume_id": None, "needs_full_resume_context": False,
             "letter_reason": "Синтетический ответ FakeBackend", "resume_reason": "Синтетический ответ FakeBackend"}
            for item in request.items
        ]}

"""Offline source-bound regressions, synthetic posts only."""
from copy import deepcopy

import pytest

from vacancy_pipeline.ai.base import AIResponse
from vacancy_pipeline.assessment_policy import apply_assessment
from vacancy_pipeline.batching import Job, validate_results
from vacancy_pipeline.document_content import eligible
from vacancy_pipeline.source_evidence import check_location, role_text
from .fixtures import analysis, vacancy


def parse(text, *roles, phase="1A", links=(), sources=()):
    payload = {"content": {"text": text}, "post_id": "p", "external_links": list(links),
               "external_policy": {"phase": phase}, "external_sources": list(sources)}
    job = Job("k", "p", payload, 0, None, None)
    raw = {"results": [analysis(payload, *roles)]}
    original = deepcopy(raw)
    repairs, partial = {}, {}
    valid, failed, _ = validate_results(1, [job], AIResponse(structured=raw), repairs=repairs, partial=partial)
    assert raw == original
    return valid, failed, repairs, partial


@pytest.mark.parametrize("status,quote,source,expected", [
    ("active", "Вакансия открыта", "Вакансия открыта", "active"),
    ("active", None, "Сегодня SQL", "unknown"),
    ("active", "Сегодня", "Сегодня", "unknown"),
    ("active", "Вакансия открыта", "Есть описание", "unknown"),
    ("unknown", None, "Есть описание", "unknown"),
    ("closed", "Вакансия закрыта", "Вакансия закрыта", "closed"),
    ("closed", None, "404", "unknown"),
    ("closed", "Вакансия закрыта", "HTTP 404", "unknown"),
    ("closed", "Вакансия закрыта", "Вакансия закрыта\nВакансия открыта", "unknown"),
])
def test_contract(setup, status, quote, source, expected):
    valid, failed, repairs, _ = parse(source, vacancy(vacancy_status=status, vacancy_status_evidence=quote))
    assert not failed
    item, = valid["p"]["vacancies"]
    assert item["vacancy_status"] == expected
    apply_assessment(item, setup, source=source)
    assert item["confirmed_closure"] == (expected == "closed")
    if status == "closed" and expected == "unknown":
        assert item["decision"] == "needs_review" and not eligible(item, setup)
        if "открыта" in source:
            assert "status_conflict" in item["review_flags"] and len(item["status_sources"]) == 2
    if status == "active" and expected == "unknown":
        assert "active_to_unknown" in repairs["p"]


@pytest.mark.parametrize("phase", ["1A", "1B"])
@pytest.mark.parametrize("review", [None, True])
def test_review(setup, phase, review):
    valid, failed, repairs, _ = parse("SQL", vacancy(decision="rejected", external_review=review), phase=phase)
    role, = valid["p"]["vacancies"]
    assert role["decision_ai"] == "rejected" and role["decision"] == "needs_review" and repairs
    apply_assessment(role, setup, source="SQL")
    assert role["assessment_state"] == "partial" and not eligible(role, setup)


def test_wrong_link_isolated():
    links = [{"link_id": k, "url": "https://example.org/jobs/" + k} for k in ("1234", "5678")]
    good = vacancy(identity_link_id="1234", external_link_ids=["1234"])
    bad = vacancy(identity_link_id="5678", external_link_ids=["1234"])
    _, failed, _, partial = parse("", good, bad, phase="1B", links=links, sources=links)
    assert failed["p"]["errors"][0]["code"] == "invalid_external_reference"
    assert partial["p"][1] == [0] and failed["p"]["vacancy_repair"]["slots"] == [1]


def test_digest_scope():
    text = "Москва:\nData Analyst SQL\nData Engineer Java"
    links = [{"link_id": k, "occurrences": [{"offset_utf16": text.index(k)}]} for k in ("SQL", "Java")]
    role = vacancy(identity_link_id="SQL", location="Москва")
    line = role_text({"content": {"text": text}, "external_links": links}, role, digest=True)
    assert "SQL" in line and "Java" not in line
    check_location(role, text, line, [{"data": {"json_ld": [{"@type": "JobPosting",
        "jobLocation": {"address": {"addressLocality": "Казань"}}}]}}])
    assert role["location"] is None and "location_conflict" in role["review_flags"]


def test_repeated_headers_no_synthetic_role(setup):
    text = "- Аналитик данных (Middle)\n- Системный аналитик (Senior)\nАналитик данных\nSQL\nСистемный аналитик\nJava"
    valid, _, repairs, _ = parse(text, vacancy(title="Аналитик данных", requirements=["SQL", "Java"]))
    role, = valid["p"]["vacancies"]
    apply_assessment(role, setup, source=text)
    assert "suspect_digest" in repairs["p"] and role["match_percent"] is None
    assert not eligible(role, setup, manual=True)


@pytest.mark.parametrize("source,kind,below", [
    ("27 0000 - 30 000 AED", "ambiguous", False),
    ("до 90 000 RUB net в месяц", "upper", True),
    ("от 90 000 RUB net в месяц", "lower", False),
    ("90 000 RUB gross в месяц", "fixed", False),
    ("90 000 RUB net в год", "fixed", False),
    ("Оплата обучения 30 000 RUB gross. После обучения до 90 000 RUB gross", "multiple", False),
    ("EU €90,000, US $90,000", "multiple", False),
    ("90 000 RUB net в месяц", "fixed", True),
])
def test_pay(setup, source, kind, below):
    setup.job_preferences["salary"]["minimum_net_rub_monthly"] = 100000
    item = vacancy(salary=dict(min=90000, max=90000, text=source, currency="RUB", period="month", tax="net"))
    apply_assessment(item, setup, source=source)
    assert item["salary_kind"] == kind and item["critical_blocker"] == below
    if kind in ("multiple", "ambiguous", "upper"):
        assert item["salary"]["min"] is None and source in item["salary"]["text"]
    snapshot = deepcopy(item)
    apply_assessment(item, setup, source=source)
    assert item == snapshot

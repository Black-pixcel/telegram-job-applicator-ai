import pytest

from vacancy_pipeline.assessment_policy import apply_assessment
from vacancy_pipeline.document_content import eligible
from vacancy_pipeline.util import canonical
from .fixtures import vacancy


def project(config, **data):
    item = vacancy(**({"market": "RU", "match_percent": 84, "confidence": "high"} | data))
    apply_assessment(item, config, profile="Built SQL reporting. No practical experience with dbt.")
    return item


@pytest.mark.parametrize("fields,decision,docs", [
    ({}, "suitable", True),
    ({"market": None}, "needs_review", True),
    ({"market": "US"}, "needs_review", True),
    ({"market": "US", "visa_sponsorship": "offered"}, "suitable", True),
    ({"decision": "rejected", "critical_blockers": ["неизвестна зарплата"]}, "needs_review", True),
    ({"decision": "rejected", "match_percent": 60}, "needs_review", True),
    ({"match_percent": 59}, "rejected", False),
    ({"requirements": [], "vacancy_text": "Инженер данных"}, "needs_review", False),
    ({"vacancy_status": "archived", "vacancy_status_evidence": "В архиве", "vacancy_text": "В архиве"}, "rejected", False),
    ({"seniority_status": "blocked"}, "needs_review", True),
    ({"external_review": True, "requirements": ["SQL", "Python"], "external_status": ["http_404"], "decision":"needs_review"},
     "needs_review", True),
])
def test_gate(setup, fields, decision, docs):
    item = project(setup, **fields)
    assert item["decision"] == decision
    assert eligible(item, setup) is docs
    assert not item["application_eligibility"]  # No confirmed active status in these cases.
    if not fields.get("requirements", [1]):
        assert item["match_percent"] is None and item["score_ai"] == 84
    again = canonical(item)
    apply_assessment(item, setup)
    assert canonical(item) == again


@pytest.mark.parametrize("level,mandatory,decision", [
    ("B1", True, "suitable"), ("B2", False, "suitable"), ("C1", True, "needs_review")])
def test_language(setup, level, mandatory, decision):
    item = project(setup, conditions=dict(required_english=level, english_mandatory=mandatory,
                                           evidence=[level]), vacancy_text="SQL English " + level)
    assert item["decision"] == decision
    if level == "C1":
        setup.job_preferences["language"]["higher_requirement_policy"] = "reject"
        apply_assessment(item, setup)
        assert item["critical_blocker"] and not eligible(item, setup, manual=True)


def test_permit_evidence(setup):
    setup.job_preferences["visa"]["countries_without_permit"] = ["US"]
    role = dict(market="US", conditions={"local_permit_required": True, "evidence": ["Permit required"]},
                vacancy_text="SQL. Permit required. No sponsorship.")
    assert project(setup, **role)["decision"] == "needs_review"
    blocked = project(setup, **role, visa_sponsorship="not_offered")
    assert blocked["decision"] == "rejected" and blocked["critical_blocker"]
    assert not eligible(blocked, setup, manual=True)
    assert not project(setup, vacancy_status="closed", vacancy_status_evidence="HTTP 404")["critical_blocker"]


@pytest.mark.parametrize("low,high,currency,tax,period,status", [
    (50000, 90000, "RUB", "net", "month", "below"), (None, 90000, "RUB", "net", "month", "below"),
    (50000, 100000, "RUB", "net", "month", "clarify"), (100000, None, "RUB", "net", "month", "meets"),
    (50, 100, "USD", "net", "month", "clarify"), (50000, 60000, "RUB", "gross", "month", "clarify"),
    (1000, 1200, "RUB", "net", "hour", "clarify"), (1200000, None, "RUB", "net", "year", "meets")])
def test_salary(setup, low, high, currency, tax, period, status):
    setup.job_preferences["salary"]["minimum_net_rub_monthly"] = 100000
    item = project(setup, salary=dict(min=low, max=high, currency=currency, period=period, tax=tax))
    assert item["salary_status"] == status
    assert eligible(item, setup) == (status != "below")


def test_custom_salary(setup):
    setup.job_preferences["salary"]["minimum"] = dict(amount=40, period="hour", currency="EUR", tax="gross")
    salary = dict(min=20, max=39, period="hour", currency="EUR", tax="gross")
    assert project(setup, salary=salary)["critical_blocker"]
    assert not project(setup, salary=salary | {"tax":"net"})["critical_blocker"]


def test_scoring(setup):
    check = dict(requirement="SQL", mandatory=True, evidence=["Built SQL reporting"], reason="SQL")
    item = project(setup, evaluation=[dict(check, component=k, fit=v) for k, v in
                   [("duties", "confirmed"), ("mandatory", "partial"), ("level", "unknown")]] +
                   [dict(check, component="experience", fit="confirmed", evidence=["invented"])])
    assert item["match_percent"] == 80 and item["score_ai"] == 84
    assert item["score_coverage"] == 60 and item["evaluation"][-1]["clarify"]
    setup.job_preferences["weights"]["duties"] = 90
    apply_assessment(item, setup, profile="Built SQL reporting")
    assert item["match_percent"] == 90

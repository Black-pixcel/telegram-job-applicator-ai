"""Versioned assessment of professional evidence and hiring constraints."""

import re
from urllib.parse import urlsplit

from .config import Preferences
from .external_cache import job_postings
from .util import digest
from .source_evidence import check_status, confirmed_pay, salary_evidence, flag

HIRING_REASON = re.compile(
    r"\b(?:найден[ао]?\s+(?:релевантн\w+\s+)?ваканси\w+|"
    r"объявлени\w+\s+о\s+найме|ваканси\w+\s+(?:не\s+подходит|отклонен\w+)|"
    r"низко\w+\s+соответстви\w+|запрошен\w*\s+(?:внешн\w+\s+)?ссылк\w+|"
    r"job\s+(?:posting|opening)\s+(?:was\s+)?(?:found|identified))\b", re.I,
)


def salary_status(salary, preferences, *, desired=False):
    if not salary:
        return "unknown"
    settings = preferences.get("salary") or {}
    key = "desired" if desired else "minimum"
    threshold = settings.get(key) or {"amount": settings.get(key + "_net_rub_monthly"),
                                      "currency": "RUB", "period": "month", "tax": "net"}
    minimum = threshold["amount"]
    if type(minimum) not in {int, float} or minimum <= 0:
        return "unknown"
    tax, currency, period = (str(salary.get(key) or "").casefold().strip()
                             for key in ("tax", "currency", "period"))
    if currency in {"rur", "руб", "руб.", "₽"}:
        currency = "rub"
    if period in {"yearly", "annual", "год", "в год"}:
        period = "year"
    elif period in {"monthly", "per month", "месяц", "в месяц", "ежемесячно"}:
        period = "month"
    elif period in {"hourly", "час", "в час"}:
        period = "hour"
    if tax != threshold["tax"] or currency.upper() != threshold["currency"]:
        return "clarify"
    if period != threshold["period"]:
        if {period, threshold["period"]} != {"month", "year"}:
            return "clarify"
        minimum *= 12 if period == "year" else 1 / 12
    lower, upper = salary.get("min"), salary.get("max")
    if lower is not None and lower >= minimum:
        return "meets"
    if upper is not None and upper < minimum:
        return "below"
    return "clarify"


POLICY_VERSION = "2026.12.27.1"
POINTS = {"confirmed": 100, "partial": 60, "transferable": 50, "mismatch": 0}
LEVELS = ("A1", "A2", "B1", "B2", "C1", "C2")


def professional_score(item, weights, profile):
    values = {}
    requirements = item.get("evaluation") or []
    for row in requirements:
        fit = row["fit"]
        facts = row["evidence"]
        if fit in POINTS and (not facts or any(not fact.strip() or fact not in profile for fact in facts)):
            fit = "unknown"
        row.update(effective_fit=fit, gap=fit in {"mismatch", "partial", "transferable"},
                   clarify=fit in {"unknown", "ambiguous"})
        if fit in POINTS:
            values.setdefault(row["component"], []).append(POINTS[fit])
    parts = {key: round(sum(scores) / len(scores), 2) for key, scores in values.items()}
    total = sum(weights[key] for key in parts)
    coverage = round(100 * total / sum(weights.values()))
    score = round(sum(weights[key] * mean for key, mean in parts.items()) / total) if total else None
    item.update(component_scores=parts, score_coverage=coverage,
                score_source="weighted" if requirements else "model")
    return score if requirements else item["score_ai"]


def apply_assessment(item, config, *, profile="", source=None, archived=None):
    """Project saved facts onto current preferences without treating a previous policy as AI evidence."""
    prefs = Preferences.model_validate(config.job_preferences).model_dump()
    loc, visa, lang = (prefs[k] for k in ("location", "visa", "language"))
    original = item.setdefault("decision_ai", item["decision"])
    item.setdefault("score_ai", item.get("match_percent"))
    item.setdefault("reason_ai", item.get("reason", "").split(" Высокое профессиональное соответствие при отказе")[0])
    item.setdefault("blockers_ai", list(item.get("critical_blockers") or []) or
                    ([item["reason_ai"]] if item.get("critical_blocker") else []))
    item.setdefault("sufficient_information_ai", item.get("sufficient_information", True))
    item.setdefault("external_review_ai", bool(item.get("external_review")))
    item["policy_version"] = POLICY_VERSION
    item["policy_settings"] = digest([prefs, config.min_fit_score, config.manual_review_min_score])
    check_status(item, source, archived)
    salary_evidence(item, source)
    if source and re.search(r"приглашаем.{0,30}на обучение", source, re.I) and re.search(
            r"последующ\w+ трудоустройств", source, re.I):
        flag(item, "training_before_hire")
    if item.get("location_status") == "blocked" and item.get("missing_skills") and source and re.search(
            r"вне (?:РФ|России) (?:и|или) (?:РБ|Беларуси)", source, re.I):
        flag(item, "residence_and_skills")
    score = professional_score(item, prefs["weights"], profile)
    checks = item.get("evaluation") or []
    text = item.get("vacancy_text", "").strip()
    requirements = item.get("mandatory_requirements") or item.get("requirements") or []
    detail = bool(text and text.casefold() != (item.get("title") or "").strip().casefold())
    substantive = bool(checks or requirements)
    thin = not detail or not substantive
    enough = not thin and item.get("information_completeness") != "insufficient" and (
        item["sufficient_information_ai"] or len(requirements) >= 3 or
        len(requirements) >= 2 and bool(item.get("confirmed_requirements")))
    if thin:
        score = None
    uncertain = bool(checks and (item["score_coverage"] < 50 or not
                     {"duties", "mandatory"}.intersection(item["component_scores"])))
    item.update(match_percent=score, sufficient_information=enough,
                preliminary_score=not enough or uncertain or score is None,
                assessment_confidence="low" if not enough or uncertain else item.get("confidence", "low"))
    blockers, review, unknown, rules = [], [], [], []
    potential = list(item["blockers_ai"])
    conditions = item.get("conditions") or {}
    evidence = [v for v in conditions.get("evidence", []) if v.strip() and v in (source if source is not None else text)]
    item["condition_evidence"] = evidence
    closed = item.get("vacancy_status") in {"closed", "archived"} and bool(item.get("vacancy_status_evidence"))
    if closed and re.search(r"\b(?:403|404|captcha)\b", item["vacancy_status_evidence"], re.I) and not archived:
        closed = False
    if closed:
        blockers.append("Вакансия закрыта или архивирована работодателем.")
        item.update(assessment_state="final", assessment_reason=blockers[-1])
    item["confirmed_closure"] = closed
    item["external_review"] = bool(item["external_review_ai"] and not closed and not (
        item["sufficient_information_ai"] and enough and (len(requirements) >= 2 or item["score_coverage"] >= 50)))
    if item["external_review"]:
        review.append("Не хватает сведений внешнего источника.")
    if not enough or uncertain or score is None:
        review.append("Недостаточно данных для уверенной оценки.")
    item["needs_analysis"] = not closed and (score is None or uncertain or not enough or item["external_review"])

    def missing(label, policy):
        unknown.append(label)
        if policy == "review":
            review.append(label)

    salary = item.get("salary") or {}
    status = salary_status(salary, prefs)
    if item.get("salary_kind") in ("ambiguous", "multiple"):
        status = "clarify"
        review.append("Проверьте исходные суммы и условия оплаты.")
    if status == "below" and not confirmed_pay(salary, source):
        status = "clarify"
        review.append("Верхняя граница оплаты и единицы не подтверждены источником.")
    item["salary_status"] = status
    if status == "below":
        blockers.append("Верхняя граница зарплаты ниже заданного минимума.")
    elif not salary or salary.get("min") is None and salary.get("max") is None:
        missing("Зарплата неизвестна.", prefs["salary"]["unknown_salary_policy"])
    elif status == "clarify":
        missing("Вилка пересекает минимум или оплата несопоставима.", prefs["salary"]["partial_salary_policy"])
    country, form = item.get("market"), item.get("work_format", "unknown")
    rank = 0
    if not country and not item.get("location"):
        missing("Неизвестна география.", loc["unknown_location_policy"])
    if country:
        if country in loc["excluded_countries"] or ("*" not in loc["allowed_countries"]
                                                      and country not in loc["allowed_countries"]):
            (blockers if evidence else review).append("Страна найма исключена настройками.")
        if country in loc["preferred_countries"]:
            rank += len(loc["preferred_countries"]) - loc["preferred_countries"].index(country)
    if form in ("remote", "hybrid", "office"):
        if not loc["allow_" + form]:
            (blockers if evidence else review).append("Формат работы исключён настройками.")
    else:
        missing("Неизвестен формат работы.", loc["unknown_work_format_policy"])
    sponsorship = item.get("visa_sponsorship", "unknown")
    remote = conditions.get("cross_border_remote") and visa["allow_cross_border_remote"]
    if sponsorship == "offered":
        rank += int(visa["prefer_sponsorship"])
    elif country != "RU" and not remote:
        if sponsorship == "unknown":
            missing("Визовая поддержка неизвестна.", visa["unknown_sponsorship_policy"])
        elif (conditions.get("local_permit_required") and country in visa["countries_without_permit"]
              and sponsorship == "not_offered" and evidence):
            blockers.append("Требуется разрешение на работу, которого нет, спонсорство исключено.")
        elif visa["no_sponsorship_policy"] == "review":
            review.append("Работодатель не предоставляет визовую поддержку.")
    move = conditions.get("relocation_required")
    if move and not loc["allow_domestic_relocation" if move == "domestic" else "allow_relocation"]:
        (blockers if evidence else review).append("Обязательный переезд исключён настройками.")
    level = conditions.get("required_english")
    if level and LEVELS.index(level) > LEVELS.index(lang["english_level"]):
        if conditions.get("english_mandatory") is not False:
            policy = lang["higher_requirement_policy"]
            if policy != "allow":
                hard = policy == "reject" and conditions.get("english_mandatory") and any(level in q for q in evidence)
                (blockers if hard else review).append("Требование английского выше уровня кандидата.")
    elif not level and item.get("language_status", "unknown") == "unknown":
        missing("Требования к языку неизвестны.", lang["unknown_requirement_policy"])
    if (conditions.get("level") in prefs["excluded_levels"] and
            any(conditions["level"].casefold() in q.casefold() for q in evidence)):
        blockers.append("Уровень должности исключён условиями поиска.")
    if conditions.get("russian_speaking") and prefs["company"]["prefer_russian_speaking"]:
        rank += 1
    if salary_status(salary, prefs, desired=True) == "meets":
        rank += 1
    for key, label in (("seniority_status", "Уровень должности"), ("location_status", "География"),
                       ("relocation_status", "Релокация"), ("language_status", "Язык")):
        if item.get(key) in {"blocked", "clarify"}:
            potential.append(label + " требует проверки.")
    if any(r["mandatory"] and r["effective_fit"] != "confirmed" for r in checks):
        review.append("Не все обязательные требования подтверждены.")
    potential = [entry for entry in potential if entry not in blockers]
    if potential:
        review.append("Есть потенциальные ограничения.")
    if item.get("role_family") in {"unclear", "adjacent", "out_of_scope"}:
        review.append("Нужно сверить обязанности с профилем.")
    if item.get("confidence") == "low" and checks:
        review.append("Низкая уверенность модели.")
    unresolved = not closed and (item.get("review_flags") or item["external_review"])
    if unresolved or item.get("assessment_state", "final") != "final":
        review.append("Анализ источников не завершён.")
    if unresolved:
        reasons = {
            "training_before_hire": "Сначала обучение, трудоустройство требует подтверждения.",
            "residence_and_skills": "Проверьте ограничение по стране проживания и обязательные навыки.",
            "status_conflict": "Источники расходятся по актуальности вакансии.",
            "location_conflict": "В публикации и карточке указаны разные города.",
            "unconfirmed_closure": "Закрытие вакансии не подтверждено.",
            "invalid_external_review": "Признак внешней проверки не определён.",
            "suspect_digest": "Возможно смешение требований разных ролей.",
        }
        review.extend(reasons.get(code, code) for code in item.get("review_flags", []))
        item.update(preliminary_score=True, needs_analysis=True, assessment_state="partial",
                    sufficient_information=False, assessment_reason=" ".join(review))
        if "suspect_digest" in item.get("review_flags", []):
            item.update(match_percent=None, component_scores={}, score_coverage=0)
        decision, rule, explanation = "needs_review", "unresolved_evidence", " ".join(review)
    elif blockers:
        decision, rule, explanation = "rejected", "closed" if closed else "confirmed_blocker", " ".join(blockers)
    elif not item["preliminary_score"] and score < config.manual_review_min_score:
        decision, rule, explanation = "rejected", "low_fit", "Профессиональное соответствие ниже порога проверки."
    elif (item.get("role_family") == "out_of_scope" and original == "rejected"
          and (item.get("confidence") == "high" or
               item.get("confidence") == "medium" and item["score_ai"] is not None and item["score_ai"] < 40)
          and detail
          and (score or 0) < config.manual_review_min_score
          and (item["score_ai"] or 0) < config.manual_review_min_score):
        item["needs_analysis"] = False
        decision, rule, explanation = "rejected", "unrelated", "Обязанности вне целевых направлений."
    else:
        if original == "rejected":
            review.append("Основание отказа ИИ не подтверждено правилами.")
        elif original == "needs_review":
            review.append("ИИ рекомендует проверку.")
        if score is not None and score < config.min_fit_score:
            review.append("Не достигнут порог suitable.")
        decision = "needs_review" if review else "suitable"
        rule = "review" if review else "fit"
        explanation = " ".join(review) if review else "Порог достигнут, существенных ограничений нет."
    if closed:
        review.clear()
    rules.extend([item["score_source"], "salary_" + status, rule])
    changes = [explanation] if decision != original or blockers else []
    if score != item["score_ai"]:
        changes.append("Оценка по подтверждённым требованиям." if score is not None else "Балл снят до уточнения требований.")
    item.update(decision=decision, reason=explanation, policy_changes=changes, policy_rules=rules,
                critical_blockers=blockers, critical_blocker=bool(blockers), review_reasons=review,
                unknown_conditions=unknown, potential_blockers=list(dict.fromkeys(potential)), ranking_bonus=rank,
                application_eligibility=decision == "suitable" and item.get("vacancy_status") == "active")


ATS_NAMES = {
    "ashbyhq.com": "ashby", "greenhouse.io": "greenhouse", "lever.co": "lever", "workable.com": "workable",
    "hh.ru": "hh.ru", "career.habr.com": "хабр карьера", "notion.site": "notion", "teletype.in": "teletype",
}


def language_of(text, *, short=False):
    body = re.sub(r"(?:https?://|(?:www\.)?t\.me/)\S+|\S*@\S+", " ", text or "", flags=re.I)
    letters = re.findall(r"[^\W\d_]{2,}", body)
    latin = sum(word.isascii() for word in letters)
    russian = sum(bool(re.fullmatch(r"[А-Яа-яЁё]+", word)) for word in letters)
    if short and not min(latin, russian) and len(letters) >= 3 and any(
            len(word) >= 4 and not word.isupper() for word in letters):
        return "en" if latin else "ru"
    if sum((latin, russian)) < 12 or max(latin, russian) < 2 * min(latin, russian):
        return None
    return "en" if latin > russian else "ru"


def apply_source_evidence(item, sources):
    employer_confirmed = False
    for source in sources:
        if not source or not source.get("url"):
            continue
        jobs = job_postings(source.get("data", {}))
        posting = jobs[0] if len(jobs) == 1 else {}
        org = posting.get("hiringOrganization")
        if isinstance(org, dict) and isinstance(org.get("name"), str) and org["name"].strip():
            item.setdefault("original_company", item.get("company"))
            item["company"] = org["name"].strip()
            employer_confirmed = True
        for language_text in (posting.get("description"), source.get("text")):
            language = language_of(re.sub(r"<[^>]*>", " ", language_text)) if isinstance(language_text, str) else None
            if language:
                item.update(source_language=language, source_language_evidence=source["url"])
                break
        if item.get("source_language"):
            break
    company = item.get("company")
    if not company or employer_confirmed:
        return
    domains = []
    for url in [item.get("opening_url"), *(source.get("url") for source in sources)]:
        try:
            if url and (host := urlsplit(url).hostname):
                domains.append(host.casefold())
        except ValueError:
            continue
    if any(company.casefold().strip() == name and any(host == key or host.endswith("." + key) for host in domains)
           for key, name in ATS_NAMES.items()):
        item.update(original_company=company, company=None)

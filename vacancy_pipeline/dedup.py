"""Exact identity over unchanged source facts and link destinations."""

import re
from urllib.parse import urlsplit

from .util import digest


def normalized_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n") if text is not None else None


def post_identity(post, sensitive_channels):
    content = dict(post["content"])
    # A forward with unchanged text, entities, media and destinations can reuse
    # the original analysis. Never match different edits by origin alone.
    if (content.get("forwarded_from") and content.get("text") and post["channel_id"] not in sensitive_channels
            and str(content["forwarded_from"].get("channel_id")) not in sensitive_channels):
        content["forwarded_from"] = None
    # UTF-16 entity offsets and album membership are preserved verbatim.
    if not content["entities"]:
        content["text"] = normalized_lines(content["text"])
    provenance = None
    if post["channel_id"] in sensitive_channels:
        provenance = [post["channel_id"], post["channel_title"], post["posted_at"]]
    return digest([content, provenance])


def safe_url(value):
    if not value or re.search(r"[\x00-\x20\x7f\\]", value):
        return None
    try:
        url = urlsplit(value)
        _ = url.port
    except ValueError:
        return None
    if url.scheme in {"http", "https"} and url.hostname and not (url.username or url.password):
        return value
    return None


def vacancy_identity(vacancy, analysis_key, position, *, identity=None, source_scope=None):
    facts = {key: value for key, value in vacancy.items() if key not in {
        "resume_id", "match_percent", "confidence", "decision", "reason",
        "external_link_ids", "identity_link_id", "external_review", "target_role", "critical_blocker",
        "sufficient_information", "document_language", "market",
    } | ASSESSMENT_FIELDS}
    facts["vacancy_text"] = normalized_lines(facts["vacancy_text"])
    facts["contacts"] = sorted(facts["contacts"], key=lambda item: (item["type"], item["value"]))
    # A listing URL is explicitly identified by the model. All differences in facts
    # remain separate versions, including query strings and fragments.
    listing = safe_url(facts["opening_url"]) if "identity_link_id" not in vacancy else None
    detail = bool(facts["requirements"] or facts["salary"] or facts["contacts"]
                  or facts["vacancy_text"].strip() != facts["title"].strip())
    if identity:
        # The identity is independent of both the wording and the source link.
        # Equivalent contact URLs returned as the opening URL must not invalidate a draft.
        facts.pop("opening_url")
        return "v_" + digest(["listing", identity]), "f_" + digest([identity, facts])
    if "identity_link_id" in vacancy and source_scope:
        version = "f_" + digest([facts, source_scope, position])
    else:
        version = "f_" + digest(facts if detail or listing else [facts, analysis_key, position])
    vacancy_id = "v_" + digest(["url", listing]) if listing else "v_" + version[2:]
    return vacancy_id, version


ASSESSMENT_FIELDS = {
    "status_ai", "status_sources", "review_flags", "salary_ai", "salary_kind", "source_conflicts",
    "conditions", "evaluation", "policy_version", "policy_rules", "reason_ai", "score_ai",
    "blockers_ai", "potential_blockers", "review_reasons", "unknown_conditions", "ranking_bonus",
    "component_scores", "score_coverage", "score_source", "application_eligibility", "policy_settings",
    "preliminary_score", "sufficient_information_ai", "external_review_ai", "needs_analysis",
    "condition_evidence", "confirmed_closure", "assessment_confidence",
    "confirmed_requirements", "decision_ai", "policy_changes", "assessment_state", "assessment_reason",
    "document_eligibility", "document_eligibility_reason",
    "seniority_status", "salary_status", "vacancy_status", "vacancy_status_evidence", "location_status", "language_status",
    "relocation_status", "visa_sponsorship", "information_completeness", "mandatory_requirements",
    "preferred_requirements", "missing_skills", "unverified_requirements", "critical_blockers", "role_family",
    "document_language_evidence", "source_language", "source_language_evidence", "original_company",
}


def words(value):
    return re.findall(r"[^\W_]+", (value or "").casefold())


def listing_group(item):
    company = words(item.get("company"))
    title = words(item.get("title"))
    return digest([company, title]) if company and title else None


def compatible_listing(left, right):
    """Require shared role, employer and distinctive text before accepting a soft match."""
    for field in ("location", "work_format", "market"):
        a, b = words(left.get(field)), words(right.get(field))
        if a and b and a != ["unknown"] and b != ["unknown"] and a != b:
            return False
    left_url, right_url = safe_url(left.get("opening_url")), safe_url(right.get("opening_url"))
    if left_url and right_url:
        from .external_links import normalize_url

        if normalize_url(left_url) != normalize_url(right_url):
            return False
    if left.get("salary") and right.get("salary") and left["salary"] != right["salary"]:
        return False
    def phrases(item):
        tokens = words(item.get("vacancy_text"))
        return set(zip(tokens, tokens[1:], tokens[2:]))
    a, b = phrases(left), phrases(right)
    if min(len(a), len(b)) < 12:
        return False
    return len(a & b) / len(a | b) >= 0.85


def same_listing(left, right):
    if not compatible_listing(left, right):
        return False
    left_url, right_url = safe_url(left.get("opening_url")), safe_url(right.get("opening_url"))
    if left_url and right_url:
        from .external_links import normalize_url

        return normalize_url(left_url) == normalize_url(right_url)
    contacts = lambda item: {(entry["type"], entry["value"].strip().casefold()) for entry in item.get("contacts", ())}
    return bool(contacts(left) and contacts(left) == contacts(right) and left_url == right_url
                and normalized_lines(left.get("vacancy_text")) == normalized_lines(right.get("vacancy_text")))

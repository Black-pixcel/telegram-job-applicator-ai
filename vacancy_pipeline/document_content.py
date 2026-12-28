"""Read-only document eligibility policy. No generation or delivery."""

def document_options(config):
    options = config.application_documents
    return {"enabled": options.enabled, "mode": options.mode, "eligible_decisions": options.eligible_decisions,
            "auto_documents": config.manual_policy.auto_documents, "resume_mode": options.resume.mode,
            "high_match_min_score": options.resume.high_match_min_score,
            "russian_gender": options.cover_letter.russian_gender,
            "min_score": options.min_match_score if options.min_match_score is not None else config.manual_review_min_score}


def exclusion(item, options, *, manual=False):
    if item.get("vacancy_status") in {"closed", "archived"}:
        return "vacancy_closed"
    if item.get("critical_blocker") or item.get("critical_blockers"):
        return "confirmed_blocker"
    if not options.get("enabled", True) or options.get("mode") == "disabled":
        return "generation_disabled"
    if item.get("review_flags"):
        return "insufficient_information"
    if manual:
        return None if item.get("title") and item.get("vacancy_text") else "insufficient_information"
    if options.get("mode", "automatic") != "automatic":
        return "manual_generation_required"
    if item.get("manual_status", "Не проверено") not in options.get("auto_documents", ["Не проверено", "Откликнуться"]):
        return "manual_status"
    score = item.get("match_percent")
    if score is not None and score < options.get("min_score", 60):
        return "below_match_threshold"
    if item.get("decision") not in options.get("eligible_decisions", ["suitable", "needs_review"]):
        return "decision_not_eligible"
    if (item.get("processing_state", item.get("assessment_state", "final")) != "final" or item.get("external_review")
            or not item.get("sufficient_information", True) or score is None):
        return "insufficient_information"
    return None


def eligible(item, config, *, manual=False):
    return exclusion(item, document_options(config), manual=manual) is None

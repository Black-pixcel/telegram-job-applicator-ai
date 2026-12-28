def vacancy(**overrides):
    return {
        "title": "Инженер данных", "company": "Example", "location": None, "work_format": "remote",
        "salary": None, "requirements": ["SQL"], "contacts": [], "vacancy_text": "Проект на SQL. Удалённо.",
        "opening_url": None, "match_percent": 75,
        "confidence": "low", "decision": "suitable", "reason": "Синтетическое решение",
    } | overrides


def analysis(item, *vacancies, kind=None):
    return {"post_id": item["post_id"], "kind": kind or ("vacancies" if vacancies else "non_vacancy"),
            "vacancies": list(vacancies), "reason": None}

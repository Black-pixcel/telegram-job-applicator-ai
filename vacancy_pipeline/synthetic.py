"""Fictional posts and explicit fixture labels. No NLP or model inference."""

PROFILE = """# Fictional candidate

## Technical Skills
### Reporting
- Python and SQL for batch reporting.
"""

# A source-local message number is assigned on ingestion.
SOURCES = {"1": "Daily Data", "2": "SQL Digest", "3": "Campus"}
ENGINEER = "Data Engineer | Python and SQL pipelines | remote"
ANALYST = "Product Analyst | SQL reports | remote"
INTERN = "Junior Analyst | SQL internship | remote"
POSTS = (
    ("1", ENGINEER),
    ("1", ENGINEER),  # same text, new message
    ("1", ANALYST),
    ("2", ENGINEER),  # syndicated post
    ("2", "Community meetup about query plans"),
    ("3", INTERN),
)
LABELS = {
    ENGINEER: ("Data Engineer", 85, "suitable"),
    ANALYST: ("Product Analyst", 65, "needs_review"),
    INTERN: ("Junior Analyst", 35, "rejected"),
}


def dataset(copies=1):
    pages = {key: [] for key in SOURCES}
    answers = {}
    for batch in range(copies):
        company = f"Example Lab {batch + 1}"
        for key, description in POSTS:
            text = f"{company} | {description}"
            number = len(pages[key]) + 1
            pages[key].append({
                "channel_id": key, "channel_title": SOURCES[key], "message_id": number,
                "posted_at": "2025-04-10T12:00:00+00:00", "edit_date": None,
                "source_url": f"https://example.invalid/{key}/{number}",
                "content": {
                    "text": text, "text_available": True, "buttons": [], "entities": [],
                    "attachment": None, "album_id": None, "service_action": None, "forwarded_from": None,
                },
            })
            answers[text] = []
            if description in LABELS:
                title, score, decision = LABELS[description]
                answers[text].append({
                    "title": title, "company": company, "vacancy_text": text,
                    "work_format": "remote", "market": "RU", "requirements": ["SQL"],
                    "match_percent": score, "confidence": "high", "decision": decision,
                    "reason": "Fixed synthetic label for an offline test",
                })
    return pages, answers

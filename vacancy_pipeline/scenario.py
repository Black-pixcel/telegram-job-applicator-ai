"""English fixtures for the interactive edition. Source data and model labels are synthetic."""
from collections import Counter
from copy import deepcopy
from datetime import date, timedelta
from random import Random

from .ai.fake import FakeBackend
from .diagnostics import Diagnostics
from .pipeline import Pipeline

SOURCES = ("Data Dispatch", "Backend Brief", "Metric Weekly", "Query Club", "Stack North", "Signal Board")
COMPANIES = ("Aster Quarry", "Kitefold", "Fenwick Signals", "Lumet Orchard", "Canopy Circuit",
             "Orbit Fern", "Ember Atlas", "Tidal Loom", "Quartz Finch", "Grove Relay",
             "Parcel Cove", "Indigo Span")
DOMAINS = ("freight planning", "subscription billing", "clinical scheduling", "energy metering",
           "retail inventory", "travel search", "learning platforms", "factory telemetry",
           "market research", "fleet operations", "warehouse routing", "customer support")
# Title, core skills, assignment, specific first deliverable, fictional candidate evidence.
TRACKS = (
    ("Senior Data Engineer", "Python, SQL, Airflow", "own daily ingestion and repair late events",
     "a replayable pipeline with daily reconciliation",
     "Built incremental Python loaders with checkpointed backfills. Added Airflow checks for missing partitions."),
    ("Backend Python Developer", "Python, FastAPI, PostgreSQL", "design versioned services for partner data",
     "a paginated endpoint with contract tests",
     "Implemented typed FastAPI endpoints with cursor pagination and PostgreSQL transactions."),
    ("Analytics Engineer", "SQL, dbt, dimensional modeling", "maintain shared models for reporting",
     "a tested fact table with explicit grain",
     "Modelled order lines and daily snapshots in dbt. Documented grain and tested join cardinality."),
    ("Senior Data Analyst", "SQL, Python, visualization", "diagnose operational bottlenecks",
     "a dashboard explaining changes in cycle time",
     "Used SQL window functions and Python to separate queue delays from changes in customer mix."),
    ("Product Analyst", "SQL, experimentation, cohorts", "explain changes in product adoption",
     "a cohort analysis and a guardrail metric for an experiment",
     "Defined activation cohorts and checked exposure balance and retention in product experiments."),
    ("Senior Python Developer", "Python, asyncio, pytest", "build resilient background processing",
     "a worker with bounded concurrency and failure recovery",
     "Developed asynchronous Python workers with timeouts, backpressure and failure-injection tests."),
)
CANDIDATE = "Rowan Example"
CURRENT_JOB = "Lakeglass Studio, Data Developer, 2022 - 2025"
EARLIER_JOB = "Sable Example Co., Reporting Analyst, 2020 - 2022"
EARLIER_WORK = ("Maintained weekly service reports and reconciled operational totals with source records. "
                "Wrote a data dictionary with support staff to make exceptions visible.")
PROFILE = "# Fictional candidate\n\n## Technical Skills\n### Engineering and analytics\n" + "\n".join(
    "- " + track[4] for track in TRACKS
)
PROFILE += "\n\n## Employment History\n### " + CURRENT_JOB + "\n### " + EARLIER_JOB + "\n- " + EARLIER_WORK
BRIEFS = (
    "Recent data arrives out of order and daily totals drift.",
    "Partner releases frequently change field names and optional values.",
    "Two teams disagree on the definition of a completed event.",
    "The weekly report masks changes between customer segments.",
    "A new onboarding flow is ready for a controlled rollout.",
    "Bursts of work cause duplicate jobs when responses arrive late.",
)


def dataset(seed=42):
    rng = Random(seed)
    syndication = Random(seed + 1)
    pages = {str(i + 1): [] for i in range(len(SOURCES))}
    labels = {}

    def add(channel, text, day):
        key = str(channel + 1)
        number = len(pages[key]) + 1
        stamp = date(2025, 4, 11) - timedelta(days=day)
        pages[key].append(dict(
            channel_id=key, channel_title=SOURCES[channel], message_id=number,
            posted_at=f"{stamp}T{8 + number % 10:02}:00:00+00:00", edit_date=None,
            source_url=f"https://example.invalid/feeds/{key}/{number}",
            content=dict(text=text, text_available=True, buttons=[], entities=[], attachment=None,
                         album_id=None, service_action=None, forwarded_from=None),
        ))

    for index in range(72):
        track = index % len(TRACKS)
        title, skills, task, deliverable, _ = TRACKS[track]
        company = COMPANIES[index // 6]
        domain = DOMAINS[index // 6]
        work = ("remote", "hybrid", "remote", "office")[(index + index // 6) % 4]
        thin = index % 17 == 16
        score = None if thin else (96 if index == 0 else rng.randint(43, 95))
        location = ("Berlin", "Dublin", "Lisbon", "Amsterdam", "Helsinki")[index % 5]
        floor = 65 + 5 * (index % 8)
        pay = "Not disclosed" if thin or index % 5 == 4 else f"EUR {floor}k - {floor+15}k / year"
        brief = f"Join our {domain} team to {task}. {BRIEFS[track]} First milestone: {deliverable}."
        if thin:
            brief = "The role is open. Responsibilities and required experience will follow."
        raw = (f"Now hiring: {title} at {company}\n{location} / {work} / {pay}\n\n{brief}"
               + ("" if thin else f"\n\nWhat you bring: {skills}. Include a relevant project in your application.")
               + ("\nSalary field incomplete: EUR ? - ?" if thin else ""))
        proposal = "needs_review" if thin or score < 70 else "suitable"
        labels[raw] = dict(
            title=title, company=company, location=location, work_format=work, vacancy_text=brief,
            requirements=[] if thin else skills.split(", "), market=("DE","IE","PT","NL","FI")[index % 5], match_percent=score,
            decision=proposal, confidence="high" if not thin else "low", sufficient_information=not thin,
            reason="The source lacks requirements." if thin else f"Illustrative fit for {skills}.",
        )
        origin = (index + index // 6) % 6
        day = rng.randint(2, 26)
        add(origin, raw, day)
        if index % 2 == 0:
            feeds = [key for key in range(6) if key != origin]
            add(syndication.choices(feeds, [6 - k for k in feeds])[0], raw, day - 1)
        if index % 9 == 0:
            add(origin, raw, day - 2)
    for i in range(12):
        raw = f"Community session {i+1}: bring your questions about {TRACKS[i % 6][1]}. No hiring this week."
        labels[raw] = None
        add(i % 6, raw, i + 1)
    return pages, labels


def process(store, config, root):
    pages, labels = dataset()
    store.add_run("showcase", "normal", "2025-04-12T00:00:00+00:00", {})
    for key, page in pages.items():
        store.scan_state("showcase", key, page[0]["channel_title"], "2025-03-01T00:00:00+00:00", resolved=True)
        store.save_page("showcase", key, page, "new", next_phase="done")

    omitted = next(iter(labels))
    seen = Counter()

    def respond(request):
        results = []
        for item in request.items:
            text = item["content"]["text"]
            seen[text] += 1
            if text == omitted and seen[text] == 1:
                continue  # exercise actual missing_id detection and selective retry
            role = labels[text]
            results.append(dict(post_id=item["post_id"], kind="vacancies" if role else "non_vacancy",
                                vacancies=[deepcopy(role)] if role else [], reason=None))
        return {"results": results}

    config.job_preferences["visa"]["unknown_sponsorship_policy"] = "allow"
    config.codex.parallel_requests = 1
    config.codex.stage1_batch_size = 12
    worker = Pipeline(config, store, "showcase", [], {1: "showcase-v1", 2: "disabled"},
                      FakeBackend(respond), Diagnostics(root / "showcase", {}), delay=lambda _: 0)
    if not worker.run_stage1() or seen[omitted] != 2 or store.db.execute(
        "SELECT count(*) FROM run_posts WHERE state!='done'"
    ).fetchone()[0]:
        raise RuntimeError("Fixture screening did not complete the expected recovery")
    store.run_state("showcase", "done")

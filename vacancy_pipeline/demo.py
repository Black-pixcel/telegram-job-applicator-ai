"""Run the real screening and statistics path on a disposable synthetic history."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .ai.fake import FakeBackend
from .config import Config
from .diagnostics import Diagnostics
from .pipeline import Pipeline
from .source_statistics import build_source_statistics
from .storage import Store
from .synthetic import PROFILE, SOURCES, dataset

SQL = Path(__file__).with_name("source_funnel.sql").read_text(encoding="utf-8")


def settings(root):
    profile = root / "candidate.md"
    profile.write_text(PROFILE, encoding="utf-8")
    config = Config(data_dir=str(root), timezone="UTC", open_html_report=False)
    config.professional_profile.path = str(profile)
    return config


def ingest(store, run, pages):
    store.add_run(run, "normal", "2025-04-12T00:00:00+00:00", {})
    for key, page in pages.items():
        store.scan_state(run, key, SOURCES[key], "2025-03-01T00:00:00+00:00", resolved=True)
        store.save_page(run, key, page, "new", next_phase="done")


def screen(store, config, run, answers):
    def respond(request):
        results = []
        for item in request.items:
            roles = answers[item["content"]["text"]]
            results.append({"post_id": item["post_id"], "vacancies": roles,
                            "kind": "vacancies" if roles else "non_vacancy", "reason": None})
        return {"results": results}

    worker = Pipeline(config, store, run, [], {1: "fixture-v1", 2: "disabled"},
                      FakeBackend(respond), Diagnostics(Path(config.data_dir) / run, {}))
    if not worker.run_stage1():
        raise RuntimeError("Screening stopped")
    unfinished = store.db.execute(
        "SELECT count(*) FROM run_posts WHERE run_id=? AND state!='done'", (run,)
    ).fetchone()[0]
    if unfinished:
        raise RuntimeError(f"{unfinished} posts did not finish")


def run_demo(copies=1):
    pages, answers = dataset(copies)
    with TemporaryDirectory(prefix="vacancy-demo-") as temp:
        root = Path(temp)
        config = settings(root)
        with Store(root / "history.sqlite3") as store:
            ingest(store, "demo", pages)
            screen(store, config, "demo", answers)
            report = build_source_statistics(store, "demo", config)["periods"]["all"]
            summary = report["summary"]
            totals = {key: summary[key] for key in (
                "total_posts", "unique_vacancies", "relevant_vacancies", "manual_review_vacancies"
            )}
            totals["analyses"] = store.db.execute("SELECT count(*) FROM analyses").fetchone()[0]
            sources = {}
            for row in store.db.execute(SQL):
                key = row["channel_id"]
                loss = report["single_source_exclusions"][key]
                sources[SOURCES[key]] = {
                    "posts": row["posts"], "role_mentions": row["role_mentions"],
                    "unique_roles": row["unique_roles"], "unique_lost_if_removed": loss["unique_lost"],
                }
            return {"totals": totals, "sources": sources}


if __name__ == "__main__":
    print(json.dumps(run_demo(), indent=2, sort_keys=True))

import sqlite3

import pytest
from pydantic import ValidationError

from vacancy_pipeline.config import Config
from vacancy_pipeline.dedup import post_identity, vacancy_identity
from vacancy_pipeline.demo import ingest, screen, SQL
from vacancy_pipeline.source_statistics import build_source_statistics, ratio
from vacancy_pipeline.storage import Store, ReviewConflict
from vacancy_pipeline.synthetic import dataset


def test_page_rolls_back_with_cursor(tmp_path):
    pages, _ = dataset()
    with Store(tmp_path / "new.sqlite3") as store:
        ingest(store, "first", {"1": []})
        store.db.execute("""CREATE TRIGGER interrupt_cursor BEFORE UPDATE OF cursor ON channels
                            BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
            store.save_page("first", "1", pages["1"], "new")
        for table in ("posts", "revisions", "run_posts", "source_post_reads"):
            assert store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert store.db.execute("SELECT cursor FROM channels").fetchone()[0] == 0


def test_unchanged_page_then_edit_preserves_history(setup, tmp_path):
    pages, answers = dataset()
    with Store(tmp_path / "new.sqlite3") as store:
        ingest(store, "first", pages)
        screen(store, setup, "first", answers)
        original = [tuple(row) for row in store.db.execute(SQL)]
        ingest(store, "again", pages)
        assert store.db.execute("SELECT count(*) FROM run_posts WHERE run_id='again'").fetchone()[0] == 0
        assert store.db.execute("SELECT count(*) FROM source_post_reads WHERE run_id='again'").fetchone()[0] == 6
        post = pages["1"][0]
        post["content"]["text"] = "Community coffee break"
        answers["Community coffee break"] = []
        ingest(store, "edit", {"1": [post]})
        screen(store, setup, "edit", answers)
        assert store.db.execute("SELECT count(*) FROM revisions").fetchone()[0] == 7
        assert store.db.execute("SELECT count(*) FROM analyses").fetchone()[0] == 5
        assert original[0] == ("1", 3, 3, 2)
        assert tuple(store.db.execute(SQL).fetchone()) == ("1", 3, 2, 2)
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not store.db.execute("PRAGMA foreign_key_check").fetchall()


def test_review_conflict_and_overlap(setup, tmp_path):
    pages, answers = dataset()
    with Store(tmp_path / "new.sqlite3") as store:
        ingest(store, "first", pages)
        screen(store, setup, "first", answers)
        vacancy = store.db.execute("SELECT id FROM vacancies ORDER BY id LIMIT 1").fetchone()[0]
        with store.db:
            store.change_review(vacancy, notes="Read later", version=0)
        with pytest.raises(ReviewConflict):
            store.change_review(vacancy, notes="Stale edit", version=0)
        assert store.review(vacancy)["notes"] == "Read later"
        report = build_source_statistics(store, "first", setup)["periods"]["all"]
        pair = next(row for row in report["overlap"] if {row["source_a"], row["source_b"]} == {"1", "2"})
        assert pair["jaccard"] == 0.5
        assert {pair["coverage_a"], pair["coverage_b"]} == {0.5, 1.0}
        assert ratio(0, 0) is None


def test_identity_separates_provenance_and_score():
    pages, answers = dataset()
    a, b = pages["1"][0], pages["2"][0]
    assert post_identity(a, []) == post_identity(b, [])
    assert post_identity(a, ["1"]) != post_identity(b, ["1"])
    role = answers[a["content"]["text"]][0] | {"contacts": [], "opening_url": None, "salary": None}
    assert vacancy_identity(role, "a", 0) == vacancy_identity(role | {"match_percent": 10}, "b", 1)


@pytest.mark.parametrize("option", [{"ai_backend": "codex"}, {"external_fetch": {"enabled": True}}])
def test_live_options_rejected(option):
    with pytest.raises(ValidationError):
        Config(**option)

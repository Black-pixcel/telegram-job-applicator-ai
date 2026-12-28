from vacancy_pipeline.demo import run_demo


def test_demo_grain():
    result = run_demo()
    assert result["totals"] == {
        "total_posts": 6, "analyses": 4, "unique_vacancies": 3,
        "relevant_vacancies": 1, "manual_review_vacancies": 1,
    }
    assert result["sources"] == {
        "Daily Data": dict(posts=3, role_mentions=3, unique_roles=2, unique_lost_if_removed=1),
        "SQL Digest": dict(posts=2, role_mentions=1, unique_roles=1, unique_lost_if_removed=0),
        "Campus": dict(posts=1, role_mentions=1, unique_roles=1, unique_lost_if_removed=1),
    }

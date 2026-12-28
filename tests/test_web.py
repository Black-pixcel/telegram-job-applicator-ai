import sys
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from vacancy_pipeline.server import app
from vacancy_pipeline.scenario import dataset

ORIGIN = "http://127.0.0.1:8765"
HEADERS = {"Origin": ORIGIN, "X-Demo": "1"}


@pytest.fixture
def client():
    with TestClient(app, base_url=ORIGIN) as connection:
        yield connection


def test_offline_flow_and_reset(client, monkeypatch):
    monkeypatch.setenv("PORTFOLIO_LIVE", "yes")
    monkeypatch.setenv("PORTFOLIO_SEND", "yes")
    assert client.get("/health").json()["mode"] == "offline"
    assert client.get("/").status_code == 200
    summary = client.get("/api/dashboard").json()
    assert summary["counts"]["total_posts"] == 128
    assert summary["counts"]["duplicates"] == 44
    assert len(summary["pairs"]) == 15
    assert summary["analyses"] == summary["tasks"] == 84
    assert summary["retries"] == 1
    assert len(summary["batches"]) == 8 and summary["batches"][-1]["item_count"] == 1
    listing = client.get("/api/vacancies?decision=suitable").json()
    assert listing["total"] == 33
    top = listing["items"][0]
    assert top["score"] == 96
    key = top["id"]
    details = client.get("/api/vacancies/" + key).json()
    assert details["eligible"] and len(details["origins"]) == 3
    assert details["description"] in details["original"]
    change = dict(status="Shortlisted", notes="<b>literal</b>", version=0, generation=1)
    path = "/api/review/" + key
    assert client.post(path, json=change, headers=HEADERS).json() == {"version": 1}
    assert client.post(path, json=change, headers=HEADERS).status_code == 409
    assert client.get("/api/vacancies?status=Shortlisted").json()["total"] == 1
    assert client.post("/api/reset", json={}, headers=HEADERS).json() == {"generation": 2}
    assert client.post(path, json=change, headers=HEADERS).status_code == 409
    assert client.get("/api/vacancies?decision=suitable").json() == listing
    assert client.get("/api/dashboard").json()["counts"] == summary["counts"]
    assert client.get("/api/vacancies/" + key).json()["notes"] == ""


def test_boundaries(client):
    assert client.get("/", headers={"Host": "outside.invalid"}).status_code == 403
    assert client.post("/api/reset", json={}).status_code == 403
    assert client.post("/api/reset", headers={**HEADERS,"Origin": "https://outside.invalid"}, json={}).status_code == 403
    assert client.post("/api/reset", headers=HEADERS, json={"large":"x"*5000}).status_code == 413
    assert client.get("/api/vacancies", params={"order": "not-a-column"}).status_code == 422
    assert client.get("/api/vacancies", params={"q": "' or 1=1"}).json()["total"] == 0
    assert client.get("/api/vacancies?limit=101").status_code == 422
    assert client.get("/api/vacancies?limit=1&mode=remote").json()["items"][0]["mode"] == "remote"
    assert "frame-ancestors 'none'" in client.get("/").headers["content-security-policy"]
    assert "innerHTML" not in client.get("/ui.js").text
    for path in ("/api/send", "/api/live", "/api/outbound", "/api/llm", "/api/telegram", "/api/fetch"):
        assert client.post(path, headers=HEADERS, json={}).status_code == 404
    for path in ("/.env", "/%2e%2e/README.md", "/server.py", "/api/documents/x/resume/other"):
        assert client.get(path).status_code in {404, 422}


def test_documents(client):
    for query in ("Senior Data Engineer", "Product Analyst", "Python Developer"):
        row = client.get("/api/vacancies", params={"q": query, "decision":"suitable"}).json()["items"][0]
        for kind in ("resume", "letter"):
            base = f"/api/documents/{row['id']}/{kind}/"
            assert row["company"] in client.get(base+"txt").text
            assert client.get(base+"pdf").content.startswith(b"%PDF-")
            with ZipFile(BytesIO(client.get(base+"docx").content)) as doc:
                assert row["company"].encode() in doc.read("word/document.xml")
                assert b"Portfolio demo" in doc.read("docProps/core.xml")
    rejected = client.get("/api/vacancies?decision=rejected").json()["items"][0]
    assert client.get(f"/api/documents/{rejected['id']}/resume/pdf").status_code == 409


def test_text_exports_ignore_review_notes_and_need_no_imagemath(client, monkeypatch):
    # The document renderer only needs curated text, even after a review edit.
    monkeypatch.setitem(sys.modules, "PIL.ImageMath", None)
    monkeypatch.setitem(sys.modules, "PIL._imagingmath", None)
    key = client.get("/api/vacancies?decision=suitable").json()["items"][0]["id"]
    card = f"/api/vacancies/{key}"
    before = client.get(card).json()["documents"]
    note = "Fictional review note <img src='ignored'>"
    edit = dict(status="Shortlisted", notes=note, version=0, generation=1)
    assert client.post(f"/api/review/{key}", json=edit, headers=HEADERS).status_code == 200
    reviewed = client.get(card).json()
    assert reviewed["notes"] == note
    assert reviewed["documents"] == before
    for kind in ("resume", "letter"):
        base = f"/api/documents/{key}/{kind}/"
        assert note not in client.get(base + "txt").text
        assert client.get(base + "pdf").content.startswith(b"%PDF-")
        with ZipFile(BytesIO(client.get(base + "docx").content)) as doc:
            assert b"Fictional review note" not in doc.read("word/document.xml")


def test_seeded_scenario():
    pages, answers = dataset()
    assert (pages, answers) == dataset()
    assert len(pages) == 6 and len(answers) == 84
    assert sum(not v for v in answers.values()) == 12
    assert any(v and not v["requirements"] for v in answers.values())

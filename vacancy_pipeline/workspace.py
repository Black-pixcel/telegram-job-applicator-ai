"""Single-user session. Build one indexed read model per disposable history."""
from pathlib import Path
from tempfile import TemporaryDirectory

from .demo import settings
from .document_content import eligible
from .scenario import PROFILE, process
from .source_statistics import build_source_statistics
from .storage import MANUAL_STATUSES, Store
from .util import read_json

STATUSES = {"New": 0, "Shortlisted": 1, "Dismissed": 3}
ORDER = {"fit": "score DESC", "recent": "posted DESC", "company": "company", "role": "title"}
SCHEMA = """
CREATE TABLE listings (
 id TEXT PRIMARY KEY, title TEXT, company TEXT, location TEXT, mode TEXT, score INTEGER,
 decision TEXT, posted TEXT, pay TEXT, mentions INTEGER, detail TEXT, original TEXT
);
CREATE INDEX best_first ON listings(score DESC, id);
INSERT INTO listings
SELECT f.vacancy_id, a.result->>'title', a.result->>'company', a.result->>'location',
 a.result->>'work_format', a.result->>'match_percent', a.result->>'decision',
 max(r.payload->>'posted_at'), '', count(*), a.result, r.payload->>'$.content.text'
FROM assessments a JOIN facts f ON f.id=a.fact_id
JOIN vacancy_sources vs ON vs.assessment=a.id JOIN revisions r ON vs.revision=r.id
GROUP BY f.vacancy_id;
"""


def listing_page(db, q="", decision="", mode="", order="fit", offset=0, limit=40, status=""):
    # No request text is interpolated. Sort expressions are internal constants.
    filters, params = [], []
    for field, value in (("decision", decision), ("mode", mode)):
        if value:
            filters.append(field + "=?")
            params.append(value)
    if q:
        filters.append("instr(lower(title || ' ' || company || ' ' || location), lower(?))>0")
        params.append(q)
    if status:
        filters.append("coalesce(u.status,?)=?")
        params.extend([MANUAL_STATUSES[0], MANUAL_STATUSES[STATUSES[status]]])
    base = """ FROM listings l LEFT JOIN user_statuses u ON u.vacancy_id=l.id
               LEFT JOIN vacancy_review v ON v.vacancy_id=l.id"""
    if filters:
        base += " WHERE " + " AND ".join(filters)
    total = db.execute("SELECT count(*)" + base, params).fetchone()[0]
    sql = """SELECT l.id,title,company,location,mode,score,decision,posted,pay,mentions,
             u.status,coalesce(v.version,0) version""" + base + " ORDER BY " + ORDER[order] + ",l.id LIMIT ? OFFSET ?"
    names = {MANUAL_STATUSES[i]: name for name, i in STATUSES.items()}
    items = [dict(row) | {"status": names.get(row["status"], "New")}
             for row in db.execute(sql, [*params, limit, offset])]
    return {"items": items, "total": total}


class Workspace:
    def __init__(self):
        self.temp = TemporaryDirectory(prefix="job-showcase-")
        root = Path(self.temp.name)
        self.config = config = settings(root)
        Path(config.professional_profile.path).write_text(PROFILE, encoding="utf8")
        self.store = Store(root / "showcase.sqlite3")
        try:
            process(self.store, config, root)
            db = self.store.db
            db.executescript(SCHEMA)
            with db:
                db.executemany("UPDATE listings SET pay=? WHERE id=?", [
                    (raw.splitlines()[1].split(" / ", 2)[-1], key)
                    for key, raw in db.execute("SELECT id,original FROM listings")
                ])
            data = build_source_statistics(self.store, "showcase", config)["periods"]["all"]
            fields = ("source_id", "source_name", "total_posts", "unique_vacancies", "relevant_vacancies",
                      "exclusive_vacancies", "internal_duplicates", "non_vacancy_posts")
            sources = [{k: row[k] for k in fields} | {
                "lost": data["single_source_exclusions"][row["source_id"]]["relevant_lost"]
            } for row in data["sources"]]
            self.summary = dict(counts=data["summary"], sources=sources, pairs=data["overlap"],
                                batches=[dict(row) for row in db.execute(
                                    "SELECT item_count,retry_count,state FROM requests ORDER BY rowid")],
                                tasks=db.execute("SELECT count(*) FROM tasks").fetchone()[0],
                                retries=db.execute("SELECT sum(attempts-1) FROM tasks").fetchone()[0],
                                analyses=db.execute("SELECT count(*) FROM analyses").fetchone()[0])
            if db.execute("SELECT count(*) FROM listings").fetchone()[0] != data["summary"]["unique_vacancies"]:
                raise RuntimeError("Inconsistent listing and source totals")
        except BaseException:
            self.close()
            raise

    def detail(self, key):
        db = self.store.db
        row = db.execute("SELECT * FROM listings WHERE id=?", (key,)).fetchone()
        if row is None:
            return None
        role = read_json(row["detail"])
        origins = db.execute("""
            SELECT r.payload->>'channel_title' feed, r.payload->>'posted_at' posted, r.message_id number
            FROM facts f JOIN assessments a ON a.fact_id=f.id JOIN vacancy_sources s ON s.assessment=a.id
            JOIN revisions r ON s.revision=r.id WHERE f.vacancy_id=? ORDER BY posted, feed
        """, (key,))
        return dict(eligible=eligible(role, self.config), title=row["title"], company=row["company"], score=row["score"],
                    requirements=role["requirements"], description=role["vacancy_text"],
                    original=row["original"], origins=[dict(r) for r in origins],
                    state=role.get("assessment_state", "final"), decision=row["decision"],
                    notes=self.store.review(key)["notes"])

    def close(self):
        self.store.db.close()
        self.temp.cleanup()

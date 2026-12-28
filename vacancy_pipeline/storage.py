"""SQLite history, transactional ingestion and immutable AI results."""

import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from uuid import uuid4

if os.name == "nt":
    import msvcrt

    def windows_lock(fd, shared, blocking):
        # One byte at offset zero, released on handle close. LK_NBRLCK is exclusive too.
        import ctypes
        from ctypes import wintypes
        class Overlapped(ctypes.Structure):
            _fields_ = [("internal", ctypes.c_size_t), ("high", ctypes.c_size_t),
                        ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD),
                        ("event", wintypes.HANDLE)]
        lock = ctypes.WinDLL("kernel32", use_last_error=True).LockFileEx
        flags = (0 if shared else 2) | (0 if blocking else 1)
        if not lock(wintypes.HANDLE(msvcrt.get_osfhandle(fd)), flags, 0, 1, 0, ctypes.byref(Overlapped())):
            error = ctypes.get_last_error()
            if error == 33:
                raise BlockingIOError()
            raise ctypes.WinError(error)

else:
    import fcntl

from .action_storage import SCHEMA as ACTION_SCHEMA
from .dedup import listing_group, same_listing, vacancy_identity
from .util import canonical, digest, read_json, utcnow

SCHEMA_VERSION = 13
MANUAL_STATUSES = (
    "Не проверено", "Откликнуться", "Отклик отправлен", "Не интересно",
    "Приглашение на собеседование", "Собеседование пройдено", "Отказ работодателя",
    "Отказалась сама", "Вакансия закрыта", "Оффер",
)
RUN_DIRECTORY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}[+-][0-9]{4}(?:_[0-9]+)?")

SCHEMA = """
CREATE TABLE IF NOT EXISTS identity(namespace TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, mode TEXT NOT NULL, state TEXT NOT NULL, started_at TEXT NOT NULL,
 details TEXT NOT NULL, report TEXT
);
CREATE TABLE IF NOT EXISTS channels(
 id TEXT PRIMARY KEY, title TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
 initialized INTEGER NOT NULL DEFAULT 0, first_cutoff TEXT NOT NULL, completed_at TEXT
);
CREATE TABLE IF NOT EXISTS scans(
 run_id TEXT REFERENCES runs(id), channel_id TEXT REFERENCES channels(id),
 original_cursor INTEGER NOT NULL, phase TEXT NOT NULL DEFAULT 'new',
 edit_cursor INTEGER NOT NULL DEFAULT 0, fetched INTEGER NOT NULL DEFAULT 0,
 new_posts INTEGER NOT NULL DEFAULT 0, edited_posts INTEGER NOT NULL DEFAULT 0,
 unchanged_posts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id, channel_id)
);
CREATE TABLE IF NOT EXISTS posts(
 channel_id TEXT REFERENCES channels(id), message_id INTEGER, current_revision TEXT,
 PRIMARY KEY(channel_id, message_id)
);
CREATE TABLE IF NOT EXISTS revisions(
 id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, message_id INTEGER NOT NULL,
 payload TEXT NOT NULL, seen_at TEXT NOT NULL, latest_key TEXT REFERENCES analyses(key),
 latest_run TEXT REFERENCES runs(id),
 FOREIGN KEY(channel_id,message_id) REFERENCES posts(channel_id,message_id)
);
CREATE TABLE IF NOT EXISTS analyses(
 key TEXT PRIMARY KEY, version TEXT NOT NULL, original_revision TEXT REFERENCES revisions(id),
 result TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_posts(
 run_id TEXT REFERENCES runs(id), revision TEXT REFERENCES revisions(id),
 analysis_key TEXT, origin TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 error TEXT, PRIMARY KEY(run_id, revision)
);
CREATE TABLE IF NOT EXISTS vacancies(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS facts(
 id TEXT PRIMARY KEY, vacancy_id TEXT NOT NULL REFERENCES vacancies(id)
);
CREATE TABLE IF NOT EXISTS assessments(
 id INTEGER PRIMARY KEY, analysis_key TEXT NOT NULL REFERENCES analyses(key),
 position INTEGER NOT NULL, fact_id TEXT NOT NULL REFERENCES facts(id),
 result TEXT NOT NULL, resume_name TEXT, resume_hash TEXT, UNIQUE(analysis_key,position)
);
CREATE TABLE IF NOT EXISTS vacancy_sources(
 assessment INTEGER REFERENCES assessments(id), revision TEXT REFERENCES revisions(id),
 PRIMARY KEY(assessment,revision)
);
CREATE TABLE IF NOT EXISTS letters(
 key TEXT PRIMARY KEY, input_hash TEXT NOT NULL, fact_id TEXT NOT NULL REFERENCES facts(id),
 resume_hash TEXT NOT NULL,
 signature TEXT NOT NULL,
 result TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assessment_letters(
 assessment INTEGER REFERENCES assessments(id), letter_key TEXT REFERENCES letters(key),
 PRIMARY KEY(assessment,letter_key)
);
CREATE TABLE IF NOT EXISTS run_letters(
 run_id TEXT REFERENCES runs(id), assessment INTEGER REFERENCES assessments(id),
 letter_key TEXT, state TEXT NOT NULL DEFAULT 'pending', error TEXT,
 PRIMARY KEY(run_id, assessment)
);
CREATE TABLE IF NOT EXISTS tasks(
 run_id TEXT REFERENCES runs(id), stage INTEGER NOT NULL, key TEXT NOT NULL,
 item_id TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'pending',
 last_request TEXT, error TEXT, correction TEXT, PRIMARY KEY(run_id,stage,key)
);
CREATE TABLE IF NOT EXISTS requests(
 id TEXT PRIMARY KEY, run_id TEXT REFERENCES runs(id), stage INTEGER NOT NULL,
 started_at TEXT NOT NULL, item_count INTEGER NOT NULL, retry_count INTEGER NOT NULL,
 state TEXT NOT NULL, details TEXT
);
CREATE TABLE IF NOT EXISTS user_statuses(
 vacancy_id TEXT PRIMARY KEY REFERENCES vacancies(id), status TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analysis_origin ON analyses(original_revision);
CREATE INDEX IF NOT EXISTS idx_run_posts_state ON run_posts(run_id,state,analysis_key);
CREATE INDEX IF NOT EXISTS idx_run_letters_state ON run_letters(run_id,state,letter_key);
CREATE INDEX IF NOT EXISTS idx_assessment_facts ON assessments(fact_id);
CREATE INDEX IF NOT EXISTS idx_sources_revision ON vacancy_sources(revision);
CREATE INDEX IF NOT EXISTS idx_facts_vacancy ON facts(vacancy_id);
CREATE INDEX IF NOT EXISTS idx_letter_input ON letters(fact_id,input_hash);
CREATE INDEX IF NOT EXISTS idx_task_state ON tasks(run_id,stage,state);
CREATE INDEX IF NOT EXISTS idx_request_run ON requests(run_id,stage);
"""


EXTERNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS external_resources(
 key TEXT PRIMARY KEY, identity TEXT NOT NULL, normalized_url TEXT,
 latest_attempt INTEGER, latest_version TEXT, expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS external_versions(
 id TEXT PRIMARY KEY, resource_key TEXT NOT NULL REFERENCES external_resources(key),
 extractor TEXT NOT NULL, content_hash TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS external_attempts(
 id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 resource_key TEXT NOT NULL REFERENCES external_resources(key),
 version_id TEXT REFERENCES external_versions(id), original_url TEXT,
 status TEXT NOT NULL, http_status INTEGER, final_url TEXT, transport_url TEXT,
 etag TEXT, last_modified TEXT, tried_at TEXT NOT NULL, details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS external_aliases(
 alias TEXT PRIMARY KEY, resource_key TEXT NOT NULL REFERENCES external_resources(key)
);
CREATE TABLE IF NOT EXISTS stage1_initial(
 key TEXT PRIMARY KEY, revision TEXT NOT NULL REFERENCES revisions(id),
 result TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_external(
 run_id TEXT NOT NULL REFERENCES runs(id), resource_key TEXT NOT NULL REFERENCES external_resources(key),
 attempt_id INTEGER NOT NULL REFERENCES external_attempts(id),
 version_id TEXT REFERENCES external_versions(id), freshness TEXT NOT NULL, cached INTEGER NOT NULL,
 PRIMARY KEY(run_id,resource_key)
);
CREATE TABLE IF NOT EXISTS analysis_external(
 analysis_key TEXT NOT NULL REFERENCES analyses(key), link_id TEXT NOT NULL,
 resource_key TEXT NOT NULL REFERENCES external_resources(key),
 attempt_id INTEGER NOT NULL REFERENCES external_attempts(id),
 version_id TEXT REFERENCES external_versions(id), freshness TEXT NOT NULL, cached INTEGER NOT NULL,
 original_url TEXT, PRIMARY KEY(analysis_key,link_id)
);
CREATE TABLE IF NOT EXISTS external_vacancy_ids(
 identity TEXT PRIMARY KEY, vacancy_id TEXT NOT NULL REFERENCES vacancies(id)
);
CREATE TABLE IF NOT EXISTS external_identity_conflicts(
 analysis_key TEXT NOT NULL REFERENCES analyses(key), identity TEXT NOT NULL, candidates TEXT NOT NULL,
 PRIMARY KEY(analysis_key,identity)
);
CREATE TABLE IF NOT EXISTS external_retry(
 resource_key TEXT PRIMARY KEY REFERENCES external_resources(key), first_at TEXT NOT NULL,
 failures INTEGER NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL, next_at TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS external_retry_due ON external_retry(state,next_at);
CREATE INDEX IF NOT EXISTS idx_external_due ON external_resources(expires_at);
CREATE INDEX IF NOT EXISTS idx_analysis_resource ON analysis_external(resource_key);
CREATE INDEX IF NOT EXISTS idx_external_attempt ON external_attempts(run_id,resource_key);
"""

SOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_tracking(
 run_id TEXT PRIMARY KEY REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS source_metadata(
 channel_id TEXT PRIMARY KEY REFERENCES channels(id), username TEXT
);
CREATE TABLE IF NOT EXISTS source_post_reads(
 run_id TEXT REFERENCES runs(id), channel_id TEXT, message_id INTEGER,
 revision TEXT NOT NULL REFERENCES revisions(id),
 PRIMARY KEY(run_id,channel_id,message_id),
 FOREIGN KEY(channel_id,message_id) REFERENCES posts(channel_id,message_id)
);
CREATE TABLE IF NOT EXISTS source_cache_hits(
 run_id TEXT REFERENCES runs(id), phase TEXT, item TEXT, version TEXT, channel_id TEXT REFERENCES channels(id),
 PRIMARY KEY(run_id,phase,item,version,channel_id)
);
CREATE TABLE IF NOT EXISTS source_request_items(
 request_id TEXT REFERENCES requests(id), item TEXT, channel_id TEXT REFERENCES channels(id),
 retry INTEGER NOT NULL, PRIMARY KEY(request_id,item,channel_id)
);
CREATE TABLE IF NOT EXISTS source_external_links(
 run_id TEXT REFERENCES runs(id), resource_key TEXT REFERENCES external_resources(key),
 channel_id TEXT REFERENCES channels(id), PRIMARY KEY(run_id,resource_key,channel_id)
);
CREATE TABLE IF NOT EXISTS source_snapshots(
 run_id TEXT PRIMARY KEY REFERENCES runs(id), generated_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_current_revision ON posts(current_revision);
CREATE INDEX IF NOT EXISTS idx_run_posts_revision ON run_posts(revision,state,run_id);
"""


@contextmanager
def exclusive(path, *, blocking=False, shared=False):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = open_private_file(path)
    with os.fdopen(fd, "r+b") as lock:
        try:
            if os.name == "nt":
                windows_lock(lock.fileno(), shared, blocking)
            else:
                mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
                fcntl.flock(lock, mode if blocking else mode | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise LockBusy("Уже выполняется другой процесс.") from None
        yield


class LockBusy(RuntimeError):
    pass


def open_private_file(path):
    if path.is_symlink():
        raise ValueError(f"Недопустимая символическая ссылка: {path}")
    binary = getattr(os, "O_BINARY", 0)
    return os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | binary, 0o600)


def run_directory(data, timezone):
    base = datetime.now(ZoneInfo(timezone)).strftime("%Y-%m-%d_%H-%M-%S%z")
    for suffix in range(10_000):
        path = data / (f"{base}_{suffix + 1}" if suffix else base)
        try:
            path.mkdir(mode=0o700, parents=True)
        except FileExistsError:
            continue
        return path
    raise RuntimeError("Не удалось выделить уникальный RUN_ID")


DOCUMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_versions(
 profile_hash TEXT PRIMARY KEY, metadata TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profile_analyses(
 analysis_key TEXT PRIMARY KEY REFERENCES analyses(key),
 profile_hash TEXT NOT NULL REFERENCES profile_versions(profile_hash)
);
CREATE TABLE IF NOT EXISTS application_results(
 key TEXT PRIMARY KEY, fact_id TEXT NOT NULL REFERENCES facts(id),
 assessment INTEGER NOT NULL REFERENCES assessments(id),
 profile_hash TEXT NOT NULL REFERENCES profile_versions(profile_hash),
 signature TEXT NOT NULL, strategy TEXT NOT NULL, language TEXT NOT NULL,
 letter TEXT, resume TEXT, selection TEXT, metadata TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_renders(
 key TEXT PRIMARY KEY, application_key TEXT NOT NULL REFERENCES application_results(key),
 manifest TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assessment_documents(
 run_id TEXT REFERENCES runs(id), assessment INTEGER REFERENCES assessments(id),
 application_key TEXT REFERENCES application_results(key), render_key TEXT REFERENCES document_renders(key),
 view TEXT NOT NULL, PRIMARY KEY(run_id, assessment)
);
CREATE INDEX IF NOT EXISTS idx_assessment_documents ON assessment_documents(assessment, run_id);
CREATE INDEX IF NOT EXISTS idx_application_inputs
 ON application_results(json_extract(metadata,'$.input_hash'),created_at);
"""


REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_completion(
 run_id TEXT PRIMARY KEY REFERENCES runs(id), finished_at TEXT NOT NULL, seconds REAL
);
CREATE TABLE IF NOT EXISTS vacancy_processing(
 vacancy_id TEXT REFERENCES vacancies(id), run_id TEXT REFERENCES runs(id),
 PRIMARY KEY(vacancy_id,run_id)
);
CREATE INDEX IF NOT EXISTS idx_vacancy_processing_run ON vacancy_processing(run_id);
CREATE TABLE IF NOT EXISTS vacancy_review(
 vacancy_id TEXT PRIMARY KEY REFERENCES vacancies(id), notes TEXT NOT NULL DEFAULT '',
 version INTEGER NOT NULL DEFAULT 0, notes_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS status_history(
 id INTEGER PRIMARY KEY, vacancy_id TEXT NOT NULL REFERENCES vacancies(id),
 previous_status TEXT, status TEXT NOT NULL, changed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_status_history ON status_history(vacancy_id,id DESC);
CREATE TABLE IF NOT EXISTS enrichment_queue(
 revision TEXT PRIMARY KEY REFERENCES revisions(id), initial_key TEXT NOT NULL REFERENCES stage1_initial(key),
 state TEXT NOT NULL, remaining TEXT NOT NULL, attempts INTEGER NOT NULL,
 next_at TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_progress(
 analysis_key TEXT PRIMARY KEY REFERENCES analyses(key),
 state TEXT NOT NULL, completeness INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS vacancy_listing_groups(
 group_key TEXT NOT NULL, vacancy_id TEXT REFERENCES vacancies(id),
 PRIMARY KEY(group_key,vacancy_id)
);
CREATE TABLE IF NOT EXISTS vacancy_aliases(
 alias TEXT PRIMARY KEY REFERENCES vacancies(id), canonical_id TEXT NOT NULL REFERENCES vacancies(id)
);
CREATE TABLE IF NOT EXISTS history_conflicts(
 id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_attempts(
 run_id TEXT REFERENCES runs(id), application_key TEXT REFERENCES application_results(key),
 component TEXT NOT NULL, attempts INTEGER NOT NULL, PRIMARY KEY(run_id,application_key,component)
);
CREATE TABLE IF NOT EXISTS web_tasks(
 id TEXT PRIMARY KEY, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
 state TEXT NOT NULL, targets TEXT NOT NULL, parameters TEXT NOT NULL,
 created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
 total INTEGER NOT NULL, processed INTEGER NOT NULL DEFAULT 0,
 errors INTEGER NOT NULL DEFAULT 0, results TEXT NOT NULL DEFAULT '[]', error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_web_active ON web_tasks(fingerprint)
 WHERE state IN ('queued','running');
CREATE INDEX IF NOT EXISTS idx_web_queue ON web_tasks(state,created_at);
"""


class ReviewConflict(ValueError):
    pass


class Store:
    def __init__(self, path, *, existing=False, busy_timeout_ms=10000, readonly=False):
        self.path = Path(path)
        if not self.path.is_file():
            if existing or readonly:
                raise ValueError(f"База истории отсутствует: {self.path}")
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = open_private_file(self.path)
            os.close(fd)
        if self.path.is_symlink() or self.path.stat().st_nlink != 1:
            raise ValueError("Файл истории должен принадлежать только этой базе")
        uri = self.path.resolve().as_uri()+"?mode=ro" if readonly else self.path
        self.db = sqlite3.connect(uri, uri=readonly, timeout=busy_timeout_ms / 1000)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if readonly:
                self.db.execute("BEGIN")
                return
            if version != SCHEMA_VERSION:
                with exclusive(self.path.with_suffix(".migration.lock"), blocking=True):
                    self.migrate(existing)
            if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise ValueError("Каталог истории SQLite должен поддерживать WAL")
        except BaseException:
            self.db.close()
            raise

    def backup(self, label):
        target = self.path.with_name(f"{self.path.stem}.{label}-{uuid4().hex[:12]}.sqlite3")
        os.close(open_private_file(target))
        with closing(sqlite3.connect(target)) as backup:
            self.db.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Ошибка проверки резервной копии SQLite")
        return target

    def migrate(self, existing):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version == 0 and not existing:
            if self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                raise ValueError("Файл содержит чужую SQLite-схему")
        elif version not in {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}:
            raise ValueError(f"Версия SQLite {version} несовместима с {SCHEMA_VERSION}")
        if version:
            self.backup(f"schema-v{version}")
        # Widen the CHECK on outbound_actions without changing IDs or child references.
        rebuild = ""
        definition = self.db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='outbound_actions'").fetchone()
        if definition and "'block'" not in definition[0]:
            columns = [r["name"] for r in self.db.execute("PRAGMA table_info(outbound_actions)")]
            if not all(re.fullmatch("[a-z_]+", c) for c in columns):
                raise ValueError("Неизвестная структура очереди")
            names = ",".join(columns)
            create = ACTION_SCHEMA.split(";", 1)[0].replace("outbound_actions(", "actions_v11(")
            for field in ("claim_token TEXT", "write_started REAL"):
                if field.split()[0] in columns:
                    create += "; ALTER TABLE actions_v11 ADD COLUMN " + field
            rebuild = f"""{create};
                INSERT INTO actions_v11(rowid,{names}) SELECT rowid,{names} FROM outbound_actions;
                DROP TABLE outbound_actions;
                ALTER TABLE actions_v11 RENAME TO outbound_actions;"""
            self.db.execute("PRAGMA foreign_keys=OFF")
        with self.db:
            base = SCHEMA if not version else ""
            self.db.executescript(
                f"BEGIN IMMEDIATE; {rebuild} {base} {EXTERNAL_SCHEMA} {SOURCE_SCHEMA} {DOCUMENT_SCHEMA} {REVIEW_SCHEMA} {ACTION_SCHEMA}"
            )
            self.db.execute("""CREATE INDEX IF NOT EXISTS idx_publication ON revisions(
                channel_id, unixepoch(json_extract(payload,'$.posted_at')))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS period_scans(
                run_id TEXT REFERENCES runs(id), channel_id TEXT REFERENCES channels(id),
                start TEXT NOT NULL, end TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'pending', fetched INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(run_id,channel_id,start), CHECK(start<end))""")
            if not version:
                self.db.execute("INSERT INTO identity VALUES(?)", (uuid4().hex,))
            elif version < 5:
                self.db.execute("""
                    INSERT INTO status_history(vacancy_id,status,changed_at)
                    SELECT vacancy_id,status,updated_at FROM user_statuses
                    WHERE vacancy_id NOT IN (SELECT vacancy_id FROM status_history)
                """)
                self.restore_completion()
                self.db.executemany("INSERT OR IGNORE INTO vacancy_listing_groups VALUES(?,?)", (
                    (group, row["vacancy_id"]) for row in self.db.execute(
                        "SELECT f.vacancy_id,a.result FROM assessments a JOIN facts f ON f.id=a.fact_id"
                    ) if (group := listing_group(read_json(row["result"])))
                ))
            for table, additions in (
                ("source_metadata", {"source_type": "TEXT NOT NULL DEFAULT 'unknown'"}),
                ("tasks", {"phase": "TEXT", "next_at": "TEXT", "last_at": "TEXT", "diagnostic": "TEXT",
                           "revisions": "TEXT"}),
                ("outbound_actions", {"claim_token": "TEXT", "write_started": "REAL"}),
                ("vacancy_review", {"status_version": "INTEGER NOT NULL DEFAULT 0",
                                    "notes_version": "INTEGER NOT NULL DEFAULT 0"}),
            ):
                columns = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
                for column, definition in additions.items():
                    if column not in columns:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            self.db.execute("""
                INSERT OR IGNORE INTO telegram_account_membership
                SELECT a.account,m.source_id,m.status,m.updated,m.left_at,m.excluded
                FROM telegram_membership m JOIN outbound_actions a ON a.source_id=m.source_id
                WHERE a.account IS NOT NULL AND a.finished=m.updated AND a.status=m.status AND a.dry_run=0
            """)
            self.db.execute("DROP INDEX IF EXISTS outbound_vacancy_reserved")
            self.db.execute("""
                CREATE UNIQUE INDEX outbound_vacancy_reserved ON outbound_actions(vacancy_id)
                WHERE status IN ('queued','waiting','held','checking_history','sending','sent',
                                 'partial_sent','partial_closed','delivery_unknown') AND vacancy_id IS NOT NULL
            """)
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_revision_latest ON revisions(latest_key)")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_alias_canonical ON vacancy_aliases(canonical_id)")
            self.db.execute("DROP INDEX IF EXISTS outbound_daily")
            self.db.execute("CREATE INDEX outbound_daily ON outbound_writes(transport,started,kind,action)")
            self.db.execute("DROP INDEX IF EXISTS outbound_source_reserved")
            self.db.execute("""
                CREATE UNIQUE INDEX outbound_source_reserved ON outbound_actions(source_id,coalesce(account,''))
                WHERE status IN ('queued','waiting','held','checking_history','sending','delivery_unknown')
                AND source_id IS NOT NULL
            """)
            self.db.execute("""CREATE TABLE IF NOT EXISTS policy_history(
                id INTEGER PRIMARY KEY, assessment INTEGER NOT NULL REFERENCES assessments(id),
                previous TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS assessment_queue(
                assessment INTEGER PRIMARY KEY REFERENCES assessments(id), reason TEXT NOT NULL, created_at TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS digest_parts(
                key TEXT PRIMARY KEY, result TEXT NOT NULL, created_at TEXT NOT NULL)""")
            self.db.execute("""UPDATE tasks SET phase=coalesce(json_extract(r.details,'$.phase'),cast(tasks.stage AS TEXT)),
                diagnostic=json_extract(r.details,'$.diagnostic'),last_at=r.started_at
                FROM requests r WHERE tasks.last_request=r.id AND tasks.last_at IS NULL""")
            if version and (self.db.execute("PRAGMA foreign_key_check").fetchone()
                            or self.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"):
                raise ValueError("Нарушена целостность SQLite после переноса")
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.db.execute("PRAGMA foreign_keys=ON")

    def restore_completion(self, archive_directory=None):
        for run_id, state in self.db.execute(
            "SELECT id,state FROM runs WHERE state IN ('completed','completed_with_errors','completed_with_pending_external','completed_with_deferred_tasks','completed_with_manual_review') "
            "AND id NOT IN (SELECT run_id FROM run_completion)"
        ):
            if not RUN_DIRECTORY.fullmatch(run_id):
                continue
            parent = archive_directory or self.path.parent
            directory = parent if parent.name == run_id else parent / run_id
            manifest = directory / "manifest.json"
            if directory.is_symlink() or manifest.is_symlink():
                continue
            try:
                record = read_json(manifest.read_text(encoding="utf-8"))
                ended = datetime.fromisoformat(record["finished_at"])
                if (ended.utcoffset() is None or record.get("run_id") != run_id
                        or record.get("state") != state):
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            self.record_completion(run_id, ended.isoformat(), None, commit=False)

    def record_completion(self, run_id, ended, seconds, *, commit=True):
        self.db.execute("INSERT OR REPLACE INTO run_completion VALUES(?,?,?)", (run_id, ended, seconds))
        self.db.execute("""
            INSERT OR IGNORE INTO vacancy_processing
            SELECT f.vacancy_id,rp.run_id FROM run_posts rp
            JOIN assessments a ON a.analysis_key=rp.analysis_key JOIN facts f ON f.id=a.fact_id
            WHERE rp.run_id=? AND (rp.state='done' OR json_extract(a.result,'$.assessment_state')='final')
              AND rp.origin!='status'
        """, (run_id,))
        if commit:
            self.db.commit()

    @staticmethod
    def vacancy_times_query(where=""):
        return f"""
            WITH ordered AS (
                SELECT p.vacancy_id,p.run_id,r.finished_at,
                    row_number() OVER (PARTITION BY p.vacancy_id ORDER BY julianday(r.finished_at),p.run_id) AS first,
                    row_number() OVER (PARTITION BY p.vacancy_id ORDER BY julianday(r.finished_at) DESC,p.run_id DESC) AS last
                FROM vacancy_processing p JOIN run_completion r ON r.run_id=p.run_id
                {where}
            )
            SELECT vacancy_id,max(CASE WHEN first=1 THEN finished_at END) AS first_processed_at,
                   max(CASE WHEN last=1 THEN finished_at END) AS last_processed_at,
                   max(CASE WHEN first=1 THEN run_id END) AS first_processed_run_id,
                   max(CASE WHEN last=1 THEN run_id END) AS last_processed_run_id
            FROM ordered GROUP BY vacancy_id
        """

    def vacancy_times(self, vacancy=None, *, scope=None):
        if vacancy:
            scope = [vacancy]
        where = "WHERE p.vacancy_id IN (SELECT value FROM json_each(?))" if scope is not None else ""
        rows = self.db.execute(self.vacancy_times_query(where), (canonical(scope),) if where else ())
        return {row["vacancy_id"]: dict(row) for row in rows}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def add_run(self, run_id, mode, started_at, details, *, track_sources=True):
        with self.db:
            self.db.execute("INSERT INTO runs VALUES (?,?, 'running', ?,?,NULL)",
                            (run_id, mode, started_at, canonical(details)))
            if track_sources:
                self.db.execute("INSERT INTO source_tracking VALUES(?)", (run_id,))

    def run_state(self, run_id, state, report=None):
        with self.db:
            self.db.execute("UPDATE runs SET state=?, report=COALESCE(?,report) WHERE id=?",
                            (state, canonical(report) if report is not None else None, run_id))

    def get_run(self, run_id):
        row = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"Запуск отсутствует в истории: {run_id}")
        return dict(row)

    def observe_sources(self, sources, account, cutoff):
        sources = list(sources)
        with self.db:
            self.db.executemany("""
                INSERT INTO channels(id,title,first_cutoff) VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title
            """, ((s.key, s.title, cutoff) for s in sources))
            self.db.executemany("""
                INSERT INTO source_metadata(channel_id,username,source_type) VALUES(?,?,?)
                ON CONFLICT(channel_id) DO UPDATE SET username=excluded.username,
                source_type=CASE WHEN excluded.source_type='unknown' THEN source_type ELSE excluded.source_type END
            """, ((s.key, s.username, s.kind) for s in sources))
            if account:
                self.db.executemany("""
                    INSERT INTO telegram_source_state(account,source_id,availability,updated)
                    VALUES(?,?,?,strftime('%s','now')) ON CONFLICT(account,source_id)
                    DO UPDATE SET availability=excluded.availability,updated=excluded.updated
                """, ((account, s.key, s.availability) for s in sources))

    def copy_source_settings(self, previous):
        # Preferences have no FK to posts/channels, so a clean history stays empty.
        if previous.execute("SELECT 1 FROM sqlite_master WHERE name='telegram_source_state'").fetchone():
            self.db.executemany("""
                INSERT INTO telegram_source_state(account,source_id,manual,blocked) VALUES(?,?,?,?)
                ON CONFLICT(account,source_id) DO UPDATE SET manual=excluded.manual,
                blocked=coalesce(excluded.blocked,blocked)
            """, previous.execute("SELECT account,source_id,manual,blocked FROM telegram_source_state"))

    def scan_state(self, run_id, channel_id, title, cutoff, *, username=None, resolved=False):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO channels(id,title,first_cutoff) VALUES(?,?,?)",
                            (channel_id, title, cutoff))
            self.db.execute("UPDATE channels SET title=? WHERE id=?", (title, channel_id))
            if resolved:
                self.db.execute("INSERT INTO source_metadata(channel_id,username) VALUES(?,?) ON CONFLICT(channel_id) "
                                "DO UPDATE SET username=excluded.username", (channel_id, username))
            self.db.execute(
                "INSERT OR IGNORE INTO scans(run_id,channel_id,original_cursor) "
                "SELECT ?,id,cursor FROM channels WHERE id=?", (run_id, channel_id),
            )
        return self.current_scan(run_id, channel_id)

    def current_scan(self, run_id, channel_id):
        return self.db.execute("SELECT * FROM scans JOIN channels ON id=channel_id WHERE run_id=? AND id=?",
                               (run_id, channel_id)).fetchone()

    def save_page(self, run_id, channel_id, page, phase, *, next_phase=None, cursor=None, interval=None):
        counts = {"fetched": len(page), "new_posts": 0, "edited_posts": 0, "unchanged_posts": 0}
        with self.db:
            tracked = self.db.execute("SELECT 1 FROM source_tracking WHERE run_id=?", (run_id,)).fetchone()
            for post in page:
                message_id = post["message_id"]
                revision = "p_" + digest(post)
                existing = self.db.execute(
                    "SELECT current_revision FROM posts WHERE channel_id=? AND message_id=?", (channel_id, message_id)
                ).fetchone()
                if interval and existing and existing["current_revision"] != revision:
                    previous = read_json(self.db.execute("SELECT payload FROM revisions WHERE id=?",
                                                        (existing["current_revision"],)).fetchone()[0])
                    # A channel rename changes the display URL, not the publication.
                    if all(previous.get(k) == post.get(k) for k in ("content","posted_at","edit_date")):
                        revision = existing["current_revision"]
                if tracked and existing and existing["current_revision"] == revision:
                    self.record_source_read(run_id, channel_id, message_id, revision)
                if existing is None:
                    self.db.execute("INSERT INTO posts VALUES(?,?,NULL)", (channel_id, message_id))
                elif existing["current_revision"] == revision:
                    counts["unchanged_posts"] += 1
                    continue
                origin = "new" if existing is None else "edited"
                counts["new_posts" if origin == "new" else "edited_posts"] += 1
                self.db.execute("INSERT OR IGNORE INTO revisions(id,channel_id,message_id,payload,seen_at) VALUES(?,?,?,?,?)",
                                (revision, channel_id, message_id, canonical(post), utcnow()))
                self.db.execute("UPDATE posts SET current_revision=? WHERE channel_id=? AND message_id=?",
                                (revision, channel_id, message_id))
                self.db.execute("INSERT OR IGNORE INTO run_posts(run_id,revision,origin) VALUES(?,?,?)",
                                (run_id, revision, origin))
                if tracked:
                    self.record_source_read(run_id, channel_id, message_id, revision)
            self.db.execute(
                "UPDATE scans SET fetched=fetched+:fetched,new_posts=new_posts+:new_posts,"
                "edited_posts=edited_posts+:edited_posts,unchanged_posts=unchanged_posts+:unchanged_posts "
                "WHERE run_id=:run AND channel_id=:channel",
                counts | {"run": run_id, "channel": channel_id},
            )
            filtered = getattr(page, "consumed", len(page)) - len(page)
            if filtered:
                self.db.execute("""
                    UPDATE runs SET details=json_set(details,'$.filtered_messages',
                        coalesce(json_extract(details,'$.filtered_messages'),0)+?) WHERE id=?
                """, (filtered, run_id))
            if interval:
                start, state = interval
                changed = self.db.execute("""
                    UPDATE period_scans SET cursor=?,state=?,fetched=fetched+?
                    WHERE run_id=? AND channel_id=? AND start=? AND state!='done'
                """, (cursor, state, len(page), run_id, channel_id, start)).rowcount
                if changed != 1:
                    raise ValueError("Интервал недоступен для записи")
                self.db.executemany("""UPDATE run_posts SET state='skipped',origin='download'
                    WHERE run_id=? AND revision=?""", ((run_id, "p_" + digest(post)) for post in page))
                return counts
            if page or cursor is not None:
                last_id = cursor if cursor is not None else page[-1]["message_id"]
                if phase == "new":
                    self.db.execute("UPDATE channels SET cursor=MAX(cursor,?) WHERE id=?", (last_id, channel_id))
                else:
                    self.db.execute("UPDATE scans SET edit_cursor=? WHERE run_id=? AND channel_id=?",
                                    (last_id, run_id, channel_id))
            if next_phase:
                self.db.execute("UPDATE scans SET phase=? WHERE run_id=? AND channel_id=?",
                                (next_phase, run_id, channel_id))
                if phase == "new":
                    self.db.execute("UPDATE channels SET initialized=1 WHERE id=?", (channel_id,))
                if next_phase == "done":
                    self.db.execute("UPDATE channels SET completed_at=? WHERE id=?", (utcnow(), channel_id))
        return counts

    def record_source_read(self, run_id, channel_id, message_id, revision):
        self.db.execute("INSERT INTO source_post_reads VALUES(?,?,?,?) "
                        "ON CONFLICT(run_id,channel_id,message_id) DO UPDATE SET revision=excluded.revision",
                        (run_id, channel_id, message_id, revision))

    def source_cache_hit(self, run_id, phase, key, *, letter=False, revisions=()):
        if letter:
            self.db.execute("""
                INSERT OR IGNORE INTO source_cache_hits
                SELECT rl.run_id,?,f.vacancy_id,rl.letter_key,r.channel_id
                FROM run_letters rl JOIN assessments a ON a.id=rl.assessment JOIN facts f ON f.id=a.fact_id
                JOIN vacancy_sources vs ON vs.assessment=a.id JOIN revisions r ON r.id=vs.revision
                JOIN posts p ON p.current_revision=r.id
                JOIN source_tracking t ON t.run_id=rl.run_id
                WHERE rl.run_id=? AND rl.letter_key=? AND r.latest_key=a.analysis_key
            """, (phase, run_id, key))
        else:
            self.db.executemany("""
                INSERT OR IGNORE INTO source_cache_hits
                SELECT t.run_id,?,r.id,?,r.channel_id FROM revisions r
                JOIN source_tracking t ON t.run_id=? WHERE r.id=?
            """, ((phase, key, run_id, revision) for revision in revisions))

    def attribute_external(self, run_id, resources, revisions):
        self.db.executemany("""
            INSERT OR IGNORE INTO source_external_links
            SELECT t.run_id,?,r.channel_id FROM revisions r JOIN source_tracking t ON t.run_id=? WHERE r.id=?
        """, ((key, run_id, revision) for key in set(resources) for revision in revisions))

    def plan_posts(self, run_id, *, limit=None, retry=False, reprocess=None, source_run=None, refresh=(),
                   backlog_cutoff=None, backlog_limit=None, only_revision=None, disabled_types=()):
        if reprocess:
            candidates = self.db.execute("SELECT id,'reprocess' AS origin FROM revisions WHERE id=?", (reprocess,)).fetchall()
            if not candidates:
                raise ValueError(f"Ревизия не найдена: {reprocess}")
        elif source_run:
            candidates = self.db.execute(
                "SELECT r.id, rp.origin FROM run_posts rp JOIN revisions r ON r.id=rp.revision "
                "JOIN posts p ON p.current_revision=r.id "
                "WHERE rp.run_id=? AND rp.state NOT IN ('done','skipped') AND "
                "((r.latest_key IS NULL OR rp.origin IN ('reprocess','refresh')) "
                "AND (rp.analysis_key IS NULL OR NOT EXISTS(SELECT 1 FROM analyses WHERE key=rp.analysis_key)) "
                "OR EXISTS(SELECT 1 FROM enrichment_queue q WHERE q.revision=r.id AND q.state IN ('pending','partial')) "
                "OR EXISTS(SELECT 1 FROM analysis_progress a WHERE a.analysis_key=r.latest_key AND a.state IN ('partial','preliminary'))) "
                "ORDER BY r.seen_at",
                (source_run,),
            )
            if only_revision:
                candidates = list(candidates)
                selected = {only_revision} if isinstance(only_revision,str) else set(only_revision)
                # Additional analysis is opt-in. Never spend quota on this queue in a general retry.
                extra = selected - {row["id"] for row in candidates}
                if extra:
                    candidates.extend(self.db.execute("""
                        SELECT DISTINCT r.id,'refresh' AS origin FROM assessment_queue q
                        JOIN assessments a ON a.id=q.assessment JOIN analyses s ON s.key=a.analysis_key
                        JOIN revisions r ON r.id=s.original_revision JOIN posts p ON p.current_revision=r.id
                        JOIN run_posts rp ON rp.revision=r.id
                        WHERE rp.run_id=? AND r.id IN (SELECT value FROM json_each(?))
                    """, (source_run, canonical(sorted(extra)))))
                candidates = [row for row in candidates if row["id"] in selected]
                if len(candidates)!=len(selected):
                    raise ValueError("Ревизия отсутствует в незавершённых задачах этого запуска")
        elif retry:
            candidates = self.db.execute(
                "SELECT r.id, CASE WHEN max(rp.origin='reprocess') THEN 'reprocess' WHEN max(rp.origin='refresh') THEN 'refresh' ELSE 'pending' END AS origin "
                "FROM run_posts rp JOIN revisions r ON r.id=rp.revision JOIN posts p ON p.current_revision=r.id "
                "WHERE rp.state NOT IN ('done','skipped','manual_review') AND "
                "NOT EXISTS(SELECT 1 FROM enrichment_queue q WHERE q.revision=r.id AND q.state='manual_review') AND "
                "((r.latest_key IS NULL OR rp.origin IN ('reprocess','refresh')) "
                "AND (rp.analysis_key IS NULL OR NOT EXISTS(SELECT 1 FROM analyses WHERE key=rp.analysis_key)) "
                "OR EXISTS(SELECT 1 FROM enrichment_queue q WHERE q.revision=r.id AND q.state IN ('pending','partial')) "
                "OR EXISTS(SELECT 1 FROM analysis_progress a WHERE a.analysis_key=r.latest_key AND a.state IN ('partial','preliminary'))) "
                "GROUP BY r.id ORDER BY r.seen_at"
            )
        else:
            candidates = self.db.execute(
                "SELECT r.id,'pending' AS origin FROM revisions r JOIN posts p ON p.current_revision=r.id "
                "WHERE (? IS NULL OR r.seen_at>=?) "
                "AND NOT EXISTS(SELECT 1 FROM run_posts rp WHERE rp.run_id=? AND rp.revision=r.id) "
                "AND (r.latest_key IS NULL OR EXISTS ("
                "                    SELECT 1 FROM enrichment_queue q WHERE q.revision=r.id"
                "                    AND q.state IN ('pending','partial') AND (q.next_at IS NULL OR julianday(q.next_at)<=julianday('now'))"
                "                ) OR EXISTS(SELECT 1 FROM analysis_progress ap WHERE ap.analysis_key=r.latest_key "
                "AND ap.state='partial' AND NOT EXISTS(SELECT 1 FROM enrichment_queue q WHERE q.revision=r.id))) "
                "ORDER BY r.seen_at LIMIT ?",
                (backlog_cutoff, backlog_cutoff, run_id, backlog_limit or -1),
            )
        with self.db:
            bound = self.db.execute(
                "SELECT COUNT(*) FROM run_posts WHERE run_id=? AND state!='done'", (run_id,),
            ).fetchone()[0]
            excluded = set()
            if not (reprocess or source_run or retry):
                account = self.db.execute("SELECT json_extract(details,'$.telegram_account') FROM runs WHERE id=?",
                                          (run_id,)).fetchone()[0]
                collecting = bool(account)
                if not account:
                    last = self.db.execute("""SELECT json_extract(details,'$.telegram_account') FROM runs
                        WHERE json_extract(details,'$.telegram_account') IS NOT NULL
                        ORDER BY started_at DESC LIMIT 1""").fetchone()
                    account = last[0] if last else None
                excluded = {r[0] for r in self.db.execute("""
                    SELECT r.id FROM revisions r JOIN source_metadata m ON r.channel_id=m.channel_id
                    LEFT JOIN telegram_source_state s ON s.account=? AND s.source_id=r.channel_id
                    WHERE (s.manual OR s.blocked OR m.source_type IN (SELECT value FROM json_each(?)))
                        OR (r.channel_id LIKE 'u:%' AND (
                            r.channel_id NOT LIKE coalesce('u:'||?||':%', '') OR
                            (? AND NOT EXISTS (SELECT 1 FROM scans WHERE run_id=? AND channel_id=r.channel_id))))
                """, (account, canonical(list(disabled_types)), account, collecting, run_id))}
            for row in [*candidates, *refresh]:
                if row["id"] in excluded:
                    continue
                if limit is not None and bound >= limit:
                    break
                bound += self.db.execute(
                    "INSERT OR IGNORE INTO run_posts(run_id,revision,origin) VALUES(?,?,?)",
                    (run_id, row["id"], row["origin"]),
                ).rowcount
        return self.db.execute(
            "SELECT rp.*,r.payload,r.latest_key FROM run_posts rp JOIN revisions r ON r.id=rp.revision "
            "WHERE run_id=? AND state NOT IN ('done','skipped') ORDER BY rp.analysis_key IS NULL,rp.origin='refresh',r.seen_at LIMIT ?",
            (run_id, limit or -1),
        ).fetchall()

    def bind_analysis(self, run_id, revision, key):
        self.db.execute("UPDATE run_posts SET analysis_key=? WHERE run_id=? AND revision=?",
                        (key, run_id, revision))

    def attach_analysis(self, run_id, key, *, state="final", completeness=100):
        self.db.execute("INSERT OR IGNORE INTO analysis_progress VALUES(?,?,?)", (key, state, completeness))
        self.db.execute(
            "INSERT OR IGNORE INTO vacancy_sources "
            "SELECT a.id,rp.revision FROM assessments a JOIN run_posts rp ON a.analysis_key=rp.analysis_key "
            "WHERE rp.run_id=? AND a.analysis_key=? AND rp.state!='done'", (run_id, key),
        )
        self.db.execute(
            "UPDATE revisions SET latest_key=?,latest_run=? WHERE id IN "
            "(SELECT revision FROM run_posts WHERE run_id=? AND analysis_key=? AND state!='done') AND "
            "(latest_key IS NULL OR (coalesce((SELECT completeness FROM analysis_progress "
            "WHERE analysis_key=latest_key),100) <= ? AND (latest_run IS NULL OR "
            "(SELECT started_at FROM runs WHERE id=latest_run) <= (SELECT started_at FROM runs WHERE id=?))))",
            (key, run_id, run_id, key, completeness, run_id),
        )
        if state == "preliminary":
            self.db.execute("UPDATE run_posts SET error=coalesce(error,'awaiting_enrichment') "
                            "WHERE run_id=? AND analysis_key=? AND state='pending'", (run_id, key))
        if state == "final":
            self.db.execute("UPDATE run_posts SET state='done',error=NULL WHERE run_id=? AND analysis_key=?",
                            (run_id, key))

    def save_analysis(self, run_id, key, version, revision, result, resumes, *, identities=None,
                      source_scope=None, state="final", completeness=100, positions=None):
        self.db.execute("INSERT INTO analyses VALUES(?,?,?,?,?)",
                        (key, version, revision, canonical(result), utcnow()))
        if positions is None:
            positions = range(len(result["vacancies"]))
        for position, item in zip(positions, result["vacancies"], strict=True):
            identity, aliases = (identities or {}).get(position, (None, ()))
            vacancy_id, fact_id = vacancy_identity(item, key, position, identity=identity, source_scope=source_scope)
            if identity:
                mapped = self.db.execute("SELECT vacancy_id FROM external_vacancy_ids WHERE identity=?",
                                         (identity,)).fetchone()
                legacy = {
                    candidate for url in aliases if url
                    if self.db.execute("SELECT 1 FROM vacancies WHERE id=?",
                                       (candidate := "v_" + digest(["url", url]),)).fetchone()
                }
                if mapped:
                    legacy.add(mapped[0])
                    vacancy_id = mapped[0]
                elif len(legacy) == 1:
                    vacancy_id = next(iter(legacy))
                if len(legacy) > 1:
                    self.db.execute("INSERT OR IGNORE INTO external_identity_conflicts VALUES(?,?,?)",
                                    (key, identity, canonical(sorted(legacy))))
                # If a v1 listing had identical facts, retain its compatible draft.
                legacy_item = {name: value for name, value in item.items() if name != "identity_link_id"}
                legacy_vacancy, legacy_fact = vacancy_identity(legacy_item, key, position)
                if legacy_vacancy == vacancy_id and self.db.execute("SELECT 1 FROM facts WHERE id=?",
                                                                    (legacy_fact,)).fetchone():
                    fact_id = legacy_fact
            group = listing_group(item)
            known_fact = self.db.execute("SELECT vacancy_id FROM facts WHERE id=?", (fact_id,)).fetchone()
            if known_fact:
                vacancy_id = known_fact[0]
            elif group and not identity:
                matches = set()
                for candidate in self.db.execute("""
                    SELECT g.vacancy_id,a.result FROM vacancy_listing_groups g JOIN facts f ON f.vacancy_id=g.vacancy_id
                    JOIN assessments a ON a.fact_id=f.id WHERE g.group_key=? AND a.analysis_key!=?
                    ORDER BY a.id DESC LIMIT 40
                """, (group, key)):
                    if same_listing(item, read_json(candidate["result"])):
                        matches.add(candidate["vacancy_id"])
                if len(matches) == 1:
                    vacancy_id = next(iter(matches))
            self.db.execute("INSERT OR IGNORE INTO vacancies VALUES(?)", (vacancy_id,))
            if group:
                self.db.execute("INSERT OR IGNORE INTO vacancy_listing_groups VALUES(?,?)", (group, vacancy_id))
            if identity:
                self.db.execute("INSERT OR IGNORE INTO external_vacancy_ids VALUES(?,?)", (identity, vacancy_id))
            self.db.execute("INSERT OR IGNORE INTO facts VALUES(?,?)", (fact_id, vacancy_id))
            resume = resumes.get(item.get("resume_id"))
            self.db.execute(
                "INSERT INTO assessments(analysis_key,position,fact_id,result,resume_name,resume_hash) "
                "VALUES(?,?,?,?,?,?)",
                (key, position, fact_id, canonical(item), resume["name"] if resume else None,
                 digest(resume) if resume else None),
            )
        self.attach_analysis(run_id, key, state=state, completeness=completeness)

    def analysis_exists(self, key):
        return self.db.execute("SELECT 1 FROM analyses WHERE key=?", (key,)).fetchone() is not None

    def register_task(self, run_id, stage, key, item_id):
        self.db.execute("INSERT OR IGNORE INTO tasks(run_id,stage,key,item_id) VALUES(?,?,?,?)",
                        (run_id, stage, key, item_id))
        return dict(self.db.execute("SELECT * FROM tasks WHERE run_id=? AND stage=? AND key=?",
                                    (run_id, stage, key)).fetchone())

    def start_attempt(self, run_id, stage, request_id, jobs):
        with self.db:
            self.db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,'running',NULL)",
                            (request_id, run_id, stage, utcnow(), len(jobs), sum(bool(j.attempts or j.attempts_used) for j in jobs)))
            tracked = self.db.execute("SELECT 1 FROM source_tracking WHERE run_id=?", (run_id,)).fetchone()
            for job in jobs:
                if job.document_key:
                    self.db.executemany("""
                        INSERT INTO document_attempts VALUES(?,?,?,1) ON CONFLICT(run_id,application_key,component)
                        DO UPDATE SET attempts=attempts+1
                    """, [(run_id, job.document_key, component) for component in job.payload.get("components", ())])
                if tracked:
                    self.record_source_request_item(run_id, stage, request_id, job)
                updated = self.db.execute("""
                    UPDATE tasks SET attempts=?,last_request=?,state='running',last_at=?,next_at=NULL,
                        diagnostic=NULL,error=NULL WHERE run_id=? AND stage=? AND key=?
                        AND state IN ('pending','failed') AND attempts=?
                """, (job.attempts + 1, request_id, utcnow(), run_id, stage, job.key, job.attempts))
                if updated.rowcount != 1:
                    raise RuntimeError("Задание уже занято или завершено")

        for job in jobs:
            job.attempts += 1

    def record_source_request_item(self, run_id, stage, request_id, job):
        if stage == 1:
            channels = self.db.execute("""
                SELECT r.channel_id FROM run_posts rp JOIN revisions r ON r.id=rp.revision
                WHERE rp.run_id=? AND rp.state!='done' AND (rp.analysis_key=?
                    OR rp.revision IN (SELECT value FROM json_each(?)))
            """, (run_id, job.key, canonical(job.source_revisions)))
        else:
            channels = self.db.execute("""
                SELECT r.channel_id FROM run_letters rl
                JOIN assessments a ON a.id=rl.assessment JOIN facts f ON f.id=a.fact_id
                JOIN assessments other ON other.fact_id=f.id
                JOIN vacancy_sources vs ON vs.assessment=other.id JOIN revisions r ON r.id=vs.revision
                JOIN posts p ON p.current_revision=r.id
                WHERE rl.run_id=? AND rl.letter_key=? AND r.latest_key=other.analysis_key
            """, (run_id, job.document_key or job.key))
        self.db.executemany("INSERT OR IGNORE INTO source_request_items VALUES(?,?,?,?)",
                            ((request_id, job.item_id, row[0], job.attempts > 0) for row in channels))

    def end_attempt(self, request_id, state, details):
        self.db.execute("UPDATE requests SET state=?,details=? WHERE id=?",
                        (state, canonical(details), request_id))

    def task_outcome(self, run_id, stage, key, state, error=None, correction=None, *, source_revisions=()):
        self.db.execute(
            "UPDATE tasks SET state=?,error=?,correction=?, next_at=CASE WHEN ?='pending' "
            "THEN coalesce(next_at,?) ELSE NULL END WHERE run_id=? AND stage=? AND key=?",
            (state, error, canonical(correction) if correction else None, state, utcnow(), run_id, stage, key),
        )
        if stage == 1 and state == "done":
            # Stage 1A may only have saved external requests. The final analysis
            # commit alone attaches assessments and marks posts as complete.
            return
        table, field = ("run_posts", "analysis_key") if stage == 1 else ("run_letters", "letter_key")
        if stage == 1 and source_revisions:
            self.db.execute("""
                UPDATE run_posts SET state=?,error=? WHERE run_id=? AND state!='done'
                AND revision IN (SELECT value FROM json_each(?))
            """, (state, error, run_id, canonical(source_revisions)))
            return
        self.db.execute(f"UPDATE {table} SET state=?,error=? WHERE run_id=? AND {field}=?",
                        (state, error, run_id, key))

    def recover_attempts(self, run_id, diagnostics):
        requests = self.db.execute("SELECT id,stage FROM requests WHERE run_id=? AND state='running'",
                                   (run_id,)).fetchall()
        details = diagnostics.recover(requests)
        with self.db:
            for row in requests:
                self.db.execute("""UPDATE tasks SET state='pending',error='interrupted',next_at=?,diagnostic=?
                    WHERE last_request=? AND state IN ('running','pending')""",
                    (utcnow(), details.get(row["id"], {}).get("diagnostic") or row["id"], row["id"]))
                self.end_attempt(row["id"], "interrupted", details.get(row["id"], {"state": "interrupted"}))

    def resolve_vacancy(self, vacancy_id):
        visited = set()
        while vacancy_id not in visited:
            visited.add(vacancy_id)
            row = self.db.execute("SELECT canonical_id FROM vacancy_aliases WHERE alias=?", (vacancy_id,)).fetchone()
            if not row:
                return vacancy_id
            vacancy_id = row[0]
        raise ValueError("В истории обнаружен циклический алиас вакансии")

    def review(self, vacancy_id):
        vacancy_id = self.resolve_vacancy(vacancy_id)
        row = self.db.execute("""
            SELECT v.id AS vacancy_id,coalesce(s.status,?) AS status,s.updated_at AS status_updated_at,
                   coalesce(q.notes,'') AS notes,coalesce(q.version,0) AS version,q.notes_updated_at,
                   coalesce(q.status_version,0) AS status_version,coalesce(q.notes_version,0) AS notes_version
            FROM vacancies v LEFT JOIN user_statuses s ON s.vacancy_id=v.id
            LEFT JOIN vacancy_review q ON q.vacancy_id=v.id WHERE v.id=?
        """, (MANUAL_STATUSES[0], vacancy_id)).fetchone()
        if row is None:
            raise ValueError("Вакансия не найдена")
        return dict(row)

    def change_review(self, vacancy_id, *, status=None, notes=None, version=None):
        current = self.review(vacancy_id)
        vacancy_id = current["vacancy_id"]
        if version is not None and version != current["version"]:
            raise ReviewConflict("Статус или заметка уже изменились в другой вкладке")
        if status is not None and status not in MANUAL_STATUSES:
            raise ValueError("Неизвестный ручной статус")
        now = utcnow()
        changed_status = status is not None and status != current["status"]
        changed_notes = notes is not None and notes != current["notes"]
        if changed_status:
            self.db.execute("INSERT INTO user_statuses VALUES(?,?,?) ON CONFLICT(vacancy_id) DO UPDATE "
                            "SET status=excluded.status,updated_at=excluded.updated_at", (vacancy_id, status, now))
            self.db.execute("INSERT INTO status_history(vacancy_id,previous_status,status,changed_at) VALUES(?,?,?,?)",
                            (vacancy_id, current["status"], status, now))
        if changed_status or changed_notes:
            self.db.execute("""
                INSERT INTO vacancy_review(vacancy_id,notes,version,notes_updated_at,status_version,notes_version)
                VALUES(?,?,?,?,?,?) ON CONFLICT(vacancy_id) DO UPDATE SET notes=excluded.notes,
                version=excluded.version,notes_updated_at=excluded.notes_updated_at,
                status_version=excluded.status_version,notes_version=excluded.notes_version
            """, (vacancy_id, notes if changed_notes else current["notes"], current["version"] + 1,
                  now if changed_notes else current["notes_updated_at"],
                  current["status_version"] + changed_status, current["notes_version"] + changed_notes))
        return self.review(vacancy_id)

    def manual(self, vacancy_id, status):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.change_review(vacancy_id, status=status)

    def manual_statuses(self):
        return dict(self.db.execute("SELECT vacancy_id,status FROM user_statuses"))

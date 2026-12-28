"""Source statistics over the existing post, analysis and canonical vacancy history."""

import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from itertools import combinations
from statistics import mean, median
from zoneinfo import ZoneInfo

from .action_storage import source_summaries
from .dedup import safe_url
from .telegram_sources import LABELS, PERSONAL, post_url, source_actions, source_link
from .source_profiles import FLAGS, profile, salary_summary
from .util import canonical, digest, read_json, utcnow

SCHEMA_VERSION = 1
RATING_VERSION = 1
METHODOLOGY = {
    "identity": "Канонический ID вакансии из существующей дедупликации. Пересечения и эксклюзивность ограничены наблюдаемыми публикациями периода. Первенство и задержки считаются по времени Telegram, включая совместное первенство. Задержка эксклюзивной вакансии равна нулю.",
    "assessments": "Для каждой вакансии используется наиболее свежая по времени создания оценка, привязанная к актуальной публикации. Попадание в кэш меняет связь с публикацией и сохраняет время исходной оценки. Доля подходящих считается среди suitable и rejected. Ручная проверка учитывается отдельно.",
    "periods": "Календарные периоды отбирают публикации по времени Telegram и используют актуальные оценки. Ресурсы относятся к периодам по времени начала запуска. Снимок запуска сохраняет итог именно этого запуска.",
    "coverage": "Завершённые чтения и исходный горизонт каждого канала определяют полноту. Незавершённый или неизвестный охват, ошибки и неклассифицированные публикации понижают доверие.",
    "resources": "Показатели канала оценочные. Запрос делится поровну между переданными заданиями, а задание между связанными каналами. Время запросов суммируется, включая параллельные. Токены берутся только из usage провайдера. Внешние ресурсы делятся между каналами, запросившими ресурс.",
    "rating": "Взвешенное среднее доступных компонентов. Для объёмов и частот применяется x/(x+медиана положительных значений), для скорости 1/(1+медианная задержка в сутках). Частоты на 100 постов корректируются на sqrt(min(1, объём/порог)).",
    "profile": "Специализация и уровень определяются по заголовку, география по полю location, условия по явным формулировкам. Географий у вакансии может быть несколько. Суммы сгруппированы по валюте, периоду, налогам, занятости и типу числа.",
    "simulation": "Вакансия теряется при исключении всех её наблюдаемых источников. Задание ИИ входит в экономию только при исключении всех связанных с ним каналов. Доли батча и целиком исключаемые вызовы оцениваются по прежним запросам. Покрытие ретроспективное.",
}


def instant(value):
    result = datetime.fromisoformat(value)
    return result if result.tzinfo else result.replace(tzinfo=timezone.utc)


def ratio(numerator, denominator, scale=1):
    return numerator * scale / denominator if denominator else None


def current_posts(db):
    return db.execute("""
        SELECT r.id,r.channel_id,r.message_id,r.latest_key AS analysis_key,
            json_extract(r.payload,'$.posted_at') AS posted_at, json_extract(r.payload,'$.source_url') AS url,
            CASE WHEN ap.state IN ('preliminary','partial') THEN ap.state
                 WHEN x.kind IS NULL AND rp.state IN ('failed','skipped') THEN rp.state
                 WHEN x.kind IS NULL THEN 'unprocessed'
                 ELSE x.kind END AS kind FROM posts p JOIN revisions r ON r.id=p.current_revision
        LEFT JOIN (SELECT key,json_extract(result,'$.kind') AS kind FROM analyses) x ON x.key=r.latest_key
        LEFT JOIN analysis_progress ap ON ap.analysis_key=r.latest_key
        LEFT JOIN run_posts rp ON rp.rowid=(SELECT max(last.rowid) FROM run_posts last WHERE last.revision=r.id)
    """)


def run_posts(db, run_id):
    return db.execute("""
        WITH candidates AS (
            SELECT revision,1 AS observed FROM source_post_reads WHERE run_id=?
            UNION ALL
            SELECT revision,0 FROM run_posts WHERE run_id=?
        ), selected AS (
            SELECT r.id,r.channel_id,r.message_id,r.seen_at,r.payload, max(c.observed) AS observed
            FROM candidates c JOIN revisions r ON r.id=c.revision GROUP BY r.id
        ), ranked AS (
            SELECT s.*, row_number() OVER (
                PARTITION BY s.channel_id,s.message_id ORDER BY s.observed DESC,s.seen_at DESC,s.id
            ) AS rn FROM selected s
        ), resolved AS (
            SELECT r.*,
                CASE WHEN rp.revision IS NOT NULL THEN rp.analysis_key
                     WHEN rp.revision IS NULL THEN (
                         SELECT prior.analysis_key FROM run_posts prior JOIN runs rr ON rr.id=prior.run_id
                         WHERE prior.revision=r.id AND prior.state='done' AND rr.started_at<=selected_run.started_at
                         ORDER BY rr.started_at DESC,rr.id DESC LIMIT 1
                     ) END AS analysis_key,rp.state AS processing_state
            FROM ranked r JOIN runs selected_run ON selected_run.id=?
            LEFT JOIN run_posts rp ON rp.run_id=selected_run.id AND rp.revision=r.id
            WHERE r.rn=1
        )
        SELECT r.id,r.channel_id,r.message_id,r.analysis_key,
            json_extract(r.payload,'$.posted_at') AS posted_at,json_extract(r.payload,'$.source_url') AS url,
            CASE WHEN ap.state IN ('preliminary','partial') THEN ap.state
                 WHEN a.key IS NULL THEN coalesce(r.processing_state,'unprocessed')
                 ELSE json_extract(a.result,'$.kind') END AS kind
        FROM resolved r LEFT JOIN analyses a ON a.key=r.analysis_key
        LEFT JOIN analysis_progress ap ON ap.analysis_key=r.analysis_key
    """, (run_id, run_id, run_id))


def load_vacancies(db, analysis_keys):
    definitions, by_analysis, active = {}, defaultdict(list), {}
    for row in db.execute("""
        SELECT a.id,a.analysis_key,a.result,f.vacancy_id,s.created_at,
               updates.latest_assessment_at,coalesce(json_extract(a.result,'$.assessment_state'),ap.state,'final') AS processing_state
        FROM assessments a JOIN facts f ON f.id=a.fact_id JOIN analyses s ON s.key=a.analysis_key
        LEFT JOIN analysis_progress ap ON ap.analysis_key=a.analysis_key
        LEFT JOIN (
            SELECT r.latest_key AS key,max(rr.started_at) AS latest_assessment_at
            FROM posts p JOIN revisions r ON r.id=p.current_revision JOIN runs rr ON rr.id=r.latest_run
            GROUP BY r.latest_key
        ) updates ON updates.key=a.analysis_key
        WHERE a.analysis_key IN (SELECT value FROM json_each(?))
        ORDER BY a.id
    """, (canonical(sorted(analysis_keys)),)):
        vacancy_id, assessment = row["vacancy_id"], row["id"]
        by_analysis[row["analysis_key"]].append((vacancy_id, assessment))
        item = read_json(row["result"])
        definitions[assessment] = profile(item) | {
            "title": item["title"], "company": item.get("company"), "salary": item.get("salary"),
            "match_percent": item.get("match_percent") if row["processing_state"] == "final" else None,
            "decision": item.get("decision") if row["processing_state"] == "final" else "unassessed",
            "url": safe_url(item.get("opening_url")),
        }
        timestamp = row["latest_assessment_at"]
        if timestamp:
            order = (row["processing_state"] == "final", instant(row["created_at"]), instant(timestamp), assessment)
            if vacancy_id not in active or order > active[vacancy_id][0]:
                active[vacancy_id] = (order, assessment)
    return definitions, by_analysis, {key: value[1] for key, value in active.items()}


def request_tokens(usage):
    usage = usage or {}
    if type(usage.get("total_tokens")) is int and usage["total_tokens"] >= 0:
        return usage["total_tokens"]
    numbers = [usage.get(key) for key in ("input_tokens", "output_tokens")]
    return sum(numbers) if all(type(n) is int and n >= 0 for n in numbers) else None


def resource_data(db):
    resources = defaultdict(lambda: defaultdict(Counter))
    totals = defaultdict(Counter)
    assigned = defaultdict(lambda: defaultdict(dict))
    dependencies = defaultdict(lambda: defaultdict(Counter))
    stage1_dependencies = defaultdict(set)
    for row in db.execute("SELECT * FROM source_request_items"):
        assigned[row["request_id"]][row["item"]][row["channel_id"]] = row["retry"]
    revision_channels = dict(db.execute("SELECT id,channel_id FROM revisions"))
    stage1_posts, stage2_items, misses = defaultdict(set), defaultdict(set), defaultdict(set)

    for request in db.execute("SELECT * FROM requests"):
        run, stage = request["run_id"], request["stage"]
        detail = read_json(request["details"]) if request["details"] else {}
        if detail.get("invoked") is False:
            continue
        if detail.get("invoked") is not True and request["state"] in {"running", "interrupted"}:
            totals[run]["unknown_invocation_requests"] += 1
            continue
        duration = detail.get("duration_seconds")
        tokens = None if detail.get("usage_estimated") else request_tokens(detail.get("usage"))
        totals[run]["ai_requests"] += 1
        totals[run]["retry_requests"] += int(request["retry_count"] > 0)
        if duration is not None:
            totals[run]["request_seconds"] += duration
        if tokens is not None:
            totals[run]["measured_tokens"] += tokens
            totals[run]["requests_with_tokens"] += 1
        bindings = assigned[request["id"]]
        complete_request = len(bindings) == request["item_count"] and bool(bindings)
        if complete_request:
            all_sources = tuple(sorted({channel for channels in bindings.values() for channel in channels}))
            dependencies[run][all_sources]["fully_removable_requests"] += 1
        for item, channels in bindings.items():
            share = 1 / (request["item_count"] * len(channels))
            dependencies[run][tuple(sorted(channels))]["ai_request_equivalents_saved"] += 1 / request["item_count"]
            if stage == 1:
                stage1_dependencies[run, item].update(channels)
            for channel, retry in channels.items():
                key = (run, channel)
                values = resources[run][channel]
                values["ai_requests"] += share
                totals[run]["allocated_ai_requests"] += share
                values["retry_requests"] += share * (request["retry_count"] > 0)
                values["retry_items"] += retry / len(channels)
                values["analysis_errors"] += (item in detail.get("failed", {})) / len(channels)
                values["request_seconds"] += (duration or 0) * share
                values["requests_with_duration"] += share * (duration is not None)
                values["requests_with_tokens"] += share * (tokens is not None)
                values["measured_tokens"] += (tokens or 0) * share
                misses[key].add((stage, detail.get("phase"), item))
                if stage == 1 and revision_channels.get(item) == channel:
                    stage1_posts[key].add(item)
                if stage == 2:
                    stage2_items[key].add(item)

    for (run, channel), items in misses.items():
        resources[run][channel].update(cache_misses=len(items),
                                       stage1_posts=len(stage1_posts[run, channel]),
                                       stage2_vacancies=len(stage2_items[run, channel]))
    for (run, _), channels in stage1_dependencies.items():
        dependencies[run][tuple(sorted(channels))]["ai_posts_saved_estimate"] += 1
    for row in db.execute("SELECT run_id,channel_id,COUNT(*) FROM source_cache_hits GROUP BY run_id,channel_id"):
        resources[row[0]][row[1]]["cache_hits"] += row[2]
    consumers = defaultdict(set)
    for row in db.execute("SELECT * FROM source_external_links"):
        consumers[row["run_id"], row["resource_key"]].add(row["channel_id"])
    for row in db.execute("""
        SELECT pin.run_id,pin.resource_key,pin.cached,a.status,a.details FROM run_external pin
        JOIN external_attempts a ON a.id=pin.attempt_id
    """):
        run, resource = row["run_id"], row["resource_key"]
        channels = consumers[run, resource]
        totals[run]["external_resources"] += 1
        totals[run]["allocated_external_resources"] += bool(channels)
        details = read_json(row["details"])
        local = details.get("method")=="local_telegram" or any(attempt.get("status") == "local_telegram" for attempt in details.get("attempts", []))
        totals[run]["external_loads"] += not row["cached"] and not local
        totals[run]["external_cache_hits"] += bool(row["cached"])
        totals[run]["external_errors"] += row["status"] != "success"
        for channel in channels:
            values = resources[run][channel]
            values["external_loads"] += (not row["cached"] and not local) / len(channels)
            values["external_cache_hits"] += bool(row["cached"]) / len(channels)
            values["external_errors"] += (row["status"] != "success") / len(channels)
    return resources, totals, dependencies


def scan_history(db, run_records, anchor, selected, current_errors):
    scans, errors, seen_fetch, globally_failed = defaultdict(list), defaultdict(set), [], []
    # Only Telegram collection has scan coverage. AI retries still contribute
    # assessments and costs, even when they use the same fresh namespace.
    fetch_runs = {}
    for row in db.execute("""SELECT id,json_extract(report,'$.stats.operational_errors') AS errors,details
                             FROM runs WHERE mode NOT IN ('web','external')"""):
        run = row["id"]
        options = read_json(row["details"])
        if (options.get("period") or run not in run_records or run_records[run] > anchor or
                options.get("stage") not in {None, "fetch"} or options.get("retry")
                or options.get("reprocess") or options.get("source_run")):
            continue
        stamp = fetch_runs[run] = run_records[run]
        seen_fetch.append(stamp)
        operations = current_errors if run == selected else read_json(row["errors"] or "[]")
        for error in operations:
            if error.get("stage") != "fetch":
                continue
            if error.get("component") == "channel_scan":
                errors[error.get("channel_id")].add(run)
            elif error.get("component") in {"channel_resolution", "folder", "connection"}:
                globally_failed.append((stamp, run, error.get("component"), error.get("configured_channel")))
    for row in db.execute("SELECT * FROM scans"):
        run = row["run_id"]
        if run in fetch_runs:
            scans[row["channel_id"]].append((fetch_runs[run], run, row["phase"] == "done"))
    return scans, errors, max(seen_fetch, default=anchor), globally_failed


def source_catalog(db):
    result = {}
    processed = dict(db.execute("""
        SELECT r.channel_id,max(a.created_at) FROM revisions r JOIN analyses a ON a.key=r.latest_key
        GROUP BY r.channel_id
    """))
    for row in db.execute("""
        SELECT c.*,m.username,m.channel_id AS metadata_id,coalesce(m.source_type,'unknown') AS source_type,
            (SELECT json_extract(r.payload,'$.source_url') FROM posts p JOIN revisions r ON r.id=p.current_revision
             WHERE p.channel_id=c.id ORDER BY p.message_id DESC LIMIT 1) AS latest_url
        FROM channels c LEFT JOIN source_metadata m ON m.channel_id=c.id ORDER BY c.id
    """):
        username = row["username"]
        kind = row["source_type"]
        link = source_link(row["latest_url"])
        if not row["metadata_id"] and link:
            match = re.fullmatch(r"https://t\.me/([A-Za-z0-9_]+)/\d+", link)
            username = match[1] if match else None
        if not username or not re.fullmatch(r"[A-Za-z0-9_]+", username):
            username = None
        if kind in PERSONAL:
            link = post_url(row["id"], None)
        elif username:
            link = f"https://t.me/{username}"
        result[row["id"]] = {
            "source_type": kind, "source_type_label": LABELS[kind], "actions": source_actions(kind),
            "last_processed_at": processed.get(row["id"]), "last_scanned_at": row["completed_at"],
            "source_name": row["title"], "source_id": row["id"], "source_username": username,
            "source_url": link,
            "first_cutoff": instant(row["first_cutoff"]),
        }
    return result


def coverage(source, scan_data, start, end, anchor, run_id):
    scans, errors, latest_fetch, global_failures = scan_data
    source_id = source["source_id"]
    attempts = [x for x in scans[source_id] if x[0] <= anchor]
    successes = sorted(x for x in attempts if x[2])
    latest_success = successes[-1][0] if successes else None
    current = [x for x in attempts if x[1] == run_id] if run_id else []
    cutoff = source["first_cutoff"]
    lower = start if start is not None else cutoff
    if run_id:
        previous = [stamp for stamp, run, _ in successes if run != run_id]
        lower = max(previous, default=cutoff)
    duration = max(0.0, ((min(latest_success, end) if latest_success else lower) - max(cutoff, lower))
                   .total_seconds() / 86400)
    source_attempt = max(attempts, default=None)
    relevant_failures = [(stamp, run, kind) for stamp, run, kind, name in global_failures
                         if stamp >= end or (run_id and run == run_id)
                         if kind == "connection" or (kind == "channel_resolution" and name
                             and source["source_username"]
                             and name.rstrip("/").rsplit("/", 1)[-1].lstrip("@").casefold()
                             == source["source_username"].casefold())]
    if run_id:
        unavailable = bool(not any(x[2] for x in current)
                           and (run_id in errors[source_id] or any(x[1] == run_id for x in relevant_failures)))
        full = bool(current and current[0][2])
    else:
        unavailable = bool(
            (source_attempt and not source_attempt[2] and source_attempt[1] in errors[source_id]
             and source_attempt[0] >= end)
            or any(latest_success is None or failure[0] > latest_success for failure in relevant_failures)
        )
        full = bool(latest_success and latest_success >= end and cutoff <= lower and not unavailable)
    return {
        "coverage_complete": full, "unavailable": unavailable, "observation_days": round(duration, 4),
        "coverage_from": cutoff.isoformat(), "coverage_to": latest_success.isoformat() if latest_success else None,
        "scan_completed": bool(current and current[0][2]) if run_id else bool(latest_success and latest_success >= end),
        "last_fetch_at": latest_fetch.isoformat(),
    }


def post_index(rows, by_analysis):
    posts = defaultdict(list)
    for row in rows:
        id_pairs = by_analysis.get(row["analysis_key"], [])
        posts[row["channel_id"]].append((instant(row["posted_at"]), row["kind"], id_pairs, row["url"]))
    return posts


def quality(items, settings):
    matches = [item["match_percent"] for item in items if item["match_percent"] is not None]
    starts = settings.match_bucket_starts
    distribution = {
        f"{lo}–{hi-1}%": sum(lo <= score < hi for score in matches)
        for lo, hi in zip(starts, [*starts[1:], 101])
    }
    distribution["Нет оценки"] = len(items) - len(matches)
    return {
        "average_match_score": mean(matches) if matches else None,
        "median_match_score": median(matches) if matches else None,
        "high_match_vacancies": sum(score >= settings.high_match_threshold for score in matches),
        "match_distribution": distribution,
    }


def breakdown(items):
    return {
        "roles": dict(Counter(item["role"] for item in items)),
        "levels": dict(Counter(item["level"] for item in items)),
        "geography": dict(Counter(geo for item in items for geo in item["geographies"])),
        "work_format": dict(Counter(item["work_format"] for item in items)),
        "conditions": {name: {key: sum(item["flags"][name] == key for item in items)
                              for key in ("yes", "no", "unknown")} for name in FLAGS},
        "salary": salary_summary(items),
    }


def overlap_matrix(source_ids, membership, relevant):
    pairs = []
    for a, b in combinations(source_ids, 2):
        left, right = membership[a], membership[b]
        common = left.keys() & right.keys()
        pairs.append(dict(source_a=a, source_b=b, common_vacancies=len(common),
                          common_relevant_vacancies=len(common & relevant),
                          coverage_a=ratio(len(common), len(left)), coverage_b=ratio(len(common), len(right)),
                          jaccard=ratio(len(common), len(left) + len(right) - len(common)),
                          average_difference_hours=mean(abs((left[key]-right[key]).total_seconds()) / 3600
                                                        for key in common) if common else None))
    return pairs


def is_mobile(item):
    return any(item["flags"][flag] == "yes" for flag in ("relocation", "visa_sponsorship"))


def source_metrics(source, posts, local, memberships, items, relevant, cover, resources, settings, period_days):
    ids = local.keys()
    found = sum(len(pairs) for _, _, pairs, _ in posts)
    decisions = Counter(items[vacancy]["decision"] for vacancy in ids)
    suitable = ids & relevant
    exclusive = {key for key in ids if len(memberships[key]) == 1}
    first, delays, shared_relevant_delays = set(), [], []
    for key, timestamp in local.items():
        delay = (timestamp - min(memberships[key].values())).total_seconds() / 3600
        if delay == 0:
            first.add(key)
        delays.append(delay)
        if len(memberships[key]) > 1 and key in suitable:
            shared_relevant_delays.append(delay)
    relevant_items = [items[key] for key in sorted(suitable)]
    source_items = [items[key] for key in sorted(ids)]
    counts = Counter(kind for _, kind, _, _ in posts)
    count = len(posts)
    published = sorted(stamp for stamp, _, _, _ in posts)
    known_tokens = resources["requests_with_tokens"]
    complete_tokens = known_tokens > 0 and math.isclose(known_tokens, resources["ai_requests"])
    complete_duration = resources["requests_with_duration"] > 0 and math.isclose(
        resources["requests_with_duration"], resources["ai_requests"]
    )
    return {key: value for key, value in source.items() if key != "first_cutoff"} | cover | {
        "processed_posts": counts["vacancies"] + counts["non_vacancy"],
        "total_posts": count, "vacancy_posts": counts["vacancies"], "non_vacancy_posts": counts["non_vacancy"],
        "unresolved_posts": count - counts["vacancies"] - counts["non_vacancy"],
        "preliminary_posts": counts["preliminary"] + counts["partial"],
        "unprocessed_posts": counts["unprocessed"] + counts["pending"] + counts["skipped"],
        "failed_posts": counts["failed"], "unavailable_posts": counts["unavailable"],
        "vacancy_rate": ratio(counts["vacancies"], count), "vacancies_found": found, "unique_vacancies": len(ids),
        "posts_per_day": ratio(count, period_days), "vacancies_per_day": ratio(len(ids), period_days),
        "first_post_at": published[0].isoformat() if published else None,
        "last_post_at": published[-1].isoformat() if published else None,
        "relevant_vacancies": len(suitable), "rejected_vacancies": decisions["rejected"],
        "manual_review_vacancies": decisions["needs_review"],
        "unresolved_vacancies": len(ids) - len(suitable) - decisions["rejected"] - decisions["needs_review"],
        "relevance_rate": ratio(len(suitable), len(suitable) + decisions["rejected"]),
        "relevant_vacancies_per_day": ratio(len(suitable), period_days),
        "relevant_per_100_posts": ratio(len(suitable), count, 100),
        "relevant_per_100_vacancies": ratio(len(suitable), len(ids), 100),
        "internal_duplicates": sum(len({key for key, _ in pairs}) for _, _, pairs, _ in posts) - len(ids),
        "external_duplicate_vacancies": len(ids) - len(exclusive),
        "external_duplicate_rate": ratio(len(ids) - len(exclusive), len(ids)),
        "exclusive_vacancies": len(exclusive), "exclusive_relevant_vacancies": len(exclusive & suitable),
        "exclusive_relevant_rate": ratio(len(exclusive & suitable), len(suitable)),
        "exclusive_relevant_per_day": ratio(len(exclusive & suitable), period_days),
        "exclusive_relevant_per_100_posts": ratio(len(exclusive & suitable), count, 100),
        "first_seen_vacancies": len(first), "first_seen_relevant_vacancies": len(first & suitable),
        "average_publication_delay": mean(delays) if delays else None,
        "median_publication_delay": median(delays) if delays else None,
        "publication_speed": 1 / (1 + median(shared_relevant_delays) / 24) if shared_relevant_delays else None,
        "international_relevant": sum(item["international"] is True for item in relevant_items),
        "relocation_relevant": sum(is_mobile(item) for item in relevant_items),
        "relocation_vacancies": sum(item["flags"]["relocation"] == "yes" for item in source_items),
        "visa_sponsorship_vacancies": sum(item["flags"]["visa_sponsorship"] == "yes" for item in source_items),
        "all": breakdown(source_items), "relevant": breakdown(relevant_items),
        "resources": {field: round(resources[field], 6) for field in RESOURCE_FIELDS} | {
            "tokens": round(resources["measured_tokens"], 3) if complete_tokens else None,
            "known_tokens": round(resources["measured_tokens"], 3) if known_tokens else None,
            "processing_seconds": round(resources["request_seconds"], 3) if complete_duration else None,
        },
        "relevant_per_100_ai_posts": ratio(len(suitable), resources["stage1_posts"], 100),
        "relevant_per_1000_tokens": ratio(len(suitable), resources["measured_tokens"], 1000) if complete_tokens else None,
        "exclusive_relevant_per_1000_tokens": ratio(len(exclusive & suitable), resources["measured_tokens"], 1000)
        if complete_tokens else None,
        "_rating_international": any(item["international"] is not None for item in relevant_items),
        "_rating_mobility": any(any(item["flags"][key] != "unknown"
                                   for key in ("relocation", "visa_sponsorship")) for item in relevant_items),
    } | quality(source_items, settings)


RESOURCE_FIELDS = (
    "ai_requests", "retry_requests", "retry_items", "stage1_posts", "stage2_vacancies",
    "cache_hits", "cache_misses", "analysis_errors", "external_loads", "external_cache_hits",
    "external_errors", "requests_with_tokens", "requests_with_duration",
)


def rank_sources(sources, settings, incomplete):
    weights = settings.rating_weights.model_dump()
    metrics = {"relevant_per_day": "relevant_vacancies_per_day"}
    baselines = {}
    for key in weights:
        field = metrics.get(key, key)
        positive = [row[field] for row in sources if row[field] is not None and row[field] > 0]
        baselines[key] = median(positive) if positive else 1
    for row in sources:
        components = {}
        known_geo, known_mobility = row.pop("_rating_international"), row.pop("_rating_mobility")
        missing = {name for name, known in (("international_relevant", known_geo),
                                           ("relocation_relevant", known_mobility)) if not known}
        sample = min(1, row["total_posts"] / settings.min_posts_for_recommendation)
        for key in weights:
            value = row[metrics.get(key, key)]
            if value is None or key in missing:
                continue
            score = value if key == "publication_speed" else value / (value + baselines[key])
            components[key] = score * (math.sqrt(sample) if key.endswith("per_100_posts") else 1)
        row["rating"] = round(ratio(sum(weights[key] * val for key, val in components.items()),
                                    sum(weights[key] for key in components), 100) or 0, 2)
        row["preliminary"] = not row["coverage_complete"] or sample < 1 or (
            row["observation_days"] + 0.0001 < settings.min_observation_days or row["unresolved_posts"] > 0
        )
        row["rating_components"] = components
        status, explanation = recommend(row, settings, incomplete) if settings.recommendations_enabled else (None, None)
        row.update(recommended_status=status, recommendation=explanation)
    return baselines


def recommend(row, settings, incomplete):
    relevant, exclusive = row["relevant_vacancies"], row["exclusive_relevant_vacancies"]
    sample_info = f"Публикаций: {row['total_posts']}. Подходящих вакансий: {relevant}, из них эксклюзивных: {exclusive}."
    if row["unavailable"]:
        return "unavailable", "Чтение Telegram завершилось ошибкой. " + sample_info
    if row["coverage_complete"] and not row["total_posts"]:
        return "inactive", "Чтение завершено, публикаций за период нет."
    if row["preliminary"]:
        return "insufficient_data", "Покрытие, объём или полнота классификации пока недостаточны. " + sample_info
    duplicate = row["external_duplicate_rate"]
    if (not exclusive and not incomplete and duplicate is not None and duplicate >= settings.high_overlap_threshold
            and row["rating"] < 55):
        return "consider_disabling", f"{duplicate:.0%} вакансий есть в других каналах. " + sample_info
    if exclusive and row["rating"] >= 65:
        return "high_priority", "Один из наиболее результативных источников. " + sample_info
    if exclusive or (relevant and row["rating"] >= 45):
        return "keep", "Источник приносит подходящие вакансии. " + sample_info
    if relevant or row["manual_review_vacancies"]:
        return "monitor", "Есть подходящие вакансии или позиции на ручной проверке. " + sample_info
    if incomplete:
        return "insufficient_data", "Классификация публикаций за период не завершена. " + sample_info
    return "low_priority", "Подходящих вакансий за период пока нет. " + sample_info


def simulate(sources, listings, excluded, dependencies):
    removed = set(excluded)
    lost = [key for key, item in listings.items() if removed.issuperset(item["sources"])]
    relevant_lost = [key for key in lost if listings[key]["decision"] == "suitable"]
    relevant_total = sum(item["decision"] == "suitable" for item in listings.values())
    selected = [row for row in sources if row["source_id"] in removed]
    posts = sum(row["total_posts"] for row in selected)
    avoided = Counter()
    for entry in dependencies:
        if removed.issuperset(entry["sources"]):
            avoided.update(entry["metrics"])
    return {
        "excluded": sorted(removed), "posts_saved": posts,
        "posts_saved_rate": ratio(posts, sum(row["total_posts"] for row in sources)),
        "unique_lost": len(lost), "exclusive_lost": sum(len(listings[key]["sources"]) == 1 for key in lost),
        "relevant_lost": len(relevant_lost),
        "international_relevant_lost": sum(listings[key]["international"] is True for key in relevant_lost),
        "relocation_or_visa_lost": sum(listings[key]["relocation_or_visa"] for key in lost),
        "unique_remaining": len(listings) - len(lost), "relevant_coverage": ratio(relevant_total - len(relevant_lost), relevant_total),
        "ai_request_equivalents_saved": round(avoided["ai_request_equivalents_saved"], 6),
        "ai_posts_saved_estimate": avoided["ai_posts_saved_estimate"],
        "fully_removable_requests": avoided["fully_removable_requests"],
        "lost_vacancy_ids": lost,
    }


def suggested_sets(sources, listings, targets, dependencies):
    # Greedy weighted set coverage with the observed post count as cost.
    remaining = {key for key, item in listings.items() if item["decision"] == "suitable"}
    total = len(remaining)
    if not total:
        return []
    choices = defaultdict(set)
    for key in remaining:
        for source in listings[key]["sources"]:
            choices[source].add(key)
    posts = {row["source_id"]: row["total_posts"] for row in sources}
    keep, result = set(), []
    for target in sorted(set(targets)):
        while total - len(remaining) < math.ceil(total * target - 1e-9):
            best = max(choices, key=lambda key: (len(remaining & choices[key]) / max(1, posts[key]),
                                                 len(remaining & choices[key]), key))
            remaining.difference_update(choices.pop(best))
            keep.add(best)
        outcome = simulate(sources, listings, posts.keys() - keep, dependencies)
        outcome.pop("lost_vacancy_ids")
        result.append(outcome | {"target": target, "keep": sorted(keep)})
    return result


def period_statistics(catalog, indexed_posts, definitions, active, scan_data, costs, totals, dependencies, tracked,
                      settings, anchor, start, end, *, run_id=None, zone=timezone.utc):
    local_posts = {key: [post for post in posts if run_id or start <= post[0] <= end]
                   for key, posts in indexed_posts.items()}
    scans, _, _, failures = scan_data
    source_ids = sorted(key for key in catalog if local_posts.get(key) or key in costs or (
        not run_id and catalog[key].get("monitoring_suspended") and catalog[key]["first_cutoff"] <= end
    ) or any(
        run == run_id if run_id else (start <= stamp <= end or (complete and stamp >= end
             and catalog[key]["first_cutoff"] <= end)) for stamp, run, complete in scans[key]
    ) or any(
        (run == run_id if run_id else stamp == end) and (
            kind == "connection" or (kind == "channel_resolution" and name and catalog[key]["source_username"]
                and name.rstrip("/").rsplit("/", 1)[-1].lstrip("@").casefold() == catalog[key]["source_username"].casefold())
        ) for stamp, run, kind, name in failures
    ))
    local_membership = defaultdict(dict)
    memberships = defaultdict(dict)
    chosen, first_links = {}, {}
    weekly = defaultdict(lambda: {"posts": 0, "ids": set()})
    for key in source_ids:
        for stamp, _, matches, url in sorted(local_posts.get(key, []), key=lambda post: post[0]):
            day = stamp.astimezone(zone).date()
            week = (day - timedelta(days=day.weekday())).isoformat()
            point = weekly[week, key]
            point["posts"] += 1
            for vacancy_id, assessment in matches:
                local_membership[key].setdefault(vacancy_id, stamp)
                memberships[vacancy_id].setdefault(key, stamp)
                point["ids"].add(vacancy_id)
                chosen[vacancy_id] = max(assessment, chosen.get(vacancy_id, assessment))
                if url and (vacancy_id not in first_links or stamp < first_links[vacancy_id][0]) and source_link(url):
                    first_links[vacancy_id] = (stamp, url)
    items = {key: definitions[(active.get(key, assessment) if not run_id else assessment)]
             for key, assessment in chosen.items()}
    relevant = {key for key, item in items.items() if item["decision"] == "suitable"}
    days = max(1 / 86400, (end - start).total_seconds() / 86400)
    sources = []
    for key in source_ids:
        cover = coverage(catalog[key], scan_data, start, end, anchor, run_id)
        if run_id and not tracked:
            cover["coverage_complete"] = False
        observed_days = cover["observation_days"]
        denominator = (observed_days or None) if run_id else days
        sources.append(source_metrics(catalog[key], local_posts.get(key, []), local_membership[key], memberships,
                                      items, relevant, cover, costs.get(key, Counter()), settings, denominator))
    fetch_issues = Counter(kind for stamp, run, kind, _ in failures
                           if (run == run_id if run_id else stamp == end))
    fetch_issues["channel_scan"] = sum(row["unavailable"] for row in sources if any(
        failed_run in scan_data[1][row["source_id"]] for stamp, failed_run, _ in scans[row["source_id"]]
        if (failed_run == run_id if run_id else stamp >= end)
    ))
    if not fetch_issues["channel_scan"]:
        del fetch_issues["channel_scan"]
    incomplete = bool(fetch_issues or (run_id and not tracked) or any(
        not row["coverage_complete"] or row["unresolved_posts"] or row["unresolved_vacancies"] for row in sources
    ))
    baselines = rank_sources(sources, settings, incomplete)
    sources.sort(key=lambda row: (-row["rating"], row["source_name"].casefold(), row["source_id"]))
    listings = {}
    for key, item in items.items():
        listings[key] = {field: item[field] for field in ("title", "company", "decision", "international",
                                                         "role", "geographies", "match_percent")} | {
            "url": item["url"] or first_links.get(key, (None, None))[1], "sources": sorted(memberships[key]),
            "relocation_or_visa": is_mobile(item),
        }
    overlaps = overlap_matrix(source_ids, local_membership, relevant) if settings.overlap_enabled else []
    weekly_rows = [
        dict(week_start=week, source_id=key, posts=point["posts"], vacancies=len(point["ids"]),
             relevant_vacancies=len(point["ids"] & relevant),
             relevant_per_100_posts=ratio(len(point["ids"] & relevant), point["posts"], 100))
        for (week, key), point in sorted(weekly.items())
    ]
    totals["unattributed_requests"] = max(0, round(totals["ai_requests"] - totals["allocated_ai_requests"], 6))
    totals["unattributed_external_resources"] = totals["external_resources"] - totals["allocated_external_resources"]
    resource_complete = bool(tracked and not totals["unattributed_requests"]
                             and not totals["unattributed_external_resources"] and not totals["unknown_invocation_requests"])
    counts = {
        "sources": len(sources), "successful_sources": sum(row["scan_completed"] for row in sources),
        "total_posts": sum(row["total_posts"] for row in sources), "unique_vacancies": len(items),
        "relevant_vacancies": len(relevant),
        "manual_review_vacancies": sum(item["decision"] == "needs_review" for item in items.values()),
        "exclusive_relevant_vacancies": sum(len(memberships[key]) == 1 for key in relevant),
        "duplicates": sum(row["vacancies_found"] for row in sources) - len(items),
        "international_vacancies": sum(item["international"] is True for item in items.values()),
        "relocation_vacancies": sum(item["flags"]["relocation"] == "yes" for item in items.values()),
        "consider_disabling": sum(row["recommended_status"] == "consider_disabling" for row in sources),
    }
    scenarios, individual = [], {}
    dependencies = [{"sources": channels, "metrics": dict(counters)} for channels, counters in sorted(dependencies.items())]
    if settings.exclusion_simulation_enabled:
        scenarios = suggested_sets(sources, listings, settings.coverage_targets, dependencies)
        for key in source_ids:
            summary = simulate(sources, listings, [key], dependencies)
            summary.pop("lost_vacancy_ids")
            individual[key] = summary
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "run_id": run_id,
                   "assessment_scope": "run_snapshot" if run_id and tracked else "run_reconstructed" if run_id
                   else "current"},
        "completeness": {"partial": incomplete, "fetch_issues": dict(fetch_issues),
                         "resource_attribution_complete": resource_complete, "run_tracking_available": tracked,
                         "unresolved_posts": sum(row["unresolved_posts"] for row in sources),
                         "token_usage_partial": totals["ai_requests"] > totals["requests_with_tokens"]},
        "summary": counts, "sources": sources, "overlap": overlaps, "vacancies": listings,
        "rating_baselines": baselines, "weekly": weekly_rows, "exclusion_scenarios": scenarios,
        "single_source_exclusions": individual, "actual_resources": dict(totals) | {
            "measured_tokens": totals["measured_tokens"] if totals["requests_with_tokens"] else None,
        },
        "resource_dependencies": dependencies if settings.exclusion_simulation_enabled else [],
    }


def historical_rows(db):
    for row in db.execute("SELECT * FROM source_snapshots ORDER BY generated_at,run_id"):
        snapshot = read_json(row["payload"])
        for source in snapshot["period"]["sources"]:
            yield {
                "source_type": source.get("source_type", "unknown"),
                "kind": "run_snapshot", "run_id": row["run_id"], "generated_at": row["generated_at"],
                "rating_version": snapshot["rating_version"], "rating_signature": snapshot["rating_signature"],
                "period_start": snapshot["period"]["period"]["start"], "period_end": snapshot["period"]["period"]["end"],
                **{key: source[key] for key in ("source_id", "source_name", "total_posts", "unique_vacancies",
                                               "relevant_vacancies", "exclusive_relevant_vacancies", "rating",
                                               "recommended_status", "coverage_complete", "preliminary",
                                               "relevant_per_100_posts")},
            }


def build_source_statistics(store, run_id, config, *, errors=(), save_snapshot=False, custom=None, account=None):
    db, settings = store.db, config.source_statistics
    generated = utcnow()
    rating_signature = digest([RATING_VERSION, settings.rating_weights.model_dump(),
                               settings.min_posts_for_recommendation, settings.min_observation_days])
    run_records = {row["id"]: instant(row["started_at"]) for row in db.execute(
        "SELECT id,started_at FROM runs WHERE mode NOT IN ('web','external')"
    )}
    selected_run = db.execute("SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()
    if not selected_run:
        raise ValueError("Запуск статистики не найден")
    anchor = instant(selected_run[0])
    calendar_anchor = max(run_records.values(), default=anchor)
    tracked_runs = {row[0] for row in db.execute("SELECT run_id FROM source_tracking")}
    catalog = source_catalog(db)
    if not account:
        account = db.execute("SELECT json_extract(details,'$.telegram_account') FROM runs WHERE id=?",
                             (run_id,)).fetchone()[0]
    subscriptions = source_summaries(db, account)
    for key, item in subscriptions.items():
        if key in catalog and (item.get("manual") or item.get("blocked") or item.get("excluded")
                               or item.get("availability") in {"deleted", "unavailable"}):
            catalog[key]["monitoring_suspended"] = True
    current_rows, run_rows = list(current_posts(db)), list(run_posts(db, run_id))
    definitions, by_analysis, active = load_vacancies(
        db, {row["analysis_key"] for rows in (current_rows, run_rows) for row in rows if row["analysis_key"]}
    )
    current, now_posts = post_index(current_rows, by_analysis), post_index(run_rows, by_analysis)
    scans = scan_history(db, run_records, calendar_anchor, run_id, errors)
    resource_runs, resource_totals, resource_dependencies = resource_data(db)
    zone = ZoneInfo(config.timezone)
    observed_start = min([calendar_anchor, *(row["first_cutoff"] for row in catalog.values()),
                          *(stamp for posts in current.values() for stamp, _, _, _ in posts)])
    periods = {}
    selected = sorted(set(settings.available_periods_days))
    ranges = [(f"{days}d", calendar_anchor - timedelta(days=days), calendar_anchor) for days in selected]
    ranges.append(("all", observed_start, calendar_anchor))
    if custom:
        start, end = custom
        lower = datetime.combine(date.fromisoformat(start), time.min, zone)
        upper = datetime.combine(date.fromisoformat(end) + timedelta(days=1), time.min, zone)
        ranges.append(("custom", lower, upper - timedelta(microseconds=1)))
    for key, start, end in ranges:
        run_ids = [run for run, stamp in run_records.items() if start <= stamp <= min(calendar_anchor, end)]
        costs, totals, dependencies = defaultdict(Counter), Counter(), defaultdict(Counter)
        for run in run_ids:
            for source, values in resource_runs[run].items():
                costs[source].update(values)
            totals.update(resource_totals[run])
            for channels, counters in resource_dependencies[run].items():
                dependencies[channels].update(counters)
        periods[key] = period_statistics(catalog, current, definitions, active, scans, costs, totals, dependencies,
                                         all(run in tracked_runs for run in run_ids),
                                         settings, calendar_anchor, start, end, zone=zone)
    saved = db.execute("SELECT * FROM source_snapshots WHERE run_id=?", (run_id,)).fetchone()
    if saved and not save_snapshot:
        snapshot = read_json(saved["payload"])
        periods["run"] = snapshot["period"]
        periods["run"]["period"].update(rating_version=snapshot["rating_version"],
                                        rating_signature=snapshot["rating_signature"],
                                        snapshot_at=saved["generated_at"])
    else:
        if anchor != calendar_anchor:
            scans = scan_history(db, run_records, anchor, run_id, errors)
        run_dates = [stamp for posts in now_posts.values() for stamp, _, _, _ in posts]
        now_start = min([anchor, *run_dates])
        now_end = max([anchor, *run_dates])
        periods["run"] = period_statistics(catalog, now_posts, definitions, active, scans, resource_runs[run_id],
                                           resource_totals[run_id].copy(), resource_dependencies[run_id], run_id in tracked_runs,
                                           settings, anchor, now_start, now_end, run_id=run_id, zone=zone)
        if save_snapshot:
            with db:
                db.execute("""
                    INSERT INTO source_snapshots VALUES(?,?,?) ON CONFLICT(run_id)
                    DO UPDATE SET generated_at=excluded.generated_at,payload=excluded.payload
                """, (run_id, generated, canonical({"period": periods["run"], "rating_version": RATING_VERSION,
                                                    "rating_signature": rating_signature})))
    for period in periods.values():
        for row in period["sources"]:
            state = subscriptions.get(row["source_id"], {})
            current_source = catalog.get(row["source_id"], {})
            row.setdefault("source_type", current_source.get("source_type", "unknown"))
            row.setdefault("source_type_label", LABELS[row["source_type"]])
            row.setdefault("processed_posts", row["total_posts"] - row["unresolved_posts"])
            row["actions"] = source_actions(row["source_type"], state.get("status"))
        if period["completeness"]["partial"]:
            for row in period["sources"]:
                if row["recommended_status"] in {"low_priority", "consider_disabling"}:
                    row.update(preliminary=True, recommended_status="insufficient_data",
                               recommendation="Классификация публикаций за период не завершена.")
            period["summary"]["consider_disabling"] = 0
    return {
        "schema_version": SCHEMA_VERSION, "rating_version": RATING_VERSION, "rating_signature": rating_signature,
        "generated_at": generated, "run_id": run_id, "timezone": config.timezone,
        "calendar_anchor": calendar_anchor.isoformat(),
        "default_period": "custom" if custom else f"{settings.default_period_days}d",
        "methodology": METHODOLOGY, "settings": settings.model_dump(),
        "subscriptions": subscriptions, "source_types": LABELS,
        "periods": periods, "history": list(historical_rows(db)),
    }

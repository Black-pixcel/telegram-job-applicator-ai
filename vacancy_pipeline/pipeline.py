"""Stage 1 orchestration over local history with synthetic responses."""

import logging
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from .ai.fake import FakeBackend

from .assessment_policy import apply_assessment, apply_source_evidence
from .batching import Batches, Job, ProviderWindow
from .dedup import post_identity
from .source_evidence import role_text, check_location
from .external_cache import ExternalCache, TEMPORARY, listing_url, model_sources
from .external_content import scrub
from .external_links import hh_id, normalize_url, post_links
from .models import SCHEMAS
from .profile import load_profile
from .storage import MANUAL_STATUSES
from .util import canonical, digest, read_json, utcnow

LOG = logging.getLogger(__name__)
INPUT_VERSION = {1: "telegram-profile-v3", 2: "application-documents-v2"}


def obvious_non_vacancy(content):
    if any(content.get(k) for k in ("attachment", "buttons", "entities", "forwarded_from", "album_id")):
        return False
    text = content.get("text")
    return ((isinstance(text, str) and text.strip() in {"", "👍", "👍🏻", "❤️", "👏", "😂", "🔥"})
            or text is None and bool(content.get("service_action")))


class Pipeline:
    def __init__(self, config, store, run_id, resumes, prompts, backend, diagnostics, *, delay=None, external_transport=None, profile=None, stop=None):
        if type(backend) is not FakeBackend or config.ai_backend != "fake":
            raise ValueError("This edition only accepts the local fixture backend")
        self.config, self.store, self.run_id, self.resumes = config, store, run_id, resumes
        self.prompts, self.backend, self.diagnostics, self.delay = prompts, backend, diagnostics, delay
        self.profile = profile or load_profile(config)
        self.stop = stop
        self.window = ProviderWindow(config.codex.parallel_requests)
        self.recover_documents = False
        self.period = None
        options = config.application_documents
        self.policy = {
            1: {"job_preferences": config.job_preferences, "min_fit_score": config.min_fit_score,
                "manual_review_min_score": config.manual_review_min_score},
            2: {"language": options.language.model_dump(), "cover_letter": options.cover_letter.model_dump(),
                # Keep the old default in the signature so changing pagination can reuse saved AI work.
                "resume": options.resume.model_dump(include={
                    "summary_max_words", "max_skills", "max_projects",
                    "max_responsibilities_per_employer", "max_achievements_per_employer",
                    "min_recent_experience_bullets", "min_earlier_experience_bullets",
                }) | {"target_pages": 2}},
        }
        self.signatures = {
            stage: digest([INPUT_VERSION[stage], config.ai_backend, backend.version, config.codex.model,
                           getattr(config.codex, f"stage{stage}_reasoning_effort"), prompts[stage],
                           SCHEMAS[stage], self.policy[stage], self.model_policy(stage)])
            for stage in (1, 2)
        }
        if hasattr(backend, "routes"):
            from .models import DOCUMENT_SCHEMAS, CLAIM_SCHEMA
            self.signatures = {
                stage: digest([INPUT_VERSION[stage], backend.policy(stage), prompts[stage],
                               SCHEMAS[stage], self.policy[stage],
                               [DOCUMENT_SCHEMAS, CLAIM_SCHEMA] if stage == 2 else None])
                for stage in (1, 2)
            }
        settings = config.external_fetch
        self.external = ExternalCache(store, run_id, settings, transport=external_transport)
        self.stage1_version = digest([
            self.signatures[1], self.profile.metadata, config.source_sensitive_channels, settings.enabled,
            settings.max_links_per_post, settings.max_digest_links_per_post,
            settings.max_enrichment_rounds, self.external.extraction,
        ])
        self.stats = {"stage1_cache_hits": 0, "stage2_cache_hits": 0, "stage1_shared_tasks": 0,
                      "stage2_shared_tasks": 0}
        self.limited = False
        with self.store.db:
            self.store.db.execute("INSERT OR IGNORE INTO profile_versions VALUES(?,?,?)",
                                  (self.profile.sha256, canonical(self.profile.metadata), utcnow()))

    def model_policy(self, stage):
        return [self.config.codex.operation(stage, retry=retry, complex_analysis=complexity)
                for retry in (False, True) for complexity in ((False, True) if stage == 1 else (False,))]

    def run_stage1(self, *, limit=None, retry=False, reprocess=None, source_run=None, refresh_external=False, only_revision=None):
        if limit is not None:
            completed = self.store.db.execute(
                "SELECT COUNT(*) FROM run_posts WHERE run_id=? AND state='done'", (self.run_id,),
            ).fetchone()[0]
            limit -= completed
            if limit <= 0:
                return True
        settings = self.config.external_fetch
        refresh = self.external.refresh_posts(force=refresh_external) if settings.enabled and not self.period and not (
            retry or reprocess or source_run
        ) else ()
        history = self.config.application_documents.reprocessing
        if history.historical_policy == "recent" and not self.period and not (retry or reprocess or source_run):
            cutoff = (datetime.now(timezone.utc) - timedelta(days=history.max_vacancy_age_days)).isoformat()
            historical = self.store.db.execute("""
                SELECT r.id,'refresh' AS origin FROM revisions r JOIN posts p ON p.current_revision=r.id
                JOIN analyses a ON a.key=r.latest_key
                WHERE a.version!=? AND julianday(json_extract(r.payload,'$.posted_at'))>=julianday(?)
                ORDER BY r.seen_at DESC LIMIT ?
            """, (self.stage1_version, cutoff, history.max_historical_items_per_run)).fetchall()
            refresh = list({row["id"]: row for row in [*historical, *refresh]}.values())
        if self.period:
            self.external.access = self.period["external"]
            rows = self.store.db.execute("""
                SELECT rp.*,r.payload,r.latest_key FROM run_posts rp JOIN revisions r ON r.id=rp.revision
                JOIN posts p ON p.current_revision=r.id
                WHERE rp.run_id=? AND rp.state NOT IN ('done','skipped','manual_review')
                AND rp.origin IN ('period','reevaluate') AND r.id IN (SELECT value FROM json_each(?))
                ORDER BY r.id
            """, (self.run_id, canonical(self.period_batch)))
        else:
            rows = self.store.plan_posts(self.run_id, limit=limit, retry=retry,
                                     reprocess=reprocess, source_run=source_run, refresh=refresh, only_revision=only_revision,
                                     disabled_types=[k for k,v in self.config.telegram_sources.model_dump().items() if not v],
                                     backlog_cutoff=(datetime.now(timezone.utc)
                                                     - timedelta(days=history.max_backlog_age_days)).isoformat(),
                                     backlog_limit=history.max_backlog_items_per_run)
        groups = defaultdict(list)
        for row in rows:
            force_item = reprocess or self.period and row["origin"] == "reevaluate"
            if not force_item and row["latest_key"] and self.terminal_revision(row["revision"], row["latest_key"]):
                with self.store.db:
                    self.store.db.execute("UPDATE run_posts SET state='skipped',error='manual_status' "
                                          "WHERE run_id=? AND revision=?", (self.run_id, row["revision"]))
                self.count("stage1_status_skips")
                continue
            raw = read_json(row["payload"])
            payload = self.initial_payload(row["revision"], raw)
            if not force_item and obvious_non_vacancy(raw["content"]):
                payload["_obvious_non_vacancy"] = True
            identity = post_identity(raw, self.config.source_sensitive_channels)
            key = digest([self.stage1_version, identity, self.link_ids(payload)])
            if force_item or (only_revision and row["origin"] == "refresh"):
                key = digest([key, "explicit", self.run_id])
            groups[key].append((row["revision"], payload, row["origin"]))
        jobs, needs_sources = [], {}
        stamp = time.monotonic()
        with self.store.db:
            for key, group in groups.items():
                if self.store.analysis_exists(key):
                    self.bind_group(group, key)
                    self.store.source_cache_hit(self.run_id, "1A", key, revisions=[row[0] for row in group])
                    self.store.attach_analysis(self.run_id, key)
                    self.count("stage1_cache_hits", len(group))
                    continue
                initial = self.store.db.execute("SELECT result FROM stage1_initial WHERE key=?", (key,)).fetchone()
                if not initial and source_run:
                    # An explicit recovery can reuse the archived extraction as evidence,
                    # never as a new final score. Keep the original input identity.
                    initial = self.store.db.execute("""
                        SELECT i.result FROM stage1_initial i JOIN enrichment_queue q ON i.key=q.initial_key
                        JOIN run_posts rp ON rp.revision=q.revision JOIN revisions r ON r.id=rp.revision
                        JOIN profile_analyses pa ON pa.analysis_key=r.latest_key
                        WHERE rp.run_id=? AND rp.revision=? AND pa.profile_hash=?
                        AND q.state IN ('partial','pending')
                    """, (source_run, group[0][0], self.profile.sha256)).fetchone()
                    if initial and {x["link_id"] for x in read_json(initial[0])["external_requests"]} <= set(self.link_ids(group[0][1])):
                        self.store.db.execute("INSERT OR IGNORE INTO stage1_initial VALUES(?,?,?,?)",
                                              (key, group[0][0], initial[0], utcnow()))
                    else:
                        initial = None
                if initial:
                    self.store.source_cache_hit(self.run_id, "1A", key, revisions=[row[0] for row in group])
                    self.count("stage1a_cache_hits", len(group))
                    needs_sources[key] = read_json(initial["result"])
                    continue
                if self.period and self.period.get("phase") == "1B":
                    self.store.db.executemany("UPDATE run_posts SET state='skipped',error='requires_1A' "
                                              "WHERE run_id=? AND revision=?",
                                              ((self.run_id, row[0]) for row in group))
                    continue
                self.bind_pending(group, key)
                if group[0][1].pop("_obvious_non_vacancy", False):
                    local = Job(key, group[0][0], group[0][1], 0, None, None)
                    self.save_final(local, {"post_id": local.item_id, "kind": "non_vacancy", "vacancies": [],
                                            "reason": "Пустое событие или реакция без вложений.",
                                            "processing_status": "final", "external_requests": []}, [])
                    self.count("prefiltered_non_vacancies", len(group))
                    continue
                jobs.append(self.stage1_job(key, group[0][1], group, source_run=source_run))
                self.count("stage1_shared_tasks", len(group) - 1)

        def accept_initial(job, result):
            self.bind_group(groups[job.key], job.key)
            self.count("stage1a_posts", len(groups[job.key]))
            if result.get("processing_status") == "needs_external_data":
                self.store.db.execute("INSERT INTO stage1_initial VALUES(?,?,?,?)",
                                      (job.key, job.item_id, canonical(result), utcnow()))
                needs_sources[job.key] = result
            else:
                self.save_final(job, result, [])

        shared = {"": {"professional_profile": self.profile.data["match"]}}
        def partial_initial(job, result, positions):
            self.save_partial(job, result, positions, groups[job.key], [])

        allowed = self.batches(1, shared, phase="1A", accept_partial=partial_initial).run(jobs, accept_initial)
        self.count("stage1a_seconds", round(time.monotonic() - stamp, 3))
        with self.store.db:
            for key, result in needs_sources.items():
                group = groups[key]
                provisional = digest([key, "provisional"])
                self.bind_group(group, provisional)
                if self.store.analysis_exists(provisional):
                    self.store.attach_analysis(self.run_id, provisional, state="preliminary", completeness=1)
                else:
                    preview = Job(provisional, group[0][0], group[0][1], 0, None, None)
                    self.save_analysis_result(preview, result, [], state="preliminary", completeness=1)
                self.queue_enrichment(group, key, "pending", [
                    (item["link_id"], item["reason"]) for item in result["external_requests"]
                ], attempted=False)
        if self.period and self.period.get("phase") == "1A":
            return allowed
        if not allowed or not needs_sources:
            return allowed
        stamp = time.monotonic()
        requested, force, new_urls, refresh_urls = {}, set(), set(), set()
        for key in sorted(needs_sources, key=lambda key: (
            # Reserve capacity for older queued publications before prioritizing by fit.
            not any(self.store.db.execute(
                "SELECT 1 FROM enrichment_queue WHERE revision=? AND attempts>=2", (row[0],)
            ).fetchone() for row in groups[key]),
            -max((item.get("match_percent") or 0 for item in needs_sources[key]["vacancies"]), default=0),
        )):
            links = {link["link_id"]: link for link in groups[key][0][1]["external_links"]}
            requested[key] = [links[entry["link_id"]] for entry in needs_sources[key]["external_requests"]]
            urls = {link["url"] for link in requested[key]}
            if all(row[2] == "refresh" for row in groups[key]):
                refresh_urls.update(urls)
            else:
                new_urls.update(urls)
            if refresh_external and any(row[2] == "refresh" for row in groups[key]):
                force.update(link["url"] for link in requested[key])
        if self.period and self.external.access == "force":
            force.update(new_urls | refresh_urls)
        self.count("stage1_external_posts", sum(len(groups[key]) for key in requested))
        resources = self.external.collect([link for key, links in requested.items()
                                           for _ in groups[key] for link in links], force=force,
                                          refresh_only=refresh_urls - new_urls)
        self.stats.update(self.external.stats)
        self.count("external_seconds", round(time.monotonic() - stamp, 3))
        stamp = time.monotonic()
        jobs, dependencies, parts, parent_jobs = [], {}, {}, {}
        with self.store.db:
            for key, links in requested.items():
                missing = [link for link in links if link["url"] not in resources]
                group = groups[key]
                self.store.attribute_external(self.run_id, [
                    resources[link["url"]]["resource_key"] for link in links if link["url"] in resources
                ], [row[0] for row in group])
                inputs = [(link, resources[link["url"]]) for link in links if link["url"] in resources]
                remaining = [(link["url"], "external_budget") for link in missing]
                remaining += [(link["url"], item["status"]) for link, item in inputs
                              if item["freshness"] != "fresh"]
                retryable = bool(missing or any(item["status"] in TEMPORARY for _, item in inputs))
                if not inputs:
                    self.queue_enrichment(group, key, "pending", remaining)
                    self.store.db.executemany(
                        "UPDATE run_posts SET error='external_budget' WHERE run_id=? AND revision=?",
                        ((self.run_id, row[0]) for row in group),
                    )
                    continue
                coverage = sum(item["freshness"] == "fresh" for _, item in inputs)
                confidence = 100 if not retryable else 2 + (97 * coverage // len(links))
                analysis_state = "partial" if retryable else "final"
                final_key = digest([key, [(link["link_id"], item["resource_key"], item["version_id"], item["freshness"])
                                          for link, item in inputs], remaining, analysis_state])
                queue_state = "partial" if retryable else "unavailable" if remaining else "complete"
                if retryable:
                    self.queue_enrichment(group, key, queue_state, remaining)
                    if missing:
                        self.store.db.executemany(
                            "UPDATE run_posts SET error='external_budget' WHERE run_id=? AND revision=?",
                            ((self.run_id, row[0]) for row in group),
                        )
                # Different transport failures present the same unavailable evidence to the model.
                if remaining and not missing and not reprocess and not self.store.analysis_exists(final_key):
                    prior = self.store.db.execute("""
                        SELECT n.key FROM revisions r JOIN analyses n ON n.key=r.latest_key
                        JOIN analysis_progress p ON p.analysis_key=n.key
                        WHERE r.id=? AND n.version=? AND p.state='partial'
                    """,(group[0][0],self.stage1_version)).fetchone()
                    if prior:
                        saved_inputs = {tuple(row) for row in self.store.db.execute("""
                            SELECT link_id,resource_key,version_id,freshness FROM analysis_external WHERE analysis_key=?
                        """,(prior[0],))}
                        if saved_inputs=={(link["link_id"],v["resource_key"],v["version_id"],v["freshness"]) for link,v in inputs}:
                            final_key=prior[0]
                if self.store.analysis_exists(final_key):
                    self.bind_group(group, final_key)
                    self.store.source_cache_hit(self.run_id, "1B", final_key, revisions=[row[0] for row in group])
                    saved = self.store.db.execute("SELECT state,completeness FROM analysis_progress WHERE analysis_key=?",
                                                  (final_key,)).fetchone()
                    saved_state = saved["state"] if saved else analysis_state
                    self.store.attach_analysis(self.run_id, final_key, state=saved_state,
                                               completeness=saved["completeness"] if saved else confidence)
                    if saved_state == "partial" and not missing and self.store.db.execute(
                        "SELECT 1 FROM analyses WHERE key=? AND json_extract(result,'$.kind')='non_vacancy' "
                        "AND json_extract(result,'$.processing_status')='final'", (final_key,)).fetchone():
                        # A validated negative classification requires no enrichment.
                        self.store.db.execute("UPDATE analysis_progress SET state='final',completeness=100 WHERE analysis_key=?", (final_key,))
                        self.store.attach_analysis(self.run_id, final_key)
                        saved_state = "final"
                    if saved_state == "final" and self.store.db.execute(
                        "SELECT 1 FROM analyses WHERE key=? AND json_extract(result,'$.kind')='unavailable'",
                        (final_key,)).fetchone():
                        saved_state = "partial"
                    if saved_state == "final":
                        self.queue_enrichment(group, key, "unavailable" if remaining else "complete", remaining)
                    else:
                        self.mark_partial(group, key, remaining, increment=not retryable)
                    self.count("stage1_cache_hits", len(group))
                    self.count("stage1b_cache_hits", len(group))
                    continue
                payload = group[0][1] | {
                    "external_policy": {"phase": "1B", "max_links": 0},
                    "preliminary_findings": needs_sources[key]["vacancies"],
                    "external_missing": [{"link_id": link["link_id"], "reason": "external_budget"} for link in missing],
                    "external_sources": self.diagnostics.redact(
                        model_sources(inputs,settings,self.stats)
                    ),
                }
                split = self.digest_jobs(key, payload, group, inputs, source_run)
                if split:
                    parent_jobs[final_key] = (Job(final_key, payload["post_id"], payload, 0, None, None), split)
                    for part_key, child in split.items():
                        if child:
                            parts[part_key] = final_key
                            jobs.append(child)
                else:
                    jobs.append(self.stage1_job(final_key, payload, group, source_run=source_run))
                dependencies[final_key] = (inputs, analysis_state, confidence, group, key, queue_state, remaining)
                self.count("stage1_reassessed_posts", sum(origin == "refresh" for _, _, origin in group))

        def accept_final(job, result):
            if job.key in parts:
                self.store.db.execute("INSERT OR IGNORE INTO digest_parts VALUES(?,?,?)",
                                      (job.key, canonical(self.diagnostics.redact(result)), utcnow()))
                return
            self.count("stage1b_posts")
            self.count("external_review_vacancies", sum(bool(item.get("external_review")) for item in result["vacancies"]))
            inputs, state, confidence, group, key, queue_state, remaining = dependencies[job.key]
            self.bind_group(group, job.key)
            missing = bool(job.payload.get("external_missing"))
            statuses = self.assessment_states(result, inputs, missing)
            if result["kind"] == "unavailable":
                state, confidence = "partial", min(99, confidence)
            elif statuses or result["kind"] == "non_vacancy":
                state = "final" if all(s == "final" for s in statuses) and not missing else "partial"
                confidence = 100 if state == "final" else min(99, confidence)
            if state == "final":
                queue_state = "unavailable" if remaining else "complete"
                self.save_final(job, result, inputs)
                self.queue_enrichment(group, key, queue_state, remaining)
            else:
                self.save_analysis_result(job, result, inputs, state=state, completeness=confidence)
                self.mark_partial(group, key, remaining, increment=queue_state != "partial")

        def partial_enriched(job, result, positions):
            if job.key in parts:
                return
            inputs, _, _, group, _, _, _ = dependencies[job.key]
            self.save_partial(job, result, positions, group, inputs)

        batch_size = settings.enriched_batch_size
        if jobs and all(len(job.payload["external_sources"]) <= 2
                        and len(canonical(job.payload).encode("utf-8")) <= 3000 for job in jobs):
            batch_size = max(batch_size, settings.enriched_light_batch_size)
        allowed = self.batches(1, shared, phase="1B", batch_size=batch_size,
                               max_input_bytes=settings.enriched_max_input_bytes, accept_partial=partial_enriched).run(
            jobs, accept_final,
        )
        with self.store.db:
            for parent, (job, children) in parent_jobs.items():
                results = {row["key"]: read_json(row["result"]) for row in self.store.db.execute(
                    "SELECT key,result FROM digest_parts WHERE key IN (SELECT value FROM json_each(?))",
                    (canonical(list(children)),))}
                vacancies = [v for child in children if child in results for v in results[child]["vacancies"]]
                combined = {"post_id": job.item_id, "kind": "vacancies" if vacancies else "unavailable",
                            "vacancies": vacancies, "reason": "Раздельная оценка позиций подборки"}
                if len(results) == len(children):
                    accept_final(job, combined)
                elif vacancies:
                    inputs, _, _, group, key, _, remaining = dependencies[parent]
                    self.assessment_states(combined, inputs, False)
                    self.save_partial(job, combined, list(range(len(vacancies))), group, inputs)
                    self.mark_partial(group, key, remaining or [("", "digest_incomplete")])
                else:
                    self.save_partial(job, None, [], dependencies[parent][3], [])
        self.count("stage1b_seconds", round(time.monotonic() - stamp, 3))
        return allowed

    def mark_partial(self, group, key, remaining, *, increment=True):
        pending = remaining or [("", "insufficient_information")]
        retryable = any(code in {"external_budget", "digest_incomplete"} or (
            code in TEMPORARY and not self.store.db.execute(
                "SELECT 1 FROM external_retry WHERE resource_key=? AND state='manual'",
                (self.external.key(url)[0],)).fetchone()) for url, code in pending)
        if not retryable:
            self.queue_enrichment(group, key, "manual_review", pending)
            self.store.db.executemany("UPDATE run_posts SET state='manual_review',error=? WHERE run_id=? AND revision=?",
                                      ((pending[0][1], self.run_id, row[0]) for row in group))
            return
        if increment:
            self.queue_enrichment(group, key, "partial", pending)
        reason = "external_budget" if any(code == "external_budget" for _, code in pending) else pending[0][1]
        self.store.db.executemany("UPDATE run_posts SET state='pending',error=? WHERE run_id=? AND revision=?",
                                  ((reason, self.run_id, row[0]) for row in group))

    @staticmethod
    def assessment_states(result, inputs, missing):
        unavailable = {link["link_id"]: row for link, row in inputs if row["freshness"] != "fresh"}
        states = []
        for item in result["vacancies"]:
            refs = set(item.get("external_link_ids", ())) | {item.get("identity_link_id")}
            affected = [row for ref, row in unavailable.items() if ref in refs]
            if any(link["link_id"] == item.get("identity_link_id") and row["status"] == "vacancy_archived"
                   for link, row in inputs) and "status_conflict" not in item.get("review_flags", ()):
                item.update(vacancy_status="archived", vacancy_status_evidence="vacancy_archived " + item["identity_link_id"])
            if (item.get("vacancy_status") in {"archived", "closed"} and item.get("vacancy_status_evidence")
                    and "404" not in item["vacancy_status_evidence"]):
                item.update(assessment_state="final", external_review=False)
                states.append("final")
                continue
            incomplete = item.get("external_review") or item.get("information_completeness") == "insufficient"
            if affected and (item.get("sufficient_information") is not True or any(row["freshness"] == "stale" for row in affected)):
                incomplete = True
            if missing and (not (refs - {None}) or item.get("sufficient_information") is not True):
                incomplete = True
            if (affected and item.get("sufficient_information") and not missing and
                    len(item.get("mandatory_requirements") or item.get("requirements") or []) >= 2
                    and all(row["freshness"] != "stale" for row in affected)):
                incomplete = False
            incomplete = incomplete or bool(item.get("review_flags")) or (
                item.get("external_review") and not item.get("sufficient_information", True))
            item["assessment_state"] = "partial" if incomplete else "final"
            if incomplete:
                item["assessment_reason"] = item["reason"]
            states.append(item["assessment_state"])
        return states

    def digest_jobs(self, key, payload, group, inputs, source_run):
        # Split only on verified one-to-one links. An ambiguous digest must keep
        # common context, and must not lose roles without a dedicated URL.
        findings = payload["preliminary_findings"]
        by_link = {v.get("identity_link_id"): v for v in findings}
        refs = [link["link_id"] for link, _ in inputs]
        if (len(refs) < 2 or len(findings) != len(refs) or set(refs) != set(by_link)
                or payload["external_missing"]):
            return {}
        children = {}
        for (link, source), data in zip(inputs, payload["external_sources"], strict=True):
            ref = link["link_id"]
            # Failed transports carry identical evidence. Reuse legacy digest parts too.
            child_key = digest(["role", key, ref, source["version_id"], source["freshness"],
                                "success" if source["freshness"]=="fresh" else "unavailable"])
            if source["freshness"]!="fresh":
                for old in ("network_error","timeout","access_denied","http_error"):
                    candidate = digest(["role",key,ref,source["version_id"],source["freshness"],old])
                    if self.store.db.execute("SELECT 1 FROM digest_parts WHERE key=?",(candidate,)).fetchone():
                        child_key=candidate
                        break
            saved = self.store.db.execute("SELECT 1 FROM digest_parts WHERE key=?", (child_key,)).fetchone()
            if saved:
                children[child_key] = None
                self.count("digest_part_cache_hits")
                continue
            # Each verified role gets its own source budget when a digest splits.
            data = self.diagnostics.redact(model_sources([(link,source)],self.config.external_fetch,self.stats))[0]
            part = payload | {"external_links": [link], "external_sources": [data], "focus_link_ids": [ref],
                              "preliminary_findings": [by_link[ref]]}
            from .batching import focused_content
            part["content"] = focused_content(payload["content"], payload["external_links"], {ref})
            part["focus_instruction"] = "Верни ровно одну вакансию из preliminary_findings с identity_link_id из focus_link_ids. Остальные позиции уже обрабатываются отдельно."
            children[child_key] = self.stage1_job(child_key, part, group, source_run=source_run)
        return children

    def terminal_revision(self, revision, analysis_key):
        statuses = self.store.db.execute("""
            SELECT DISTINCT coalesce(u.status,?) FROM assessments a JOIN facts f ON f.id=a.fact_id
            LEFT JOIN user_statuses u ON u.vacancy_id=f.vacancy_id
            JOIN vacancy_sources s ON s.assessment=a.id
            WHERE s.revision=? AND a.analysis_key=?
            AND coalesce((SELECT state FROM analysis_progress WHERE analysis_key=?),'final')='final'
        """, (MANUAL_STATUSES[0], revision, analysis_key, analysis_key)).fetchall()
        return bool(statuses) and all(row[0] not in self.config.manual_policy.auto_evaluate for row in statuses)

    def queue_enrichment(self, group, key, state, remaining, *, attempted=True):
        now = datetime.now(timezone.utc)
        for revision, _, _ in group:
            row = self.store.db.execute("SELECT attempts,next_at FROM enrichment_queue WHERE revision=?",
                                        (revision,)).fetchone()
            attempts = (row["attempts"] if row else 0) + int(attempted)
            budget = any(reason == "external_budget" for _, reason in remaining)
            delay = 0 if budget else min(24, 2 ** min(attempts, 5))
            next_at = (now + timedelta(hours=delay)).isoformat() if state in {"pending", "partial"} else None
            if next_at and attempted:
                due = [q[0] for url,_ in remaining if url and (q:=self.store.db.execute(
                    "SELECT next_at FROM external_retry WHERE resource_key=? AND state='waiting'",
                    (self.external.key(url)[0],)).fetchone())]
                if due:
                    next_at=min(due)
            if not attempted and row:
                continue
            self.store.db.execute("""
                INSERT INTO enrichment_queue VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(revision) DO UPDATE SET initial_key=excluded.initial_key,state=excluded.state,
                    remaining=excluded.remaining,attempts=excluded.attempts,next_at=excluded.next_at,updated_at=excluded.updated_at
            """, (revision, key, state, canonical(remaining), attempts, next_at, now.isoformat()))

    def initial_payload(self, revision, raw):
        settings = self.config.external_fetch
        links = post_links(raw)
        maximum = settings.max_links_per_post
        text = raw["content"].get("text") or ""
        if len(links) > maximum and len([block for block in text.split("\n\n") if block.strip()]) >= 3:
            maximum = max(maximum, settings.max_digest_links_per_post)
        if raw["channel_id"].startswith("u:"):
            content = raw["content"] | {"forwarded_from": None, "album_id": None, "attachment": None}
            content["entities"] = [{k:v for k,v in entry.items() if k not in {"user_id", "document_id"}}
                                   for entry in content["entities"]]
            raw = {"personal_dialog": True, "posted_at": raw["posted_at"], "content": content}
        return {"post_id": revision, **self.diagnostics.redact(scrub(raw)),
                "external_links": self.diagnostics.redact(links),
                "external_policy": {"phase": "1A", "max_links": min(maximum, len(links)) if settings.enabled else 0}}

    @staticmethod
    def link_ids(payload):
        return [link["link_id"] for link in payload["external_links"]]

    def bind_pending(self, group, key):
        # Keep this run's validated subset visible until its replacement commits.
        self.store.db.executemany("""
            UPDATE run_posts SET analysis_key=? WHERE run_id=? AND revision=?
            AND NOT EXISTS (SELECT 1 FROM analyses WHERE key=run_posts.analysis_key)
        """, ((key, self.run_id, revision) for revision, _, _ in group))

    def bind_group(self, group, key):
        for revision, _, _ in group:
            self.store.bind_analysis(self.run_id, revision, key)

    def stage1_job(self, key, payload, group, *, source_run=None):
        task = self.store.register_task(self.run_id, 1, key, payload["post_id"])
        if source_run and not task["correction"]:
            previous = self.store.db.execute("""
                SELECT correction FROM tasks WHERE run_id=? AND stage=1 AND key=? AND item_id=?
                AND state!='done' AND json_extract(correction,'$.vacancy_repair') IS NOT NULL
            """, (source_run, key, task["item_id"])).fetchone()
            if previous:
                task["correction"] = previous["correction"]
        if source_run and not task["correction"] and not payload.get("external_sources"):
            previous = self.store.db.execute("""
                SELECT correction FROM tasks WHERE run_id=? AND stage=1 AND item_id=?
                AND error='missing_id' AND phase='1A'
            """, (source_run, task["item_id"])).fetchone()
            if previous:
                task["correction"] = canonical(read_json(previous[0] or "{}") | {"code": "missing_id", "simplify": True})
        if task["item_id"] != payload["post_id"] and not payload.get("focus_link_ids"):
            raw = read_json(self.store.db.execute(
                "SELECT payload FROM revisions WHERE id=?", (task["item_id"],),
            ).fetchone()[0])
            fields = {name: payload[name] for name in ("external_policy", "external_sources", "external_missing", "preliminary_findings") if name in payload}
            payload = self.initial_payload(task["item_id"], raw) | fields
        size = len((payload["content"]["text"] or "").encode("utf-8"))
        codex = self.config.codex
        complex_post = size >= codex.stage1_complex_text_bytes or len(payload["external_links"]) > 5
        limit = min(codex.stage1_batch_size, codex.stage1_complex_batch_size) if complex_post else 20
        if (task["correction"] and read_json(task["correction"]).get("code") == "missing_id"
                and (task["attempts"] >= 2 or read_json(task["correction"]).get("simplify"))):
            limit = 1
        return self.job(task, payload, output_bytes=size + 900, split_limit=limit,
                        source_revisions=tuple(revision for revision, _, _ in group))

    def save_final(self, job, result, inputs):
        self.save_analysis_result(job, result, inputs)

    def save_partial(self, job, result, positions, group, inputs):
        if result is None:
            for revision, _, _ in group:
                previous = self.store.db.execute("""
                    SELECT r.latest_key FROM revisions r JOIN analysis_progress p ON p.analysis_key=r.latest_key
                    WHERE r.id=? AND p.state IN ('partial','preliminary')
                """, (revision,)).fetchone()
                if previous:
                    self.bind_pending([(revision, None, None)], previous["latest_key"])
            return
        key = digest([job.key, "validated_subset", positions, result])
        self.bind_group(group, key)
        if self.store.analysis_exists(key):
            self.store.attach_analysis(self.run_id, key, state="partial", completeness=1)
        else:
            partial_job = Job(key, job.item_id, job.payload, 0, None, None)
            self.save_analysis_result(partial_job, result, inputs, state="partial", completeness=1, positions=positions)
        self.count("stage1_partial_posts", len(group))

    def save_analysis_result(self, job, result, inputs, *, state="final", completeness=100, positions=None):
        result = self.diagnostics.redact(result)
        links = {item["link_id"]: item["url"] for item in job.payload["external_links"]}
        sources = {link["link_id"]: row for link, row in inputs}
        identities = {}
        if positions is None:
            positions = range(len(result["vacancies"]))
        for position, item in zip(positions, result["vacancies"], strict=True):
            used = set(item.get("external_link_ids", ())) | {item.get("identity_link_id")}
            evidence = [read_json(row["content"]) for ref, row in sources.items()
                        if ref in used and row.get("content") and row["freshness"] == "fresh"]
            body = role_text(job.payload, item, digest=len(result["vacancies"]) > 1 or
                             (state == "partial" and not item.get("assessment_state")))
            check_location(item, job.payload["content"].get("text") or "", body, evidence)
            apply_source_evidence(item, evidence)
            source_text = [body, *[s.get("text") or "" for s in evidence if s]]
            identity = item.get("identity_link_id")
            archived = ("vacancy_archived " + identity if identity and
                        sources.get(identity, {}).get("status") == "vacancy_archived" else None)
            apply_assessment(item, self.config, profile=self.profile.data["match"],
                             source="\n".join(source_text), archived=archived)
            if state == "partial" and not item.get("assessment_state"):
                item.update(assessment_state="partial", application_eligibility=False, preliminary_score=True)
            if state == "preliminary" and not item.get("confirmed_closure"):
                item.update(application_eligibility=False, preliminary_score=True)
                if item["decision"] == "suitable":
                    item.update(decision="needs_review", reason="Ожидается проверка источников")
                item.update(assessment_state="preliminary", assessment_reason="Ожидается проверка источников")
            link_id = item.get("identity_link_id")
            url = normalize_url(links.get(link_id))
            if not url:
                continue
            source = sources.get(link_id, {})
            content = read_json(source["content"]) if source.get("content") else {}
            final = normalize_url(content.get("url"))
            if known := hh_id(url) or hh_id(final):
                identity = "hh:" + known
            else:
                # Use content-backed canonical evidence even if the same version
                # is now stale. A temporary error must not change the vacancy ID.
                identity = listing_url(content) if content else None
                identity = identity or url
            identities[position] = (identity, (links[link_id], url, final, identity))
        counts = Counter(identity for identity, _ in identities.values())
        identities = {position: pair for position, pair in identities.items() if counts[pair[0]] == 1}
        raw = read_json(self.store.db.execute("SELECT payload FROM revisions WHERE id=?",
                                             (job.item_id,)).fetchone()[0])
        self.store.save_analysis(self.run_id, job.key, self.stage1_version, job.item_id, result, {},
                                 identities=identities,
                                 source_scope=post_identity(raw, self.config.source_sensitive_channels),
                                 state=state, completeness=completeness, positions=positions)
        self.store.db.execute("INSERT INTO profile_analyses VALUES(?,?)", (job.key, self.profile.sha256))
        if state == "final":
            self.store.db.execute("""DELETE FROM assessment_queue WHERE assessment IN (
                SELECT a.id FROM assessments a JOIN analyses s ON s.key=a.analysis_key
                WHERE s.original_revision=? AND a.analysis_key!=?)""", (job.item_id, job.key))
        for link, item in inputs:
            self.store.db.execute("INSERT INTO analysis_external VALUES(?,?,?,?,?,?,?,?)", (
                job.key, link["link_id"], item["resource_key"], item["attempt_id"], item["version_id"],
                item["freshness"], item["cached"], link["url"],
            ))

    def count(self, key, amount=1):
        self.stats[key] = self.stats.get(key, 0) + amount

    @staticmethod
    def job(task, payload, **kwargs):
        return Job(task["key"], task["item_id"], payload, task["attempts"], task["last_request"],
                   read_json(task["correction"]) if task["correction"] else None, **kwargs)

    def batches(self, stage, shared, *, instructions=None, **options):
        return Batches(self.store, self.run_id, stage, self.config.codex, self.backend, instructions or self.prompts[stage],
                       self.policy[stage], shared, self.diagnostics, delay=self.delay, stop=self.stop, window=self.window, **options)

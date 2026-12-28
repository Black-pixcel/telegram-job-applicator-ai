"""Inert boundary for external enrichment. Retains pure evidence transformations."""
from urllib.parse import urlsplit

from .external_links import normalize_url
from .util import canonical, read_json

TEMPORARY = {"timeout", "network_error", "http_error_temporary", "rate_limited",
             "dns_error","connect_timeout","tls_handshake_timeout","tls_unexpected_eof","connection_reset",
             "connection_refused","connection_error","no_route_to_host","read_timeout","write_timeout",
             "pool_timeout","http_protocol_error","http_429","http_5xx","browser_crash","browser_timeout",
             "circuit_open","flood_wait","external_budget","dns_timeout","attempt_timeout","content_not_ready",
             "insufficient_content","empty_content","javascript_required","extraction_failed","parse_error"}


class ExternalCache:
    extraction = "offline"

    def __init__(self, store, run_id, settings, *, transport=None):
        if settings.enabled or transport is not None:
            raise ValueError("External transports are unavailable")
        self.stats = {}

    def collect(self, links, **options):
        if links:
            raise ValueError("External requests are unavailable")
        return {}

    def key(self, url):
        raise ValueError("No external keys in this edition")

    def refresh_posts(self, **options):
        raise ValueError("External refresh is unavailable")


def job_postings(data):
    pending = [data.get("json_ld", [])]
    jobs = []
    while pending:
        value = pending.pop()
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            kind = value.get("@type", [])
            if kind == "JobPosting" or isinstance(kind, list) and "JobPosting" in kind:
                jobs.append(value)
            pending.extend(value.values())
    return jobs


def listing_url(content):
    """Corroborate canonical metadata with the single listing's structured URL."""
    final = normalize_url(content.get("url"))
    if not final:
        return None
    data = content["data"]
    jobs = job_postings(data)
    if len(jobs) != 1:
        return None
    canonical_url = normalize_url(data.get("canonical_url"))
    if canonical_url and normalize_url(jobs[0].get("url")) == canonical_url:
        current, proposed = urlsplit(final), urlsplit(canonical_url)
        if current.hostname == proposed.hostname and current.query == proposed.query and current.fragment == proposed.fragment:
            return canonical_url
    return final


def source_for_model(link, row):
    content = read_json(row["content"]) if row["content"] else {}
    url = content.get("url") or row["final_url"] or normalize_url(link["url"])
    if isinstance(data := content.get("data"), dict):
        postings = job_postings(data)
        if postings:
            data = data | {"json_ld": postings}
        # Strip exact duplicates only. Keep application URLs, ATS fields and qualifications.
        if isinstance(data.get("metadata"), dict):
            data = data | {"metadata": {k: v for k, v in data["metadata"].items()
                                        if not isinstance(v, str) or v not in content.get("text", "")}}
        if isinstance(data.get("links"), list):
            seen = set()
            links = []
            for entry in data["links"]:
                key = canonical(entry)
                if key not in seen:
                    links.append(entry)
                    seen.add(key)
            data = data | {"links": links}
        content = content | {"data": {k: v for k, v in data.items() if v}}
    # Keep semantic state in the model input. Times, HTTP details and cache-hit
    # flags belong to the historical reporting snapshot.
    return {"link_id": link["link_id"], "url": url, "availability": row["freshness"],
            **{field: content[field] for field in ("text", "data", "truncated", "content_type") if field in content}}

def model_sources(inputs, settings, stats):
    """Preserve unique facts, budget each document and share slack across shorter ones."""
    from .external_content import fit_sections
    from .batching import estimate_tokens
    sources = [source_for_model(link,row) for link,row in inputs]
    sizes = [estimate_tokens(canonical(src)) for src in sources]
    remaining = settings.max_vacancy_tokens
    unallocated = remaining
    for index,i in enumerate(sorted(range(len(sources)),key=sizes.__getitem__)):
        src = sources[i]
        cap = min(settings.max_resource_tokens,unallocated//(len(sources)-index))
        unallocated -= min(sizes[i],cap)
        if sizes[i]>settings.target_resource_tokens:
            stats["external_above_resource_target"]=stats.get("external_above_resource_target",0)+1
        if sizes[i]>cap:
            data = src.get("data",{}).copy()
            for field in ("metadata","canonical_url","links"):
                if estimate_tokens(canonical(src))<=cap:
                    break
                if field=="links":
                    data[field]=data.get(field,[])[:4]
                else:
                    data.pop(field,None)
                src["data"]=data
            if estimate_tokens(canonical(data))>cap//2:
                # Preserve complete application fields where possible. The original is retained in SQLite.
                data = {k:v for k,v in data.items() if k in {"title","links","headhunter","json_ld"}}
                if estimate_tokens(canonical(data))>cap//2:
                    data = {"title":str(data.get("title",""))[:120]}
                src["data"]=data
            text = src.pop("text","")
            src.update(truncated=True,limit_reason="resource_limit" if cap==settings.max_resource_tokens else "vacancy_limit")
            src["text"],_ = fit_sections(text,max(0,2*(cap-estimate_tokens(canonical(src))-32)))
            while estimate_tokens(canonical(src))>cap and src["text"]:
                src["text"],_ = fit_sections(src["text"],int(len(src["text"].encode())*.9))
            stats["external_bounded_sources"]=stats.get("external_bounded_sources",0)+1
        remaining -= estimate_tokens(canonical(src))
    if settings.max_vacancy_tokens-remaining>settings.target_vacancy_tokens:
        stats["external_above_vacancy_target"]=stats.get("external_above_vacancy_target",0)+1
    return sources

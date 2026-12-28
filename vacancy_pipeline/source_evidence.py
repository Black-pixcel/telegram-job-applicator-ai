"""Local checks on existing roles. Source structure never creates an opening."""

import re

from .util import read_json
from .external_links import post_links

OPEN = re.compile(r"\b(?:вакансия (?:ещ[её] )?(?:актуальна|открыта|активна)|при[её]м (?:откликов|заявок) открыт|"
                  r"(?:position|job|vacancy) (?:is )?(?:still )?open|now accepting applications)\b", re.I)
CLOSED = re.compile(r"\b(?:ваканси[яи] (?:уже )?(?:закрыта|в архиве|архивирована|неактуальна)|"
                    r"(?:позиция|набор) закрыт[а]?|отклики больше не принимаются|в архиве|"
                    r"(?:position|job|vacancy) (?:is |has been )?(?:closed|filled|archived)|"
                    r"no longer accepting applications)\b", re.I)


def flag(item, code):
    flags = item.setdefault("review_flags", [])
    if code not in flags:
        flags.append(code)


def role_text(payload, item, *, digest=False):
    """Scope evidence by Telegram UTF-16 offsets or by repeated, explicit role headings."""
    text = payload["content"].get("text") or ""
    sections = role_sections(text)
    if sections:
        selected = [block for name, block in sections if name in item["title"].casefold()]
        if len(selected) == 1:
            return selected[0]
        if selected:
            return ""
    if not digest:
        return text
    ref = item.get("identity_link_id")
    offsets = {occ["offset_utf16"]: link["link_id"] for link in payload.get("external_links", [])
               for occ in link.get("occurrences", []) if isinstance(occ.get("offset_utf16"), int)}
    if ref and ref in offsets.values():
        start, lines = 0, []
        for line in text.splitlines(keepends=True):
            end = start + len(line.encode("utf-16-le")) // 2
            if {key for pos, key in offsets.items() if start <= pos < end} == {ref}:
                lines.append(line)
            start = end
        return "".join(lines)
    # Multi-role post without reliable spans. Only a unique block naming this role is evidence.
    title = item["title"].casefold()
    blocks = [part for part in re.split(r"\n\s*\n", text) if title in part.casefold()]
    return blocks[0] if len(blocks) == 1 else ""


def role_sections(text):
    listed = {m[1].strip().casefold() for m in re.finditer(r"(?m)^[-•—] +([^()\n]{4,70}) *\([^\n]+\) *$", text)}
    if len(listed) < 2:
        return []
    heads = [m for m in re.finditer(r"(?m)^[^\n]{4,70}$", text) if m[0].strip().casefold() in listed]
    if len({m[0].casefold() for m in heads}) < 2:
        return []
    return [(m[0].strip().casefold(), text[m.start():end]) for m, end in
            zip(heads, [h.start() for h in heads[1:]] + [len(text)], strict=True)]


def check_status(item, source, archived=None):
    status = item.get("vacancy_status", "unknown")
    quote = (item.get("vacancy_status_evidence") or "").strip()
    if source is None:
        source = item.get("vacancy_text") or ""
    if archived and not OPEN.search(source):
        item.update(vacancy_status="archived", vacancy_status_evidence=archived)
        return
    conflict = OPEN.search(source) and (archived or CLOSED.search(source))
    if conflict:
        flag(item, "status_conflict")
        item["status_sources"] = [m[0] for m in (OPEN.search(source), CLOSED.search(source)) if m]
        if archived:
            item["status_sources"].append(archived)
    elif status == "unknown":
        if CLOSED.search(source):
            flag(item, "unconfirmed_closure")
        return
    elif quote and quote in source and (OPEN if status == "active" else CLOSED).search(quote) and not re.search(
            r"\b(?:403|404|captcha)\b", quote, re.I):
        return
    elif status in {"closed", "archived"} or CLOSED.search(source):
        flag(item, "unconfirmed_closure")
    item.setdefault("status_ai", {"status": status, "quote": quote})
    item.update(vacancy_status="unknown", vacancy_status_evidence=None)


BAD_GROUP = re.compile(r"(?<!\d)\d{1,3}[ \u00a0\u202f]\d{4,}(?!\d)")
MONEY = re.compile(r"(?<!\d)(?:\d{1,3}(?:[ .,\u00a0\u202f]\d{3})+|\d{4,})(?!\d)")


def salary_evidence(item, source):
    salary = item.get("salary")
    if not salary or item.get("salary_kind") in ("multiple", "ambiguous"):
        return
    original = salary.get("text") or ""
    low, high = salary.get("min"), salary.get("max")
    numbers = {n for n in (low, high) if n is not None}
    def amounts(line):
        return {int(re.sub(r"\D", "", n)) for n in MONEY.findall(line) if len(n) < 32}

    lines = [line.strip() for line in (source or "").splitlines()
             if amounts(line) & numbers or BAD_GROUP.search(line)]
    context = "\n".join(lines) or original
    multi = len({code for code, pattern in (("USD", r"\$|USD"), ("EUR", "€|EUR"), ("GBP", "£|GBP"),
                                            ("RUB", "₽|RUB|руб"), ("AED", "AED"))
                 if re.search(pattern, original + "\n" + context, re.I)}) > 1
    training = re.search(r"обучени|стажиров|internship|training", context, re.I) and re.search(
        r"после|по окончании|after|завершени", context, re.I)
    if BAD_GROUP.search(context) or BAD_GROUP.search(original):
        kind = "ambiguous"
    elif multi or training or (re.search(r"\bgross\b", context, re.I) and re.search(r"\bnet\b", context, re.I)):
        kind = "multiple"
    else:
        kind = None
    if kind:
        item.setdefault("salary_ai", salary.copy())
        salary.update(min=None, max=None, text=context if not multi or len(context) > len(original) else original,
                      currency=None if multi else salary.get("currency"), tax="unknown")
        item["salary_kind"] = kind
        return
    if len(numbers) == 1:
        for match in MONEY.finditer(context):
            if amounts(match[0]) != numbers:
                continue
            before = context[:match.start()]
            if re.search(r"\b(?:до|up to)\s*$", before, re.I):
                salary.update(min=None, max=next(iter(numbers)), text=context.splitlines()[before.count("\n")])
                break
            if re.search(r"\b(?:от|from)\s*$", before, re.I):
                salary.update(min=next(iter(numbers)), max=None, text=context.splitlines()[before.count("\n")])
                break
    low, high = salary.get("min"), salary.get("max")
    item["salary_kind"] = ("unknown" if low is None and high is None else "upper" if low is None else
                           "lower" if high is None else "fixed" if low == high else "range")


def confirmed_pay(salary, source):
    """A hard minimum requires comparable units and the actual upper amount in the source."""
    if source is None:
        return True
    amount = salary.get("max")
    if not amount or not float(amount).is_integer():
        return False
    amount_pattern = r"[ \u00a0\u202f,.]?".join(f"{int(amount):,}".split(","))
    tax = r"на руки|после (?:вычета )?налог\w*|\bnet\b" if salary.get("tax") == "net" else r"до вычета|\bgross\b"
    currency = str(salary.get("currency") or "").lower()
    unit = r"руб|₽|\brub\b" if currency in {"руб", "руб.", "₽", "rub", "rur"} else re.escape(currency)
    period = str(salary.get("period") or "").lower()
    if period in {"month", "monthly", "per month", "месяц", "в месяц", "ежемесячно"}:
        interval = r"мес|month"
    elif period in {"year", "yearly", "annual", "год", "в год"}:
        interval = r"год|year|annual"
    elif period in {"hour", "hourly", "час", "в час"}:
        interval = r"час|hour"
    else:
        return False
    return any(re.search(r"(?<!\d)" + amount_pattern + r"(?!\d)", line)
               and re.search(tax, line, re.I) and re.search(unit, line, re.I)
               and re.search(interval, line, re.I)
               for line in source.splitlines())


def check_location(item, text, body, sources):
    """Compare a digest's city header to a single JobPosting locality."""
    from .external_cache import job_postings

    if not body or body == text or text.count(body) != 1:
        return
    headers = re.findall(r"(?m)^([А-ЯЁ][а-яё-]{2,30}|СПб):\s*$", text[:text.index(body)])
    if not headers:
        return
    city = headers[-1]
    city = "Санкт-Петербург" if city == "СПб" else city
    if city.casefold() in {"вакансии", "требования", "условия", "обязанности", "удаленно", "удалённо"}:
        return
    for source in sources:
        jobs = job_postings(source.get("data") or {})
        place = jobs[0].get("jobLocation") if len(jobs) == 1 else None
        address = place.get("address") if isinstance(place, dict) else None
        locality = address.get("addressLocality") if isinstance(address, dict) else None
        if isinstance(locality, str) and locality.strip() and city.casefold() != locality.strip().casefold():
            flag(item, "location_conflict")
            item["source_conflicts"] = {"telegram": headers[-1], "external": locality,
                                        "link_id": item.get("identity_link_id")}
            item.update(location=None, location_status="clarify")
            return


def saved_sources(db, analysis_key, item):
    row = db.execute("""
        SELECT r.payload, json_array_length(a.result,'$.vacancies') AS roles
        FROM analyses a JOIN revisions r ON r.id=a.original_revision WHERE a.key=?
    """, (analysis_key,)).fetchone()
    if not row:
        return "", []
    post = read_json(row["payload"])
    original = role_text(post | {"external_links": post_links(post)}, item, digest=row["roles"] > 1)
    used = set(item.get("external_link_ids", [])) | {item.get("identity_link_id")}
    external = [read_json(content) for ref, content in db.execute("""
        SELECT e.link_id,v.content FROM analysis_external e JOIN external_versions v ON v.id=e.version_id
        WHERE e.analysis_key=? AND e.freshness='fresh'
    """, (analysis_key,)) if ref in used]
    return original, external


def related_links(payload, roles):
    """Uncovered, labelled links below an explicit related openings heading. Advisory only."""
    text = (payload.get("content") or {}).get("text") or ""
    header = re.search(r"(?im)^\W*(?:другие вакансии|больше вакансий в компании|other openings)\b", text)
    if not header or not roles:
        return []
    offset = len(text[:header.end()].encode("utf-16-le")) // 2
    used = {r.get("identity_link_id") for r in roles}
    used.update(ref for role in roles for ref in role.get("external_link_ids", []))
    links = []
    for link in payload.get("external_links", []):
        if link["link_id"] in used or re.match(r"https?://(?:www\.)?t\.me/", link["url"], re.I):
            continue
        for occ in link.get("occurrences", []):
            label = occ.get("label", "")
            if (isinstance(occ.get("offset_utf16"), int) and occ["offset_utf16"] >= offset and len(label.split()) >= 2 and
                    not re.search("реклам|подпис|канал|размест|рассылк|вакансии|advertis|subscribe", label, re.I)):
                links.append(link["link_id"])
                break
    return links

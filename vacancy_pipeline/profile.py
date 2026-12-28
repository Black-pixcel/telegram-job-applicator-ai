"""Parse the Markdown master profile without discarding its matching context."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

from .util import digest, read_json, write_json

SCHEMA_VERSION = 3
PROFILE_CACHE_VERSION = 6
CONTACT_FIELDS = ("Location", "Phone", "Primary email", "Telegram", "LinkedIn", "Website", "Portfolio", "GitHub")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
BULLET = re.compile(r"^\s*[-*]\s+(.+?)\s*$")
PERIOD = re.compile(r"^([A-Za-z]+) (\d{4})\s*[–—-]\s*([A-Za-z]+) (\d{4})\.?$")
MONTHS = dict(zip(
    "January February March April May June July August September October November December".split(),
    "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split(), strict=True,
))
PRIVATE = re.compile(r"^\s*[-*]?\s*(?:professional reference|reference contact|referee)\b", re.I)
NEGATIVE = re.compile(r"\b(?:no practical experience|not used|no hands-on|not a user|theoretical.only)\b", re.I)


def public_fact(value):
    lower = value.casefold()
    if lower.startswith(("no ", "not ", "do not ", "skills not ")) or NEGATIVE.match(value):
        return "", "not_present", [value]
    if "limited practical experience" in lower:
        claim, _, restriction = value.partition(";")
        return claim.rstrip("."), "limited_practical", [restriction.strip()] if restriction else []
    if "theoretical knowledge" in lower:
        claim, _, restriction = value.partition(";")
        return claim.rstrip("."), "theoretical", [restriction.strip()] if restriction else []
    for separator in ("; no claim of ", " rather than independently "):
        if separator in lower:
            offset = lower.index(separator)
            return value[:offset].rstrip("."), "practical", [value[offset:].lstrip("; ")]
    return value, "practical", []


def slug(text):
    return re.sub(r"[^\w]+", "_", normalize("NFKC", text).casefold()).strip("_")


def mapped(lines):
    return dict(line.rstrip(".").split(": ", 1) for line in lines if ": " in line)


def career_months(employment, title=None):
    """Union of calendar months, excluding each end boundary. Never infer technology use."""
    months = set()
    for job in employment.values():
        if title and job.get("title", "").casefold() != title.casefold():
            continue
        period = job.get("period")
        if not period or period[0] not in MONTHS or period[2] not in MONTHS:
            return None
        start, first, end, last = period
        lo = int(first) * 12 + list(MONTHS).index(start)
        hi = int(last) * 12 + list(MONTHS).index(end)
        if hi < lo:
            return None
        months.update(range(lo, hi))
    return len(months)


def parse(markdown):
    personal, employment, projects, facts = {}, {}, {}, {}
    education, languages, match, annotated, constraints = [], [], [], [], []
    section = group = subsection = ""
    owner = None
    public_keep = {*CONTACT_FIELDS, "Full name (English)", "Full name (Russian)"}
    for line_number, line in enumerate(markdown.splitlines(), 1):
        found = HEADING.match(line)
        if found:
            marks, title = found.groups()
            if len(marks) <= 2:
                section, group, subsection, owner = title.casefold(), "", "", None
            elif len(marks) == 3:
                group, subsection, owner = title, "", None
                if section in {"employment history", "selected projects"}:
                    prefix, catalog = ("employment", employment) if section == "employment history" else ("project", projects)
                    owner = prefix + "_" + slug(title)
                    if owner in catalog:
                        raise ValueError("В профиле найдены повторяющиеся работодатели или проекты")
                    catalog[owner] = {"name": title}
            else:
                subsection = title.casefold()
            if section != "personal information and contacts":
                match.append(line)
                annotated.append(line + (f" [{owner}]" if owner and len(marks) == 3 else ""))
            continue
        bullet = BULLET.match(line)
        value = bullet[1] if bullet else ""
        if section == "personal information and contacts":
            personal.update({key: value for key, value in mapped([value]).items() if key in public_keep})
            continue
        if PRIVATE.match(line):
            continue
        match.append(line)
        kind = None
        if value:
            if section == "technical skills":
                if "gaps" in group.casefold():
                    constraints.append({"text": value, "source_line": line_number})
                else:
                    kind = "skill"
            elif owner in employment:
                if subsection == "position" and value.startswith("Official title: "):
                    employment[owner]["title"] = value.removeprefix("Official title: ").rstrip(".")
                elif subsection == "employment period" and (period := PERIOD.fullmatch(value)):
                    employment[owner]["period"] = list(period.groups())
                elif subsection in {"responsibilities", "achievements"}:
                    kind = "achievement" if subsection == "achievements" else "responsibility"
            elif owner in projects and not value.startswith(("Domain:", "Technologies:")):
                kind = "project_fact"
            elif section == "education":
                education.append(value.rstrip("."))
            elif section == "languages":
                languages.append(value.rstrip("."))
                kind = "language"
        if kind:
            claim, proficiency, restrictions = public_fact(value)
            constraints.extend({"text": rule, "source_line": line_number} for rule in restrictions)
            if claim:
                label = slug(group) or "general"
                fact_id = f"{kind}_{label}_{digest(value)[:12]}"
                facts[fact_id] = {
                    "kind": kind, "owner": owner, "text": claim, "public_claim": claim, "group": group,
                    "internal_constraints": restrictions, "proficiency": proficiency, "source_line": line_number,
                }
                line = f"- [{fact_id}] {claim}"
                if restrictions:
                    line += " (Internal limit: " + " ".join(restrictions) + ")"
        annotated.append(line)
    months = career_months(employment)
    if months:
        duration = f"{months // 12} years" if months % 12 == 0 else f"{months} months"
        value = f"About {duration} of total cross-role professional experience."
        fact_id = f"career_duration_{digest(value)[:12]}"
        facts[fact_id] = {"kind": "career_duration", "owner": None, "text": value, "public_claim": value,
                          "group": "", "internal_constraints": ["Total across roles only"],
                          "proficiency": "practical", "source_line": None}
        annotated.extend(("", "## Total career duration", f"- [{fact_id}] {value}"))
        for title in dict.fromkeys(job.get("title") for job in employment.values()):
            if not title or not (months := career_months(employment, title)):
                continue
            duration = f"{months // 12} years" if months % 12 == 0 else f"{months} months"
            value = f"About {duration} in the official position of {title}."
            ref = f"role_duration_{digest(value)[:12]}"
            facts[ref] = {"kind": "role_duration", "owner": None, "text": value, "public_claim": value,
                          "group": title, "internal_constraints": ["Exact job title only"],
                          "proficiency": "practical", "source_line": None}
            annotated.append(f"- [{ref}] {value}")
    if personal.get("Location"):
        location = ["", "## Candidate location", personal["Location"]]
        match.extend(location)
        annotated.extend(location)
    return {"personal": personal, "employment": employment, "projects": projects, "facts": facts,
            "education": education, "languages": languages, "constraints": constraints, "match": "\n".join(match),
            "annotated": "\n".join(annotated)}


@dataclass(frozen=True)
class Profile:
    sha256: str
    data: dict

    @property
    def metadata(self):
        return {"profile_id": "professional_profile", "profile_hash": self.sha256,
                "profile_version": self.sha256, "profile_schema_version": SCHEMA_VERSION}


def load_profile(config, *, use_cache=True):
    path = Path(config.professional_profile.path)
    markdown = normalize("NFC", path.read_text(encoding="utf-8-sig")).strip() + "\n"
    if not markdown.strip():
        raise ValueError("Профессиональный профиль пуст")
    sha = hashlib.sha256(markdown.encode()).hexdigest()
    cache = Path(config.data_dir) / "cache" / f"profile-v{PROFILE_CACHE_VERSION}-{sha}.json"
    use_cache = use_cache and config.professional_profile.cache_enabled
    if use_cache and cache.is_file():
        try:
            return Profile(sha, read_json(cache.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            pass
    result = parse(markdown)
    if use_cache:
        write_json(cache, result)
    return Profile(sha, result)


def local_period(period, language):
    start, first, end, last = period
    if language == "ru":
        start, end = MONTHS.get(start, start), MONTHS.get(end, end)
    return f"{start} {first} – {end} {last}"

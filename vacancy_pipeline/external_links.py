"""Stable references to URLs present in the Telegram payload."""

import re
from urllib.parse import quote, unquote_plus, urlsplit, urlunsplit

from .dedup import safe_url
from .util import digest

TRACKING = {"fbclid", "gclid", "yclid", "mc_cid", "mc_eid"}
SECRET = re.compile(
    r"(?:^|[_-])(?:access[_-]?token|refresh[_-]?token|token|api[_-]?key|api[_-]?hash|auth(?:orization)?|"
    r"password|passwd|secret|session(?:id)?|credential|cookie|signature|sig|code|jwt|samlresponse|oauth)(?:$|[_-])",
    re.I,
)
WEB_URL = re.compile(r"(?i)https?://[^\s<>\x22]+")
HH_HOST = re.compile(r"(?:[a-z0-9-]+\.)*(?:hh\.ru|hh\.kz|hh\.uz|hh1\.az|rabota\.by|headhunter\.ge|headhunter\.kg)")


def url_contains_secret(value):
    try:
        parts = urlsplit(value)
        if parts.username is not None or parts.password is not None:
            return True
        for block in (parts.query, parts.fragment):
            decoded = block
            for _ in range(3):
                decoded = unquote_plus(decoded)
                for field in re.split(r"[&;?]", decoded):
                    if "=" in field and SECRET.search(field.split("=", 1)[0]):
                        return True
        return bool(re.search(r"(?i)/(?:token|password|secret|credentials|sessions?)/[^/]+", unquote_plus(parts.path)))
    except (ValueError, UnicodeError):
        return True


def redact_urls(value):
    return WEB_URL.sub(
        lambda match: "[URL скрыт]" if url_contains_secret(match[0]) else match[0], value,
    )


def normalize_url(value):
    if (not isinstance(value, str) or len(value) > 8192 or "[REDACTED]" in value
            or not safe_url(value) or url_contains_secret(value)):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except (UnicodeError, ValueError):
        return None
    if not host or "%" in host or port not in {None, 443 if parts.scheme == "https" else 80}:
        return None
    if not re.fullmatch(r"[a-z0-9.-]+|[a-f0-9:]+",host):
        return None
    query = "&".join(
        item for item in parts.query.split("&")
        if not (key := unquote_plus(item.partition("=")[0]).lower()).startswith("utm_") and key not in TRACKING
    )
    authority = f"[{host}]" if ":" in host else host
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(query, safe="/%:@!?$&'()*+,;=-._~[]")
    fragment = quote(parts.fragment, safe="/%:@!?$&'()*+,;=-._~[]")
    return urlunsplit((parts.scheme, authority, path, query, fragment))


def hh_id(url):
    if not url:
        return None
    parsed = urlsplit(url)
    if HH_HOST.fullmatch(parsed.hostname or ""):
        match = re.fullmatch(r"/(?:vacancy|vacancies)/([0-9]{1,20})/?", parsed.path)
        if match:
            return match[1]
    return None


def resource_id(url):
    normalized = normalize_url(url)
    hh = hh_id(normalized)
    return f"hh:{hh}" if hh else "url:" + digest(normalized or url)


def telegram_post(url):
    if not url:
        return None
    parts = urlsplit(url)
    if parts.hostname in {"t.me", "telegram.me", "www.t.me"}:
        match = re.fullmatch(r"/(?:s/)?(c/[1-9][0-9]*|[a-zA-Z][\w]{2,31})/([1-9][0-9]{0,18})/?", parts.path)
        if match:
            return match[1].casefold(), int(match[2])
    return None


def post_links(post):
    content = post["content"]
    body = content.get("text") or ""
    own = normalize_url(post.get("source_url"))
    links = {}
    own_telegram = telegram_post(own)
    own_private = ("c/" + post["channel_id"], post["message_id"])

    def add(value, **occurrence):
        if not isinstance(value, str) or not value:
            return
        # Telegram recognizes bare domains in MessageEntityUrl.
        if occurrence.get("type") == "MessageEntityUrl" and ":" not in value:
            value = "https://" + value
        normalized = normalize_url(value)
        if normalized and own and normalized.split("#", 1)[0].split("?", 1)[0] == own.split("?", 1)[0]:
            return
        if (telegram := telegram_post(normalized)) and telegram in {own_telegram, own_private}:
            return
        if not value.lower().startswith(("http://", "https://")):
            return
        link_id = "link_" + digest(value)[:24]
        entry = links.setdefault(link_id, {
            "link_id": link_id, "url": redact_urls(value), "occurrences": [],
        })
        if occurrence not in entry["occurrences"]:
            entry["occurrences"].append(occurrence)

    for entity in content.get("entities", []):
        if entity.get("url"):
            add(entity["url"], type=entity["type"], offset_utf16=entity["offset_utf16"],
                length_utf16=entity["length_utf16"], label=redact_urls(entity.get("text") or ""))
    for match in WEB_URL.finditer(body):
        url = match[0].rstrip(".,;:!?)]}”»")
        add(url, type="text", offset_utf16=len(body[:match.start()].encode("utf-16-le")) // 2,
            length_utf16=len(url.encode("utf-16-le")) // 2)
    for row_index, row in enumerate(content.get("buttons", [])):
        for index, button in enumerate(row):
            add(button.get("url"), type="button", row=row_index, column=index,
                label=redact_urls(button.get("text") or ""))
    preview = (content.get("attachment") or {}).get("webpage") or {}
    add(preview.get("url"), type="preview", label=redact_urls(preview.get("title") or ""))
    return list(links.values())

"""Read one selected public broadcast channel with a pre-authorized string session."""
from contextlib import asynccontextmanager
from datetime import timezone
import re
from types import SimpleNamespace

from vacancy_pipeline.telegram_sources import PERSONAL, post_url


def telegram_date(value):
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()

def button_payload(button, inline_urls=True):
    kind = getattr(button, "type", None)
    wrapped = getattr(button, "button", None)
    name = type(kind or wrapped or button).__name__
    ordinary = inline_urls and name in {"KeyboardButtonUrl", "InlineButtonTypeUrl"}
    return {
        "type": name,
        "text": getattr(button, "text", None) or getattr(kind, "text", None) or getattr(wrapped, "text", None),
        "url": getattr(kind or wrapped or button, "url", None) if ordinary else None,
    }


def message_payload(entity, message, *, source, inline_urls=True):
    """Preserve visible text, entity offsets and link/button placement."""
    text = getattr(message, "message", None)
    utf16 = (text or "").encode("utf-16-le")
    entities = []
    for item in getattr(message, "entities", None) or []:
        start, length = item.offset, item.length
        visible = utf16[start * 2:(start + length) * 2].decode("utf-16-le", errors="replace")
        kind = type(item).__name__
        url = getattr(item, "url", None)
        if kind == "MessageEntityUrl":
            url = visible
        elif kind == "MessageEntityEmail":
            url = "mailto:" + visible
        entities.append({
            "type": kind, "offset_utf16": start, "length_utf16": length, "text": visible, "url": url,
            "language": getattr(item, "language", None), "user_id": getattr(item, "user_id", None),
            "document_id": getattr(item, "document_id", None),
        })
    markup = getattr(message, "reply_markup", None)
    buttons = [
        [button_payload(button, inline_urls) for button in row.buttons]
        for row in (getattr(markup, "rows", None) or [])
    ]
    media = getattr(message, "media", None)
    attachment = None
    if media and source.kind not in PERSONAL:
        attachment = {"type": type(media).__name__}
        for name in ("photo", "document", "webpage", "poll"):
            obj = getattr(media, name, None)
            if obj:
                attributes = (
                    "id", "mime_type", "size", "url", "display_url", "title", "description",
                    "site_name", "question",
                )
                values = {key: getattr(obj, key) for key in attributes if getattr(obj, key, None) is not None}
                if "question" in values:
                    values["question"] = getattr(values["question"], "text", str(values["question"]))
                for attribute in getattr(obj, "attributes", []) or []:
                    if filename := getattr(attribute, "file_name", None):
                        values["file_name"] = filename
                attachment[name] = values
    forwarded = getattr(message, "fwd_from", None)
    forward_context = None
    if forwarded:
        peer = getattr(forwarded, "from_id", None)
        forward_context = {
            "channel_id": getattr(peer, "channel_id", None),
            "post_id": getattr(forwarded, "channel_post", None),
            "date": telegram_date(getattr(forwarded, "date", None)),
            "name": getattr(forwarded, "from_name", None) if source.kind not in PERSONAL else None,
        }
        if forward_context["channel_id"] and forward_context["post_id"]:
            forward_context["url"] = post_url(str(forward_context["channel_id"]), forward_context["post_id"])
        elif peer:
            from telethon.utils import get_peer_id
            forward_context["peer_id"] = get_peer_id(peer)
    service = getattr(message, "action", None)
    return {
        "channel_id": source.key, "channel_title": source.title,
        "message_id": int(message.id), "posted_at": telegram_date(message.date),
        "edit_date": telegram_date(getattr(message, "edit_date", None)),
        "source_url": post_url(source.key, message.id, source.username),
        "content": {
            "text": text, "text_available": bool(text and text.strip()), "entities": entities,
            "buttons": buttons, "attachment": attachment,
            "album_id": getattr(message, "grouped_id", None), "forwarded_from": forward_context,
            "service_action": type(service).__name__ if service else None,
        },
    }


@asynccontextmanager
async def session(env):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    value = env["TELEGRAM_STRING_SESSION"]
    if not value.strip():
        raise ValueError("Session required")
    client = TelegramClient(StringSession(value), int(env["TELEGRAM_API_ID"]), env["TELEGRAM_API_HASH"],
                            request_retries=0, connection_retries=0, flood_sleep_threshold=0,
                            receive_updates=False)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise ValueError("Use an authorized session")
        yield client
    finally:
        await client.disconnect()


async def read_channel(env):
    name = env["PORTFOLIO_CHANNEL"]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", name):
        raise ValueError("Public channel name required")
    async with session(env) as client:
        channel = await client.get_entity("@"+name)
        if not getattr(channel, "broadcast", False) or not channel.username:
            raise ValueError("Only public broadcast channels are allowed")
        source = SimpleNamespace(key=str(channel.id), title=channel.title, kind="channel", username=channel.username)
        return [message_payload(channel, msg, source=source) async for msg in client.iter_messages(channel, limit=20)]

"""Source labels and URL formatting only."""
import re

from .dedup import safe_url

LABELS = {"channel": "Канал", "supergroup": "Супергруппа", "group": "Группа",
          "bot": "Бот", "private_chat": "Личная переписка", "unknown": "Неизвестный"}
PERSONAL = {"bot", "private_chat"}
COMMUNITIES = {"channel", "group", "supergroup"}
USER_KEY = re.compile(r"u:([1-9]\d*):([1-9]\d*)")


def post_url(channel_id, message_id, username=None):
    if match := USER_KEY.fullmatch(channel_id):
        return f"tg://user?id={match[2]}"
    if channel_id.startswith("-"):
        return f"tg://openmessage?chat_id={channel_id[1:]}&message_id={message_id}"
    return f"https://t.me/{username or ('c/' + channel_id)}/{message_id}"


def source_link(url):
    if url and re.fullmatch(r"tg://(?:user\?id=[1-9]\d*|openmessage\?chat_id=[1-9]\d*&message_id=[1-9]\d*)", url):
        return url
    return safe_url(url)



def source_actions(kind, status=None):
    if kind in PERSONAL:
        if status in {"deleted", "unavailable"}:
            return ["availability"]
        return ["availability", "unblock" if status == "blocked" else "block"]
    if kind in COMMUNITIES:
        return ["membership"] if status in {"unsubscribed", "already_unsubscribed", "deleted", "unavailable"} else [
            "membership", "unsubscribe"]
    return ["availability"]

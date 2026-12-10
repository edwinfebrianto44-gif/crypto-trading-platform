"""Normalise a raw Bot API update into the fields the bot needs. Unknown shapes are kept, not rejected."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

FORWARD_FIELDS = ("forward_origin", "forward_from", "forward_from_chat", "forward_date")


@dataclass(frozen=True, slots=True)
class IncomingUpdate:
    update_id: int
    kind: str  # "message", "callback_query" or "other"
    from_user_id: int | None
    chat_id: int | None
    chat_type: str | None
    message_id: int | None
    text: str | None
    forwarded: bool = False


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_update(raw: dict[str, Any]) -> IncomingUpdate:
    update_id = raw["update_id"]
    if not isinstance(update_id, int):
        raise ValueError("update_id must be an integer")
    message = raw.get("message")
    if isinstance(message, dict):
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        text = message.get("text")
        return IncomingUpdate(
            update_id=update_id,
            kind="message",
            from_user_id=_int(sender.get("id")),
            chat_id=_int(chat.get("id")),
            chat_type=chat.get("type") if isinstance(chat.get("type"), str) else None,
            message_id=_int(message.get("message_id")),
            text=text if isinstance(text, str) else None,
            forwarded=any(field in message for field in FORWARD_FIELDS),
        )
    callback = raw.get("callback_query")
    if isinstance(callback, dict):
        sender = callback.get("from") or {}
        source = callback.get("message") or {}
        chat = source.get("chat") or {}
        data = callback.get("data")
        return IncomingUpdate(
            update_id=update_id,
            kind="callback_query",
            from_user_id=_int(sender.get("id")),
            chat_id=_int(chat.get("id")),
            chat_type=chat.get("type") if isinstance(chat.get("type"), str) else None,
            message_id=_int(source.get("message_id")),
            text=data if isinstance(data, str) else None,
        )
    return IncomingUpdate(update_id, "other", None, None, None, None, None)

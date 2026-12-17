"""What may leave the process for Gemini (SPEC §B.8 privacy, §B.10).

News: only ``id``, ``title`` and the first 300 characters of ``summary`` of public news items. The payload is
built from this whitelist, so portfolio fields, notes or user IDs that travel in the same mapping are dropped.
Free text (M11): only the user's message itself. On the free tier Google may read prompts to improve its
products (GITHUB_RESEARCH_REPORT §2), so nothing else is ever sent. Error details that are stored or logged
pass ``redact`` first.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from app.llm.schemas import MAX_ERROR_CHARS

NEWS_FIELDS: Final = ("id", "title", "summary")
MAX_TITLE_CHARS: Final = 300
MAX_SUMMARY_CHARS: Final = 300
MAX_SENTENCE_CHARS: Final = 1000
# Shorter withheld strings are not searched for (they would blank ordinary words of an error message).
_MIN_WITHHELD_CHARS = 8


def news_payload(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The request items: ``{id, title, summary[:300]}`` per news item, whitespace collapsed, nothing else."""
    payload: list[dict[str, Any]] = []
    for item in items:
        item_id = item.get("id")
        if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id <= 0:
            raise ValueError("every news item needs a positive integer id")
        payload.append(
            {
                "id": item_id,
                "title": _public_text(item.get("title"), MAX_TITLE_CHARS),
                "summary": _public_text(item.get("summary"), MAX_SUMMARY_CHARS),
            }
        )
    return payload


def sentence_payload(text: str) -> str | None:
    """The chat message as sent (whitespace collapsed), or None when it is empty or longer than 1,000
    characters: a long message is not cut (that could change its meaning) and not sent."""
    message = " ".join(text.split())
    if not message or len(message) > MAX_SENTENCE_CHARS:
        return None
    return message


def redact(text: str, withheld: Iterable[str]) -> str:
    """``text`` with every withheld string (the key, prompt fragments) replaced, whitespace collapsed and cut
    to the ``llm_calls.error`` length."""
    for secret in sorted({w for w in withheld if len(w) >= _MIN_WITHHELD_CHARS}, key=len, reverse=True):
        text = text.replace(secret, "<redacted>")
    return " ".join(text.split())[:MAX_ERROR_CHARS]


def _public_text(value: object, limit: int) -> str:
    if value is None:
        return ""
    # Only text: str() of another object could carry anything into the prompt.
    if not isinstance(value, str):
        raise ValueError("news title and summary must be text")
    return " ".join(value.split())[:limit]

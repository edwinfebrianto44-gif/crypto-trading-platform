"""Daily Fear & Greed index of alternative.me (S6), its publication rule and day-over-day changes (M10).

``https://api.alternative.me/fng/?limit=N`` (``limit=0``: the whole history since 2018-02-01) answers
``{"name", "data": [{"value": "5", "value_classification": "Extreme Fear", "timestamp": "1797292800",
"time_until_update": "81263"}, ...], "metadata": {"error": null}}``: newest first, numbers as strings, each
value stamped 00:00 UTC of its day. Wherever a value is shown, the source is credited ("Alternative.me").

Data-leakage rule (BLUEPRINT §13, SPEC §B.1): the value of day D is used only from D 01:00 UTC on, and only
once it was actually fetched (``fetched_at <= now``). Recorded response (15 Dec 2026, ``?limit=10``):
``tests/unit/data/community/fng_limit10.json``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

SOURCE = "alternative.me"
PUBLISH_DELAY = timedelta(hours=1)  # day D counts as published at D 01:00 UTC
MAX_CLASSIFICATION_CHARS = 50
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DIGITS_RE = re.compile(r"[0-9]{1,12}")


@dataclass(frozen=True, slots=True)
class FearGreed:
    """One ``fear_greed_daily`` row: ``day`` is the UTC date of ``source_ts``."""

    day: date
    value: int
    classification: str
    source_ts: datetime


def parse_fng(body: bytes) -> list[FearGreed]:
    """Entries of an alternative.me response, oldest first, one per UTC day (the newest ``source_ts`` wins).

    Raises ValueError for a body that is not the documented JSON, an API error in ``metadata.error``, or an
    entry with a value outside 0-100, an empty classification or a missing timestamp.
    """
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise ValueError(f"Fear & Greed response is not JSON: {body[:120]!r}") from exc
    if not isinstance(document, dict):
        raise ValueError(f"Fear & Greed response is not an object: {body[:120]!r}")
    metadata = document.get("metadata")
    if isinstance(metadata, dict) and metadata.get("error"):
        raise ValueError(f"alternative.me error: {str(metadata['error'])[:200]}")
    data = document.get("data")
    if not isinstance(data, list):
        raise ValueError("Fear & Greed response without a data list")
    by_day: dict[date, FearGreed] = {}
    for index, entry in enumerate(data):
        item = _entry(index, entry)
        known = by_day.get(item.day)
        if known is None or item.source_ts > known.source_ts:
            by_day[item.day] = item
    return [by_day[day] for day in sorted(by_day)]


def publish_time(day: date) -> datetime:
    """When the value of ``day`` counts as published: ``day`` 01:00 UTC."""
    return datetime.combine(day, time(0, 0), tzinfo=UTC) + PUBLISH_DELAY


def usable(day: date, fetched_at: datetime, now: datetime) -> bool:
    """True when the value of ``day`` may be used at ``now``: fetched by then and published (``day`` 01:00
    UTC). Raises ValueError for naive datetimes.
    """
    _require_aware(fetched_at, "fetched_at")
    _require_aware(now, "now")
    return fetched_at <= now and publish_time(day) <= now


def latest_usable_day(now: datetime) -> date:
    """The newest day whose value counts as published at ``now`` (for ``WHERE day <= :day AND fetched_at <=
    :now``). Raises ValueError for a naive datetime.
    """
    _require_aware(now, "now")
    return (now.astimezone(UTC) - PUBLISH_DELAY).date()


def change(values: Mapping[date, int], day: date, *, days: int) -> int | None:
    """``values[day] - values[day - days]`` (M10: ``days`` 1 and 7); None when either day has no value."""
    if days < 1:
        raise ValueError(f"days must be at least 1, not {days}")
    current, earlier = values.get(day), values.get(day - timedelta(days=days))
    if current is None or earlier is None:
        return None
    return current - earlier


def _entry(index: int, entry: object) -> FearGreed:
    if not isinstance(entry, dict):
        raise ValueError(f"Fear & Greed entry {index} is not an object")
    value = _number(entry.get("value"), f"entry {index} value")
    if value > 100:
        raise ValueError(f"Fear & Greed entry {index} value must be within 0-100, not {value}")
    classification = entry.get("value_classification")
    if not isinstance(classification, str) or not classification.strip():
        raise ValueError(f"Fear & Greed entry {index} without a classification")
    if len(classification.strip()) > MAX_CLASSIFICATION_CHARS:
        raise ValueError(f"Fear & Greed entry {index} classification is too long: {classification[:60]!r}")
    seconds = _number(entry.get("timestamp"), f"entry {index} timestamp")
    try:
        source_ts = _EPOCH + timedelta(seconds=seconds)
    except OverflowError as exc:
        raise ValueError(f"Fear & Greed entry {index} timestamp is out of range: {seconds}") from exc
    return FearGreed(
        day=source_ts.date(), value=value, classification=classification.strip(), source_ts=source_ts
    )


def _number(raw: object, what: str) -> int:
    """A non-negative integer given as JSON number or digit string (the API sends strings)."""
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    if isinstance(raw, str) and _DIGITS_RE.fullmatch(raw.strip()):
        return int(raw.strip())
    raise ValueError(f"Fear & Greed {what} must be a non-negative integer, not {str(raw)[:40]!r}")


def _require_aware(moment: datetime, what: str) -> None:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware, not {moment.isoformat()}")

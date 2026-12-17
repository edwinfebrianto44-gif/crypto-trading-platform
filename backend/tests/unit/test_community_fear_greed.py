"""Fear & Greed parsing (recorded alternative.me response) and the publication rule (S6, M10)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.intel.fear_greed import FearGreed, change, latest_usable_day, parse_fng, publish_time, usable

DATA = Path(__file__).parent / "data" / "community"
WIB = timezone(timedelta(hours=7))


def _body(*entries: dict[str, object], error: object = None) -> bytes:
    return json.dumps(
        {"name": "Fear and Greed Index", "data": list(entries), "metadata": {"error": error}}
    ).encode()


def test_parse_recorded_response() -> None:
    items = parse_fng((DATA / "fng_limit10.json").read_bytes())
    assert len(items) == 10
    assert [item.day for item in items] == [date(2026, 12, 6) + timedelta(days=n) for n in range(10)]
    assert items[-1] == FearGreed(
        day=date(2026, 12, 15),
        value=5,
        classification="Extreme Fear",
        source_ts=datetime(2026, 12, 15, tzinfo=UTC),
    )
    assert items[0].value == 8
    assert [item.value for item in items] == [8, 6, 7, 5, 5, 5, 7, 7, 6, 5]
    assert all(item.source_ts.tzinfo is UTC and item.source_ts.hour == 0 for item in items)


def test_parse_numbers_duplicates_and_whitespace() -> None:
    items = parse_fng(
        _body(
            {"value": 40, "value_classification": " Fear ", "timestamp": 1797292800},
            {"value": "41", "value_classification": "Fear", "timestamp": "1797292860"},  # same day, newer
            {"value": "100", "value_classification": "Extreme Greed", "timestamp": "1797206400"},
        )
    )
    assert [(item.day, item.value, item.classification) for item in items] == [
        (date(2026, 12, 14), 100, "Extreme Greed"),
        (date(2026, 12, 15), 41, "Fear"),
    ]
    assert parse_fng(_body()) == []


@pytest.mark.parametrize(
    "body",
    [
        b"<html>rate limited</html>",
        b"[]",
        b'{"data": {}}',
        _body(error="Too many requests"),
        _body({"value": "101", "value_classification": "Greed", "timestamp": "1797292800"}),
        _body({"value": "-1", "value_classification": "Fear", "timestamp": "1797292800"}),
        _body({"value": "5.5", "value_classification": "Fear", "timestamp": "1797292800"}),
        _body({"value": True, "value_classification": "Fear", "timestamp": "1797292800"}),
        _body({"value": "5", "value_classification": " ", "timestamp": "1797292800"}),
        _body({"value": "5", "value_classification": "Fear"}),
        _body({"value": "5", "value_classification": "Fear", "timestamp": "999999999999"}),
        _body("not an object"),  # type: ignore[arg-type]
    ],
)
def test_parse_rejects_bad_bodies(body: bytes) -> None:
    with pytest.raises(ValueError, match=r"Fear & Greed|alternative\.me error"):
        parse_fng(body)


def test_usable_only_after_publication_and_fetch() -> None:
    day = date(2026, 12, 15)
    fetched = datetime(2026, 12, 15, 0, 10, tzinfo=UTC)
    assert publish_time(day) == datetime(2026, 12, 15, 1, 0, tzinfo=UTC)
    assert usable(day, fetched, datetime(2026, 12, 15, 0, 59, 59, tzinfo=UTC)) is False
    assert usable(day, fetched, datetime(2026, 12, 15, 1, 0, tzinfo=UTC)) is True
    assert usable(day, fetched, datetime(2026, 12, 15, 8, 0, tzinfo=WIB)) is True  # 01:00 UTC
    assert usable(day, fetched, datetime(2026, 12, 15, 7, 59, tzinfo=WIB)) is False
    late_fetch = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)
    assert usable(day, late_fetch, datetime(2026, 12, 15, 2, 0, tzinfo=UTC)) is False  # not fetched yet
    assert usable(day, late_fetch, late_fetch) is True
    assert usable(date(2026, 12, 16), fetched, datetime(2026, 12, 15, 23, 0, tzinfo=UTC)) is False
    with pytest.raises(ValueError, match="fetched_at must be timezone-aware"):
        usable(day, fetched.replace(tzinfo=None), datetime(2026, 12, 15, 2, 0, tzinfo=UTC))
    with pytest.raises(ValueError, match="now must be timezone-aware"):
        usable(day, fetched, datetime(2026, 12, 15, 2, 0))


def test_latest_usable_day_and_change() -> None:
    assert latest_usable_day(datetime(2026, 12, 15, 0, 59, tzinfo=UTC)) == date(2026, 12, 14)
    assert latest_usable_day(datetime(2026, 12, 15, 1, 0, tzinfo=UTC)) == date(2026, 12, 15)
    assert latest_usable_day(datetime(2026, 12, 15, 7, 30, tzinfo=WIB)) == date(2026, 12, 14)
    items = parse_fng((DATA / "fng_limit10.json").read_bytes())
    values = {item.day: item.value for item in items}
    today = date(2026, 12, 15)
    assert change(values, today, days=1) == 5 - 6
    assert change(values, today, days=7) == 5 - 7  # 8 Dec: 7
    assert change(values, today, days=10) is None
    with pytest.raises(ValueError, match="days must be at least 1"):
        change(values, today, days=0)

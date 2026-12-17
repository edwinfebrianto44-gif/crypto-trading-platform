"""GDELT DOC 2.0 URL, ArtList parsing and request pacing (app/intel/gdelt.py)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.clock import FakeClock
from app.intel.feeds import RawItem
from app.intel.gdelt import GDELT_DOC_URL, GdeltPacer, gdelt_url, parse_gdelt
from app.intel.normalize import parse_published
from app.schemas.feeds import GdeltQuery

DATA = Path(__file__).parent / "data" / "intel"
CRYPTO = "(bitcoin OR ethereum OR crypto OR cryptocurrency OR stablecoin OR tether)"


def test_url_has_artlist_parameters_and_encoded_query() -> None:
    url = gdelt_url(GDELT_DOC_URL, GdeltQuery(code="gdelt_crypto", query=CRYPTO, enabled=True))
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == GDELT_DOC_URL
    assert " " not in url
    assert "+" not in url
    assert "query=%28bitcoin%20OR%20ethereum%20OR%20crypto" in url
    assert parse_qs(parts.query) == {
        "query": [CRYPTO],
        "mode": ["ArtList"],
        "format": ["json"],
        "maxrecords": ["75"],
        "timespan": ["20min"],
        "sort": ["DateDesc"],
    }


def test_url_uses_query_settings_and_keeps_existing_query_string() -> None:
    q = GdeltQuery(
        code="gdelt_indonesia",
        query='(kripto OR "aset kripto") sourcelang:indonesian',
        timespan="1h",
        max_records=10,
        enabled=False,
    )
    url = gdelt_url("https://example.test/doc?key=1", q)
    parsed = parse_qs(urlsplit(url).query)
    assert url.startswith("https://example.test/doc?key=1&query=")
    assert parsed["query"] == ['(kripto OR "aset kripto") sourcelang:indonesian']
    assert parsed["maxrecords"] == ["10"]
    assert parsed["timespan"] == ["1h"]


def test_parse_artlist_fixture() -> None:
    items = parse_gdelt((DATA / "gdelt_artlist.json").read_bytes(), source_code="gdelt_crypto")
    assert [item.owner_group for item in items] == [
        "coindesk.com",
        "finance.yahoo.com",
        "cnbcindonesia.com",  # "www." removed, lower case
        "cryptonews.example.org",  # no domain field: taken from the URL
        "theguardian.com",
    ]
    assert items[0] == RawItem(
        source_code="gdelt_crypto",
        title="Bitcoin Slips Below $90K as ETF Outflows Grow",
        url="https://www.coindesk.com/markets/2026/12/17/bitcoin-slips-below-90k-as-etf-outflows-grow",
        summary="",
        published_raw="20261217T013000Z",
        owner_group="coindesk.com",
    )
    assert items[1].title == "Tether mints another 1 billion USDT & moves it to exchanges"
    assert items[-1].published_raw is None  # no seendate


def test_seendate_is_readable_by_parse_published() -> None:
    items = parse_gdelt((DATA / "gdelt_artlist.json").read_bytes(), source_code="gdelt_crypto")
    assert parse_published(items[0].published_raw) == datetime(2026, 12, 17, 1, 30, tzinfo=UTC)
    assert parse_published(items[1].published_raw) == datetime(2026, 12, 17, 1, 28, 45, tzinfo=UTC)


def test_max_items() -> None:
    body = (DATA / "gdelt_artlist.json").read_bytes()
    assert len(parse_gdelt(body, source_code="gdelt_crypto", max_items=2)) == 2


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b"",
        b"   \n",
        b'{"articles": []}',
        b'{"articles": null}',
        b'{"articles": {"url": "https://a.example/x"}}',
        b"[]",
        b'{"articles": [',  # cut off
        b"<!doctype html><html><body>Service unavailable</body></html>",
        b"Invalid query: the phrase is too short.",
        b"\xff\xfe\x00garbage",
        b"{" * 100_000,  # nesting bomb
    ],
)
def test_bodies_without_articles_give_no_items(body: bytes) -> None:
    assert parse_gdelt(body, source_code="gdelt_crypto") == []


def test_recorded_rate_limit_notice_gives_no_items() -> None:
    body = (DATA / "gdelt_429.txt").read_bytes()
    assert body.startswith(b"Please limit requests to one every 5 seconds")
    assert parse_gdelt(body, source_code="gdelt_crypto") == []


def test_control_characters_are_removed_from_titles() -> None:
    body = (
        b'{"articles": [{"url": "https://a.example/x", "title": "Bitcoin\tjumps\x01\\u0000 again",'
        b' "domain": "a.example"}, {"url": "https://a.example/\\u0000y", "title": "NUL in URL"}]}'
    )
    items = parse_gdelt(body, source_code="gdelt_crypto")
    assert [(item.title, item.owner_group) for item in items] == [("Bitcoin jumps again", "a.example")]


async def test_pacer_spaces_two_calls_by_the_minimum_gap() -> None:
    clock = FakeClock()
    pacer = GdeltPacer(min_gap_s=6.0, clock=clock)
    await pacer.wait()
    first = clock.monotonic()
    await pacer.wait()
    second = clock.monotonic()
    assert second - first >= 6.0
    assert clock.sleeps == [6.0]


async def test_pacer_sleeps_only_the_rest_of_the_gap() -> None:
    clock = FakeClock()
    pacer = GdeltPacer(min_gap_s=6.0, clock=clock)
    await pacer.wait()
    clock.advance(2.5)
    await pacer.wait()
    assert clock.sleeps == [3.5]
    clock.advance(10.0)
    await pacer.wait()  # the gap has already passed
    assert clock.sleeps == [3.5]


async def test_pacer_serves_concurrent_callers_one_after_the_other() -> None:
    clock = FakeClock()
    pacer = GdeltPacer(min_gap_s=6.0, clock=clock)
    starts: list[float] = []

    async def call() -> None:
        await pacer.wait()
        starts.append(clock.monotonic())

    await asyncio.gather(call(), call(), call())
    assert starts == [0.0, 6.0, 12.0]


def test_pacer_rejects_a_negative_gap() -> None:
    with pytest.raises(ValueError, match="min_gap_s"):
        GdeltPacer(min_gap_s=-1.0, clock=FakeClock())

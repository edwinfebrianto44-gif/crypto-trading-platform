"""Order book parsing, validation, spread/depth metrics, depth snapshot sizing, REST depth and book stream."""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

import httpx
import pytest

from app.connectors.binance import stream as stream_module
from app.connectors.binance.rest import DEPTH_MAX_LIMIT, depth_weight
from app.connectors.binance.stream import BookStream, book_stream_names
from app.core.clock import FakeClock
from app.market.books import LatestBooks, next_depth_limit
from app.market.orderbook import BookValidationError, OrderBook, book_metrics, parse_depth
from app.services.ingestor import _until_next_tick
from tests.unit.test_binance_connectors import FAST_BACKOFF, FakeServer, ScriptedWs, make_rest

# btcusdt@depth20@1000ms (captured 2026-12-08), first levels only.
WS_DEPTH = {
    "lastUpdateId": 104887265554,
    "bids": [["47842.68000000", "3.89466000"], ["47842.00000000", "0.50000000"]],
    "asks": [["47842.69000000", "0.26968000"], ["47843.10000000", "1.00000000"]],
}


def ladder(mid: float, step_pct: float, levels: int, qty: float = 1.0) -> dict[str, Any]:
    """Synthetic book with ``levels`` levels per side spaced ``step_pct`` percent apart."""
    bids = [[f"{mid * (1 - step_pct / 100 * (i + 0.5)):.8f}", f"{qty}"] for i in range(levels)]
    asks = [[f"{mid * (1 + step_pct / 100 * (i + 0.5)):.8f}", f"{qty}"] for i in range(levels)]
    return {"lastUpdateId": 1, "bids": bids, "asks": asks}


def test_parse_real_payload_and_metrics() -> None:
    book = parse_depth("BTCUSDT", WS_DEPTH)
    assert book.bids[0] == (47842.68, 3.89466)
    assert book.last_update_id == 104887265554
    metrics = book_metrics(book, requested_levels=20)
    assert metrics.mid == pytest.approx(47842.685)
    assert metrics.spread_bps == pytest.approx(0.01 / 47842.685 * 10_000)
    assert metrics.bid_notional == pytest.approx(47842.68 * 3.89466 + 47842.0 * 0.5)
    assert metrics.bid_levels == metrics.ask_levels == 2
    # Two levels were returned although 20 were requested: that is the whole book, so the bands are known.
    assert metrics.covers_all_bands
    assert metrics.bid_depth_1pct == pytest.approx(metrics.bid_notional)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        ({**WS_DEPTH, "bids": [["47843", "1"]], "asks": [["47842", "1"]]}, "crossed book"),
        ({**WS_DEPTH, "bids": [["1", "1"], ["2", "1"]]}, "bids not strictly descending"),
        ({**WS_DEPTH, "asks": [["47850", "1"], ["47849", "1"]]}, "asks not strictly ascending"),
        ({**WS_DEPTH, "bids": [["47842", "-1"]]}, "non-positive or non-finite bid"),
        ({**WS_DEPTH, "asks": [["nan", "1"]]}, "non-positive or non-finite ask"),
        ({**WS_DEPTH, "bids": []}, "empty side"),
        ({**WS_DEPTH, "bids": [["47842"]]}, "malformed bids level"),
        ({**WS_DEPTH, "asks": [["x", "1"]]}, "not a number"),
        ({"bids": [], "asks": []}, "missing lastUpdateId"),
        ([], "not an object"),
    ],
)
def test_invalid_books_are_rejected(data: Any, problem: str) -> None:
    with pytest.raises(BookValidationError, match=problem):
        parse_depth("BTCUSDT", data)


def test_depth_band_is_none_when_a_truncated_snapshot_stops_inside_it() -> None:
    # 100 levels 0.01% apart reach about 1% from mid: the 1% band is covered, the 2% band is not.
    book = parse_depth("X", ladder(100.0, 0.01, 100))
    metrics = book_metrics(book, requested_levels=100)
    assert metrics.bid_reach_pct == pytest.approx(0.995)
    assert metrics.bid_depth_1pct is None  # last level at -0.995%: the band edge (-1%) is not reached
    wide = book_metrics(parse_depth("X", ladder(100.0, 0.02, 100)), requested_levels=100)
    assert wide.bid_depth_1pct is not None
    assert wide.bid_depth_2pct is None
    expected_1pct = math.fsum(
        float(p) * float(q) for p, q in ladder(100.0, 0.02, 100)["bids"] if float(p) >= 99.0
    )
    assert wide.bid_depth_1pct == pytest.approx(expected_1pct)
    assert not wide.covers_all_bands


def test_next_depth_limit_uses_the_smaller_snapshot_when_it_reaches_two_percent() -> None:
    deep_and_tight = parse_depth("BTCUSDT", ladder(100.0, 0.001, 5000))  # 1000 levels reach only 1%
    assert next_depth_limit(deep_and_tight) == 5000
    thin = parse_depth("XRPUSDT", ladder(1.0, 0.01, 5000))  # 1000 levels reach 10%
    assert next_depth_limit(thin) == 1000
    whole_side = parse_depth("NEW", ladder(1.0, 0.0001, 300))  # fewer levels than any limit
    assert next_depth_limit(whole_side) == 1000


def test_latest_books_keeps_only_fresh_books(clock: FakeClock) -> None:
    books = LatestBooks(clock, max_age_s=10)
    books.update(parse_depth("BTCUSDT", WS_DEPTH))
    clock.advance(5)
    books.update(parse_depth("ETHUSDT", ladder(1455.0, 0.01, 20)))
    assert {b.book.symbol for b in books.fresh()} == {"BTCUSDT", "ETHUSDT"}
    clock.advance(6)
    assert [b.book.symbol for b in books.fresh()] == ["ETHUSDT"]


def test_sample_ticks_align_to_the_wall_clock() -> None:
    assert _until_next_tick(1_000_000.0, 30) == pytest.approx(20.0)  # 1_000_000 % 30 == 10
    assert _until_next_tick(990.0, 30) == pytest.approx(30.0)


# --- REST depth ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limit", "weight"), [(1, 5), (100, 5), (101, 25), (1000, 50), (1001, 250), (5000, 250)]
)
def test_depth_weight_tiers(limit: int, weight: int) -> None:
    assert depth_weight(limit) == weight


async def test_rest_depth_spends_tier_weight_and_parses(clock: FakeClock) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=WS_DEPTH)

    client, http, bucket = make_rest(handler, clock)
    async with http:
        book = await client.depth("BTCUSDT", limit=1000)
        with pytest.raises(ValueError, match="depth limit"):
            await client.depth("BTCUSDT", limit=DEPTH_MAX_LIMIT + 1)
    assert isinstance(book, OrderBook)
    assert seen[0].url.path == "/api/v3/depth"
    assert dict(seen[0].url.params) == {"symbol": "BTCUSDT", "limit": "1000"}
    assert await bucket.try_acquire(51) > 0  # 50 of 100 tokens were spent
    assert await bucket.try_acquire(50) == 0


async def test_rest_depth_rejects_a_crossed_book(clock: FakeClock) -> None:
    crossed = {**WS_DEPTH, "bids": [["47900", "1"]]}
    client, http, _ = make_rest(lambda _r: httpx.Response(200, json=crossed), clock)
    async with http:
        with pytest.raises(BookValidationError, match="crossed"):
            await client.depth("BTCUSDT", limit=100)


# --- book stream ---------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_module, "_RECV_POLL_S", 0.02)


def book_message(stream: str, data: dict[str, Any] = WS_DEPTH) -> str:
    return json.dumps({"stream": stream, "data": data})


async def test_book_stream_takes_the_symbol_from_the_stream_name() -> None:
    names = book_stream_names(["BTCUSDT", "XRPUSDT"])
    assert names == ["btcusdt@depth20@1000ms", "xrpusdt@depth20@1000ms"]
    server = FakeServer(
        [
            ScriptedWs(
                [
                    book_message("btcusdt@depth20@1000ms"),
                    book_message("ethusdt@depth20@1000ms"),  # not subscribed: invalid
                    book_message("xrpusdt@depth20@1000ms", {**WS_DEPTH, "bids": []}),  # empty side: invalid
                    book_message("xrpusdt@depth20@1000ms", ladder(0.8, 0.01, 20)),
                ],
                then="silent",
            )
        ]
    )
    stream = BookStream(
        ws_base="wss://x", symbols=["BTCUSDT", "XRPUSDT"], connect=server.connect, backoff=FAST_BACKOFF
    )
    books: list[OrderBook] = []
    stop = asyncio.Event()

    async def on_book(book: OrderBook) -> None:
        books.append(book)
        if len(books) == 2:
            stop.set()

    await asyncio.wait_for(stream.run(stop, on_book), timeout=5)
    assert [b.symbol for b in books] == ["BTCUSDT", "XRPUSDT"]
    assert stream.invalid_messages == 2
    assert server.urls == ["wss://x/stream?streams=btcusdt@depth20@1000ms/xrpusdt@depth20@1000ms"]

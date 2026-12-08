"""Indodax OHLC client against a fake HTTP server that behaves like the real endpoint."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.connectors.indodax.rest import (
    INDODAX_TIMEFRAMES,
    PAGE_BARS,
    IndodaxRequestError,
    IndodaxRestClient,
    parse_bar,
)
from app.core.clock import FakeClock
from app.core.resilience.backoff import TransientError
from app.core.resilience.circuit_breaker import CircuitBreaker, InMemoryCircuitStore
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.market.candles import CandleValidationError
from app.market.timeframes import Timeframe, floor_open_time

# GET /tradingview/history_v2?symbol=BTCIDR&tf=1 (captured 2026-12-08)
BAR = {"Time": 1796731860, "Open": 880793000, "High": 881795000, "Low": 880738000, "Close": 881795000,
       "Volume": "0.12017661"}  # fmt: skip
NOW = datetime(2026, 12, 8, 12, 30, 20, tzinfo=UTC)
CODES = {"1": 60, "5": 300, "15": 900, "60": 3600, "240": 14400, "1D": 86400}


# Time span one real response covers (measured 2026-12-08); a longer range returns only its newest part.
SPAN_S = {
    "1": 9 * 86400,
    "5": 9 * 86400,
    "15": 9 * 86400,
    "60": 27 * 86400,
    "240": 552 * 86400,
    "1D": 3650 * 86400,
}


class FakeIndodax:
    """Bars for every period from the listing time to now, including the open bar; empty periods have
    zero volume. Like the real endpoint, the bar containing ``from`` is included and a range longer than
    the per-response span returns only its newest part."""

    def __init__(self, clock: FakeClock, *, listed_at_s: int = 0) -> None:
        self.clock = clock
        self.listed_at_s = listed_at_s
        self.requests: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.requests.append(params)
        if params["tf"] not in CODES:
            return httpx.Response(400, text="invalid TimeFrame")
        step = CODES[params["tf"]]
        start, end = int(params["from"]), int(params["to"])
        if start > end:
            return httpx.Response(400, text="from is greater than to")
        now = int(self.clock.time())
        t = max(start, self.listed_at_s) // step * step
        bars: list[dict[str, Any]] = []
        while t <= min(end, now):
            volume = "0.00000000" if (t // step) % 3 == 0 else "0.5"
            bars.append({"Time": t, "Open": 100, "High": 101, "Low": 99, "Close": 100.5, "Volume": volume})
            t += step
        newest = min(end, now)
        return httpx.Response(200, json=[b for b in bars if b["Time"] > newest - SPAN_S[params["tf"]]])


def make_client(handler: Any, clock: FakeClock) -> tuple[IndodaxRestClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = IndodaxRestClient(
        http,
        base_url="https://indodax.test",
        bucket=TokenBucket("i", InMemoryBucketStore(), TokenBucketConfig(1000, 100), clock=clock),
        breaker=CircuitBreaker("indodax.rest", InMemoryCircuitStore(), clock=clock),
        clock=clock,
    )
    return client, http


def test_parse_real_bar_leaves_unreported_fields_empty() -> None:
    candle = parse_bar("BTCIDR", Timeframe.M1, BAR)
    assert candle.open_time == 1796731860000
    assert candle.close_time == 1796731919999
    assert (candle.open, candle.close, candle.volume) == (880793000.0, 881795000.0, 0.12017661)
    assert (candle.quote_volume, candle.trades, candle.taker_buy_base, candle.taker_buy_quote) == (None,) * 4
    with pytest.raises(CandleValidationError, match="high below"):
        parse_bar("BTCIDR", Timeframe.M1, {**BAR, "High": 1})
    with pytest.raises(CandleValidationError, match="malformed"):
        parse_bar("BTCIDR", Timeframe.M1, {"Time": 1})


def test_weekly_bars_are_not_supported() -> None:
    assert Timeframe.W1 not in INDODAX_TIMEFRAMES
    assert INDODAX_TIMEFRAMES[0] is Timeframe.M1


async def test_klines_return_closed_candles_in_range_without_the_open_bar() -> None:
    clock = FakeClock(NOW)
    server = FakeIndodax(clock)
    client, http = make_client(server, clock)
    now_ms = int(clock.time() * 1000)
    last_closed = floor_open_time(now_ms, Timeframe.M1) - 60_000
    async with http:
        candles = await client.klines(
            "BTCIDR", Timeframe.M1, start_ms=last_closed - 9 * 60_000 + 1, end_ms=now_ms
        )
        with pytest.raises(ValueError, match="1w"):
            await client.klines("BTCIDR", Timeframe.W1, start_ms=0, end_ms=now_ms)
    # start_ms is not aligned: the bar containing it starts before it and is excluded.
    assert [c.open_time for c in candles] == list(range(last_closed - 8 * 60_000, last_closed + 1, 60_000))
    assert server.requests[0]["tf"] == "1"
    assert int(server.requests[0]["to"]) == (last_closed + 59_999) // 1000


async def test_klines_skip_windows_before_the_listing_and_page_large_ranges() -> None:
    clock = FakeClock(NOW)
    listed = int(clock.time()) - 2 * PAGE_BARS * 60 - 30 * 60  # listed two pages and 30 minutes ago
    server = FakeIndodax(clock, listed_at_s=listed // 60 * 60)
    client, http = make_client(server, clock)
    now_ms = int(clock.time() * 1000)
    async with http:
        first = await client.klines(
            "BTCIDR", Timeframe.M1, start_ms=now_ms - 10 * PAGE_BARS * 60_000, end_ms=now_ms
        )
    assert first[0].open_time == listed // 60 * 60 * 1000
    assert len(first) <= PAGE_BARS
    # Seven empty windows before the listing, then the window holding the first bars.
    assert len(server.requests) == 8


@pytest.mark.parametrize("timeframe", list(INDODAX_TIMEFRAMES))
async def test_windows_fit_the_span_one_response_covers(timeframe: Timeframe) -> None:
    """Regression: 15m windows of 5000 bars (52 days) got only the newest 9 days back, leaving holes."""
    clock = FakeClock(NOW)
    client, http = make_client(FakeIndodax(clock), clock)
    now_ms = int(clock.time() * 1000)
    duration = timeframe.duration_ms
    first = floor_open_time(now_ms - 60 * 86_400_000, timeframe) + duration
    last_closed = floor_open_time(now_ms, timeframe) - duration
    stored: list[int] = []
    start = first
    async with http:
        while batch := await client.klines("BTCIDR", timeframe, start_ms=start, end_ms=now_ms):
            stored += [c.open_time for c in batch]
            start = batch[-1].open_time + duration
    assert stored == list(range(first, last_closed + 1, duration))


async def test_from_is_clamped_to_the_api_minimum() -> None:
    clock = FakeClock(NOW)
    server = FakeIndodax(clock, listed_at_s=int(clock.time()) - 86_400 * 3)
    client, http = make_client(server, clock)
    async with http:
        await client.klines("BTCIDR", Timeframe.D1, start_ms=0, end_ms=int(clock.time() * 1000))
    assert int(server.requests[0]["from"]) == 946_684_800


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(429), TransientError),
        (httpx.Response(403, text="Request blocked"), TransientError),
        (httpx.Response(502), TransientError),
        (httpx.Response(200, text="<html>"), TransientError),
        (httpx.Response(200, json={"error": "x"}), TransientError),
        (httpx.Response(400, text="invalid TimeFrame"), IndodaxRequestError),
    ],
)
async def test_http_failures_are_classified(response: httpx.Response, error: type[Exception]) -> None:
    clock = FakeClock(NOW)
    client, http = make_client(lambda _r: response, clock)
    async with http:
        with pytest.raises(error):
            await client.klines("BTCIDR", Timeframe.M1, start_ms=0, end_ms=int(clock.time() * 1000))


async def test_invalid_bars_are_skipped() -> None:
    clock = FakeClock(NOW)
    t = floor_open_time(int(clock.time() * 1000), Timeframe.M1) // 1000 - 120
    bars = [{**BAR, "Time": t, "High": 1}, {**BAR, "Time": t + 60, "High": 881795000}]
    client, http = make_client(lambda _r: httpx.Response(200, json=bars), clock)
    async with http:
        candles = await client.klines("BTCIDR", Timeframe.M1, start_ms=t * 1000, end_ms=(t + 60) * 1000)
    assert [c.open_time for c in candles] == [(t + 60) * 1000]
    assert client.invalid_rows == 1

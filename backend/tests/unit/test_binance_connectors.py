"""Binance REST client (HTTP mock) and kline stream (scripted fake WebSocket)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from app.connectors.binance import stream as stream_module
from app.connectors.binance.rest import (
    KLINES_WEIGHT,
    BinanceRequestError,
    BinanceRestClient,
    is_binance_failure,
)
from app.connectors.binance.stream import KlineStream, stream_names
from app.core.clock import FakeClock
from app.core.resilience.backoff import BackoffPolicy, TransientError
from app.core.resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitOpenError,
    InMemoryCircuitStore,
)
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.market.candles import Candle
from app.market.timeframes import Timeframe
from tests.unit.test_market_candles import REST_ROW, WS_DATA

# --- REST ---------------------------------------------------------------------------------------------


def make_rest(
    handler: Any, clock: FakeClock, *, threshold: int = 3
) -> tuple[BinanceRestClient, httpx.AsyncClient, TokenBucket]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    bucket = TokenBucket(
        "w", InMemoryBucketStore(), TokenBucketConfig(capacity=100, refill_per_s=1), clock=clock
    )
    breaker = CircuitBreaker(
        "binance.rest",
        InMemoryCircuitStore(),
        config=CircuitBreakerConfig(failure_threshold=threshold),
        clock=clock,
        is_failure=is_binance_failure,
    )
    return (
        BinanceRestClient(http, base_url="https://example.test", weight_bucket=bucket, breaker=breaker),
        http,
        bucket,
    )


async def test_klines_success_parses_rows_and_spends_weight(clock: FakeClock) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[REST_ROW], headers={"x-mbx-used-weight-1m": "2"})

    client, http, bucket = make_rest(handler, clock)
    async with http:
        candles = await client.klines("BTCUSDT", Timeframe.W1, start_ms=0, end_ms=REST_ROW[0])  # type: ignore[arg-type]
    assert [c.open_time for c in candles] == [REST_ROW[0]]
    params = dict(seen[0].url.params)
    assert params["interval"] == "1w"
    assert params["limit"] == "1000"
    assert await bucket.try_acquire(100) > 0  # two weight units were spent
    assert await bucket.try_acquire(100 - KLINES_WEIGHT) == 0


async def test_invalid_rows_are_skipped_not_fatal(clock: FakeClock) -> None:
    broken = [*REST_ROW]
    broken[2] = "1.0"  # high below low
    client, http, _ = make_rest(lambda _r: httpx.Response(200, json=[broken, REST_ROW]), clock)
    async with http:
        candles = await client.klines("BTCUSDT", Timeframe.W1, start_ms=0, end_ms=REST_ROW[0])  # type: ignore[arg-type]
    assert len(candles) == 1
    assert client.invalid_rows == 1


@pytest.mark.parametrize(("status", "retry_after"), [(429, "7"), (418, "120"), (503, None)])
async def test_rate_limits_and_server_errors_are_transient(
    clock: FakeClock, status: int, retry_after: str | None
) -> None:
    headers = {"retry-after": retry_after} if retry_after else {}
    client, http, _ = make_rest(lambda _r: httpx.Response(status, headers=headers), clock)
    async with http:
        with pytest.raises(TransientError) as excinfo:
            await client.klines("BTCUSDT", Timeframe.M1, start_ms=0, end_ms=1)
    assert excinfo.value.retry_after_s == (float(retry_after) if retry_after else None)


async def test_repeated_failures_open_the_circuit_but_bad_requests_do_not(clock: FakeClock) -> None:
    client, http, _ = make_rest(
        lambda _r: httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."}), clock
    )
    async with http:
        for _ in range(5):
            with pytest.raises(BinanceRequestError):
                await client.klines("NOPE", Timeframe.M1, start_ms=0, end_ms=1)

    client, http, _ = make_rest(lambda _r: httpx.Response(502), clock, threshold=3)
    async with http:
        for _ in range(3):
            with pytest.raises(TransientError):
                await client.klines("BTCUSDT", Timeframe.M1, start_ms=0, end_ms=1)
        with pytest.raises(CircuitOpenError):
            await client.klines("BTCUSDT", Timeframe.M1, start_ms=0, end_ms=1)


async def test_network_errors_are_transient(clock: FakeClock) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client, http, _ = make_rest(handler, clock)
    async with http:
        with pytest.raises(TransientError, match="ConnectError"):
            await client.klines("BTCUSDT", Timeframe.M1, start_ms=0, end_ms=1)


# --- WebSocket stream ---------------------------------------------------------------------------------


def kline_message(open_time: int, *, closed: bool = True) -> str:
    k = {**WS_DATA["k"], "t": open_time, "T": open_time + 59_999, "x": closed}  # type: ignore[dict-item]
    return json.dumps({"stream": "btcusdt@kline_1m", "data": {**WS_DATA, "k": k}})


class ScriptedWs:
    """Returns scripted messages, then either raises (connection lost) or goes silent."""

    def __init__(self, messages: list[str], *, then: str = "error") -> None:
        self.messages = list(messages)
        self.then = then

    async def recv(self) -> str:
        if self.messages:
            return self.messages.pop(0)
        if self.then == "error":
            raise OSError("connection reset by peer")
        await asyncio.Event().wait()  # silent forever
        raise AssertionError("unreachable")


class FakeServer:
    def __init__(self, sessions: list[ScriptedWs]) -> None:
        self.sessions = sessions
        self.urls: list[str] = []

    @asynccontextmanager
    async def connect(self, url: str) -> AsyncIterator[ScriptedWs]:
        self.urls.append(url)
        if not self.sessions:
            await asyncio.Event().wait()
        yield self.sessions.pop(0)


async def run_stream(
    stream: KlineStream, *, until: Any, timeout: float = 5.0
) -> tuple[list[Candle], list[tuple[bool, str | None]]]:
    stop = asyncio.Event()
    candles: list[Candle] = []
    statuses: list[tuple[bool, str | None]] = []

    async def on_candle(candle: Candle) -> None:
        candles.append(candle)

    async def on_status(connected: bool, reason: str | None) -> None:
        statuses.append((connected, reason))
        if until(candles, statuses):
            stop.set()

    task = asyncio.create_task(stream.run(stop, on_candle, on_status=on_status))
    await asyncio.wait_for(stop.wait(), timeout=timeout)
    await asyncio.wait_for(task, timeout=5)
    return candles, statuses


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_module, "_RECV_POLL_S", 0.02)


FAST_BACKOFF = BackoffPolicy(base_s=0.01, cap_s=0.02, max_attempts=1000)


def test_stream_url_contains_every_symbol_and_timeframe() -> None:
    names = stream_names(["BTCUSDT", "ETHUSDT"], [Timeframe.M1, Timeframe.W1])
    assert names == ["btcusdt@kline_1m", "btcusdt@kline_1w", "ethusdt@kline_1m", "ethusdt@kline_1w"]
    stream = KlineStream(ws_base="wss://example.test/", streams=names)
    assert stream.url == "wss://example.test/stream?streams=" + "/".join(names)
    with pytest.raises(ValueError, match="1024"):
        KlineStream(ws_base="wss://x", streams=["s"] * 1025)


async def test_forwards_closed_candles_only_and_reconnects_after_errors() -> None:
    t0 = 1796719980000
    server = FakeServer(
        [
            ScriptedWs(
                [kline_message(t0, closed=False), kline_message(t0), "not json", '{"result":null,"id":1}']
            ),
            ScriptedWs([kline_message(t0 + 60_000)]),
        ]
    )
    stream = KlineStream(
        ws_base="wss://x", streams=["btcusdt@kline_1m"], connect=server.connect, backoff=FAST_BACKOFF
    )
    candles, statuses = await run_stream(
        stream, until=lambda _c, s: sum(1 for connected, _ in s if not connected) >= 2
    )
    assert [c.open_time for c in candles] == [t0, t0 + 60_000]
    assert stream.invalid_messages == 1  # "not json"; the subscription ack is not counted
    assert statuses[0] == (True, None)
    assert statuses[1][0] is False
    assert "connection reset" in (statuses[1][1] or "")


async def test_server_shutdown_triggers_immediate_reconnect() -> None:
    shutdown = json.dumps({"stream": "!serverShutdown", "data": {"e": "serverShutdown", "E": 1, "T": 2}})
    server = FakeServer([ScriptedWs([shutdown]), ScriptedWs([], then="silent")])
    stream = KlineStream(
        ws_base="wss://x", streams=["btcusdt@kline_1m"], connect=server.connect, backoff=FAST_BACKOFF
    )
    _, statuses = await run_stream(stream, until=lambda _c, s: len(s) >= 3)
    assert statuses[:3] == [(True, None), (False, "server shutdown"), (True, None)]


async def test_silent_connection_is_replaced() -> None:
    server = FakeServer([ScriptedWs([], then="silent"), ScriptedWs([], then="silent")])
    stream = KlineStream(
        ws_base="wss://x",
        streams=["btcusdt@kline_1m"],
        connect=server.connect,
        silence_s=0.2,
        backoff=FAST_BACKOFF,
    )
    _, statuses = await run_stream(stream, until=lambda _c, s: len(s) >= 3)
    assert statuses[1] == (False, "no message for 0s")
    assert len(server.urls) == 2


async def test_old_connection_is_rotated_before_the_24h_limit() -> None:
    t0 = 1796719980000
    server = FakeServer([ScriptedWs([kline_message(t0)] * 1, then="silent"), ScriptedWs([], then="silent")])
    stream = KlineStream(
        ws_base="wss://x",
        streams=["btcusdt@kline_1m"],
        connect=server.connect,
        max_age_s=0.2,
        backoff=FAST_BACKOFF,
    )
    _, statuses = await run_stream(stream, until=lambda _c, s: len(s) >= 3)
    assert statuses[1] == (False, "max connection age")

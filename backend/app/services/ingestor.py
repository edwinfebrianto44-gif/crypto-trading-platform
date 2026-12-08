"""Ingestor service: Binance candles for every watched market and timeframe.

Loops (each watched by the watchdog):
- ``binance_stream``: WebSocket reader. Puts closed candles on a bounded queue and never waits on the
  database, so pings are always answered.
- ``candle_writer``: writes queued candles in batches, publishes ``md.kline.closed`` after each commit,
  and refreshes the data source heartbeat ``src:binance.ws`` when 1m candles arrive.
- ``candle_sync``: backfill on start, gap repair after every (re)connect and every ``sync_interval_s``.

If the queue overflows or the database is unavailable for a long time, candles are dropped from the live
path and the next gap repair restores them from REST, so no data is lost permanently.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import httpx
import structlog

from app.connectors.binance.rest import BinanceRestClient, is_binance_failure
from app.connectors.binance.stream import KlineStream, stream_names
from app.core.events import EventEnvelope, EventTypes, Streams
from app.core.lifecycle import Service
from app.core.resilience.backoff import RetryExhaustedError, TransientError
from app.core.resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    RedisCircuitStore,
)
from app.core.resilience.rate_limiter import (
    RateLimitTimeoutError,
    RedisBucketStore,
    TokenBucket,
    TokenBucketConfig,
)
from app.market.sync import CandleSync
from app.market.timeframes import ALL_TIMEFRAMES, Timeframe
from app.notifier.health import SOURCE_HEARTBEAT_PREFIX
from app.repositories.market import MarketRef, active_markets, upsert_candles

if TYPE_CHECKING:
    from app.core.config import IngestorSettings
    from app.core.lifecycle import ServiceContext
    from app.market.candles import Candle

log = structlog.get_logger(__name__)

SOURCE = "binance.ws"
SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}{SOURCE}"
EXCHANGE = "binance"
_WRITE_BATCH = 500
_SYNC_LOOP_SILENCE_S = 600.0
_KLINE_EVENTS_MAXLEN = 200_000


class IngestorService(Service):
    name = "ingestor"

    def __init__(self, settings: IngestorSettings) -> None:
        self._settings = settings
        self._queue: asyncio.Queue[Candle] = asyncio.Queue(maxsize=settings.live_queue_size)
        self._resync = asyncio.Event()
        self._dropped = 0

    async def run(self, ctx: ServiceContext) -> None:
        async with ctx.session_factory() as session:
            markets = await active_markets(session, EXCHANGE)
        if not markets:
            log.error("no active binance markets in the watchlist; run the migrate job to seed it")
        by_symbol = {m.exchange_symbol: m for m in markets}

        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0)) as http:
            rest = BinanceRestClient(
                http,
                base_url=self._settings.binance_rest_base,
                weight_bucket=TokenBucket(
                    "binance.rest.weight",
                    RedisBucketStore(ctx.redis),
                    TokenBucketConfig(
                        capacity=self._settings.rest_weight_per_minute,
                        refill_per_s=self._settings.rest_weight_per_minute / 60,
                    ),
                    clock=ctx.clock,
                ),
                breaker=CircuitBreaker(
                    "binance.rest",
                    RedisCircuitStore(ctx.redis),
                    clock=ctx.clock,
                    is_failure=is_binance_failure,
                    on_transition=lambda name, state: self._circuit_event(ctx, name, state),
                ),
            )
            sync = CandleSync(rest=rest, sessions=ctx.session_factory, clock=ctx.clock)
            async with asyncio.TaskGroup() as group:
                group.create_task(self._sync_loop(ctx, sync, markets))
                group.create_task(self._writer_loop(ctx, by_symbol))
                if markets:
                    group.create_task(self._stream_loop(ctx, [m.exchange_symbol for m in markets]))

    # --- live stream ------------------------------------------------------------------------------------

    async def _stream_loop(self, ctx: ServiceContext, symbols: list[str]) -> None:
        loop = "binance_stream"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        stream = KlineStream(
            ws_base=self._settings.binance_ws_base,
            streams=stream_names(symbols, ALL_TIMEFRAMES),
            silence_s=self._settings.stream_silence_s,
            max_age_s=self._settings.max_connection_age_s,
            clock=ctx.clock,
        )

        async def on_status(connected: bool, reason: str | None) -> None:
            if connected:
                # Fill whatever was missed while disconnected.
                self._resync.set()
            with contextlib.suppress(Exception):
                await ctx.redis.hset(
                    SOURCE_KEY,
                    mapping={
                        "connected": "1" if connected else "0",
                        "last_error": "" if connected else reason or "",
                    },
                )

        try:
            await stream.run(
                ctx.stopping, self._enqueue, on_status=on_status, on_tick=lambda: ctx.watchdog.beat(loop)
            )
        finally:
            ctx.watchdog.unregister(loop)

    async def _enqueue(self, candle: Candle) -> None:
        try:
            self._queue.put_nowait(candle)
        except asyncio.QueueFull:
            self._dropped += 1
            self._resync.set()
            if self._dropped % 100 == 1:
                log.warning(
                    "live candle queue full; dropping, gap repair will restore", dropped=self._dropped
                )

    # --- writer -----------------------------------------------------------------------------------------

    async def _writer_loop(self, ctx: ServiceContext, by_symbol: dict[str, MarketRef]) -> None:
        loop = "candle_writer"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        try:
            while not (ctx.stopping.is_set() and self._queue.empty()):
                ctx.watchdog.beat(loop)
                batch = await self._next_batch(ctx.stopping)
                if batch:
                    await self._write_with_retry(ctx, by_symbol, batch, loop)
        finally:
            ctx.watchdog.unregister(loop)

    async def _next_batch(self, stop: asyncio.Event) -> list[Candle]:
        try:
            first = await asyncio.wait_for(self._queue.get(), timeout=0.2 if stop.is_set() else 1.0)
        except TimeoutError:
            return []
        batch = [first]
        while len(batch) < _WRITE_BATCH and not self._queue.empty():
            batch.append(self._queue.get_nowait())
        return batch

    async def _write_with_retry(
        self, ctx: ServiceContext, by_symbol: dict[str, MarketRef], batch: list[Candle], loop: str
    ) -> None:
        delay = 1.0
        while True:
            try:
                await self._write(ctx, by_symbol, batch)
                return
            except Exception as exc:
                if ctx.stopping.is_set():
                    log.error(
                        "dropping candles at shutdown after write failure", count=len(batch), error=repr(exc)
                    )
                    return
                log.warning(
                    "candle write failed; retrying", count=len(batch), error=f"{type(exc).__name__}: {exc}"
                )
                ctx.watchdog.beat(loop)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=delay)
                delay = min(delay * 2, 30.0)

    async def _write(self, ctx: ServiceContext, by_symbol: dict[str, MarketRef], batch: list[Candle]) -> None:
        grouped: dict[int, list[Candle]] = {}
        for candle in batch:
            market = by_symbol.get(candle.symbol)
            if market is not None:
                grouped.setdefault(market.market_id, []).append(candle)
        async with ctx.session_factory() as session, session.begin():
            for market_id, items in grouped.items():
                await upsert_candles(session, market_id, items, source="ws")

        now = ctx.clock.time()
        if any(c.timeframe is Timeframe.M1 for c in batch):
            newest = max(c.open_time for c in batch if c.timeframe is Timeframe.M1)
            await ctx.redis.hset(
                SOURCE_KEY,
                mapping={
                    "ts": f"{now:.3f}",
                    "last_candle_open_time": str(newest),
                    "connected": "1",
                    "last_error": "",
                },
            )
        for candle in batch:
            market = by_symbol.get(candle.symbol)
            if market is None:
                continue
            await ctx.publisher.publish(
                Streams.MD_KLINE_CLOSED,
                EventEnvelope.create(
                    type=EventTypes.KLINE_CLOSED,
                    producer=ctx.service_name,
                    clock=ctx.clock,
                    payload={
                        "market_id": market.market_id,
                        "symbol": candle.symbol,
                        "timeframe": candle.timeframe.value,
                        "open_time": candle.open_time,
                        "close": candle.close,
                        "volume": candle.volume,
                    },
                ),
                maxlen=_KLINE_EVENTS_MAXLEN,
            )

    # --- backfill and gap repair -----------------------------------------------------------------------

    async def _sync_loop(self, ctx: ServiceContext, sync: CandleSync, markets: list[MarketRef]) -> None:
        loop = "candle_sync"
        ctx.watchdog.register(loop, _SYNC_LOOP_SILENCE_S)
        sync.on_progress = lambda: ctx.watchdog.beat(loop)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                self._resync.clear()
                await self._sync_all(ctx, sync, markets)
                deadline = ctx.clock.monotonic() + self._settings.sync_interval_s
                while not ctx.stopping.is_set() and not self._resync.is_set():
                    remaining = deadline - ctx.clock.monotonic()
                    if remaining <= 0:
                        break
                    await _wait_any(ctx.stopping, self._resync, timeout=min(remaining, 30.0))
                    ctx.watchdog.beat(loop)
                # A reconnect usually comes with a burst of candles; give the writer a moment first.
                if self._resync.is_set() and not ctx.stopping.is_set():
                    await _wait_any(ctx.stopping, timeout=2.0)
        finally:
            ctx.watchdog.unregister(loop)

    async def _sync_all(self, ctx: ServiceContext, sync: CandleSync, markets: list[MarketRef]) -> None:
        totals = {"fetched": 0, "requests": 0, "failed": 0}
        for market in markets:
            for timeframe in ALL_TIMEFRAMES:
                if ctx.stopping.is_set():
                    return
                ctx.watchdog.beat("candle_sync")
                try:
                    result = await sync.sync(market, timeframe)
                except (TransientError, RetryExhaustedError, CircuitOpenError, RateLimitTimeoutError) as exc:
                    totals["failed"] += 1
                    log.warning(
                        "candle sync failed; will retry next round",
                        symbol=market.exchange_symbol,
                        timeframe=timeframe.value,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    if isinstance(exc, CircuitOpenError):
                        return
                    continue
                except Exception:
                    # One broken market/timeframe must not stop the others or crash the service.
                    totals["failed"] += 1
                    log.exception(
                        "candle sync error", symbol=market.exchange_symbol, timeframe=timeframe.value
                    )
                    continue
                totals["fetched"] += result.fetched
                totals["requests"] += result.requests
        if totals["fetched"] or totals["failed"]:
            log.info("candle sync round finished", **totals)

    async def _circuit_event(self, ctx: ServiceContext, name: str, state: CircuitState) -> None:
        level = "WARNING" if state is CircuitState.OPEN else "INFO"
        with contextlib.suppress(Exception):
            await ctx.publisher.publish(
                Streams.SYSTEM_HEALTH,
                EventEnvelope.create(
                    type="system.circuit_changed",
                    producer=ctx.service_name,
                    clock=ctx.clock,
                    payload={"level": level, "circuit": name, "state": state.value},
                ),
            )


async def _wait_any(*events: asyncio.Event, timeout: float) -> None:  # noqa: ASYNC109
    """Return when any event is set or the timeout passes."""
    waiters = [asyncio.ensure_future(event.wait()) for event in events]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()

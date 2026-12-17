"""Ingestor service: Binance candles and order books for every watched market.

Loops (each watched by the watchdog):
- ``binance_stream``: kline WebSocket reader. Puts closed candles on a bounded queue and never waits on
  the database, so pings are always answered.
- ``candle_writer``: writes queued candles in batches, publishes ``md.kline.closed`` after each commit,
  and refreshes the data source heartbeat ``src:binance.ws`` when 1m candles arrive.
- ``candle_sync``: backfill on start, gap repair after every (re)connect and every ``sync_interval_s``.
  Candles it fills in that closed less than ``repaired_event_max_age_s`` ago are published on
  ``md.kline.closed`` with ``repaired: true`` (R14), so a candle that closed during a reconnect is analysed.
- ``book_stream``: partial order book WebSocket reader (top 20 levels, once per second); keeps only the
  newest book per symbol in memory.
- ``book_sampler``: every ``book_sample_interval_s`` stores the fresh books (spread, top-20 notional) and
  refreshes the data source heartbeat ``src:binance.book``.
- ``depth_snapshot``: every ``depth_snapshot_interval_s`` stores a deep REST snapshot per market (depth
  within +-1% and +-2% of mid).
- ``price_check``: every ``crosscheck_interval_s`` compares the Binance mid with OKX, and every
  ``coingecko_interval_s`` with CoinGecko (``PRICE_DIVERGENCE``, see ``app/market/crosscheck.py``).
- ``idr_live`` and ``idr_sync``: IDR markets from Indodax. Indodax has no kline stream, so the same backfill
  and gap repair runs every ``indodax_poll_interval_s`` and picks up each newly closed candle. ``idr_live``
  handles 1m only and refreshes the data source heartbeat ``src:indodax.rest``; ``idr_sync`` handles the
  other timeframes, so a long backfill there never delays the 1m candles.
- ``fx_sync``: Binance ``USDTIDR`` (1m, 1h, 1d), the USDT/IDR rate behind simulated IDR prices in paper
  trading. The market is not on the watchlist, so it is neither streamed nor analysed; it is polled like the
  IDR markets, through the same REST weight bucket and circuit breaker as ``candle_sync``. Creates the
  market on start and refreshes the data source heartbeat ``src:binance.fx`` when 1m candles arrive.
  ``INGEST_FX_ENABLED=false`` turns it off.

If the queue overflows or the database is unavailable for a long time, candles are dropped from the live
path and the next gap repair restores them from REST, so no data is lost permanently.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import structlog

from app.connectors.binance.rest import BinanceRequestError, BinanceRestClient, is_binance_failure
from app.connectors.binance.stream import BOOK_DEPTH_LEVELS, BookStream, KlineStream, stream_names
from app.connectors.coingecko.rest import CoinGeckoClient
from app.connectors.indodax.rest import INDODAX_TIMEFRAMES, IndodaxRestClient
from app.connectors.okx.rest import OkxRestClient
from app.core.config import UniverseSettings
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
from app.core.timefmt import WIB
from app.market.books import DEPTH_LIMITS, LatestBooks, next_depth_limit
from app.market.orderbook import BookValidationError, book_metrics
from app.market.price_checker import PriceChecker
from app.market.sync import CandleSync, StoredHook
from app.market.timeframes import ALL_TIMEFRAMES, Timeframe
from app.notifier.health import SOURCE_HEARTBEAT_PREFIX
from app.repositories.market import (
    BookSnapshot,
    MarketRef,
    active_markets,
    coingecko_ids,
    ensure_fx_market,
    insert_book_snapshots,
    upsert_candles,
)
from app.repositories.universe import latest_snapshot_date, watchlist_version
from app.schemas.watchlist import load_watchlist
from app.universe.filters import load_rules
from app.universe.runner import UniverseDiscovery

if TYPE_CHECKING:
    from app.core.config import IngestorSettings
    from app.core.lifecycle import ServiceContext
    from app.market.candles import Candle
    from app.market.orderbook import OrderBook

log = structlog.get_logger(__name__)

SOURCE = "binance.ws"
SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}{SOURCE}"
BOOK_SOURCE = "binance.book"
BOOK_SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}{BOOK_SOURCE}"
EXCHANGE = "binance"
IDR_EXCHANGE = "indodax"
IDR_SOURCE = "indodax.rest"
PRICE_CHECK_LOOP = "price_check"
IDR_SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}{IDR_SOURCE}"
# Poll a few seconds after the minute so the exchange has closed the previous bar.
_POLL_OFFSET_S = 5.0
IDR_LOOPS: tuple[tuple[str, tuple[Timeframe, ...]], ...] = (
    ("idr_live", (Timeframe.M1,)),
    ("idr_sync", tuple(tf for tf in INDODAX_TIMEFRAMES if tf is not Timeframe.M1)),
)
FX_LOOP = "fx_sync"
FX_SOURCE = "binance.fx"
FX_SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}{FX_SOURCE}"
# Backfill depth comes from DEFAULT_HISTORY_DAYS: 35 days of 1m; 730 days of 1h and 3650 days of 1d, which
# reach back to the listing on 2025-11-29 (1h until November 2027).
FX_TIMEFRAMES: tuple[Timeframe, ...] = (Timeframe.M1, Timeframe.H1, Timeframe.D1)
FX_POLL_INTERVAL_S = 60.0
_WRITE_BATCH = 500
_SYNC_LOOP_SILENCE_S = 600.0
# A depth round waits on the shared REST weight bucket (up to 120 s per request).
_DEPTH_LOOP_SILENCE_S = 900.0
_KLINE_EVENTS_MAXLEN = 200_000
WATCHLIST_LOOP = "watchlist_reload"
DISCOVERY_LOOP = "universe_discovery"


class WatchlistChangedError(Exception):
    """The watched markets changed (``watchlist_version``); the market loops restart."""

    def __init__(self, version: str) -> None:
        super().__init__(f"watchlist version changed to {version[:12]}")
        self.version = version


@dataclass(frozen=True, slots=True)
class _Markets:
    binance: list[MarketRef]
    indodax: list[MarketRef]
    gecko_ids: dict[str, str]


class IngestorService(Service):
    name = "ingestor"

    def __init__(self, settings: IngestorSettings, universe: UniverseSettings | None = None) -> None:
        self._settings = settings
        self._universe = universe if universe is not None else UniverseSettings()
        self._queue: asyncio.Queue[Candle] = asyncio.Queue(maxsize=settings.live_queue_size)
        self._resync = asyncio.Event()
        self._dropped = 0
        self._books: LatestBooks | None = None
        self._depth_limits: dict[str, int] = {}
        # Monotonic time until which depth snapshots wait after a Retry-After from Binance (R12).
        self._depth_paused_until = float("-inf")

    async def run(self, ctx: ServiceContext) -> None:
        async with ctx.session_factory() as session:
            markets = await active_markets(session, EXCHANGE)
            idr_markets = await active_markets(session, IDR_EXCHANGE)
            gecko_ids = await coingecko_ids(session)
            # M8: only with UNIVERSE_ENABLED=true is the watchlist polled (and the market loops restarted).
            version = await watchlist_version(session) if self._universe.enabled else None
        if not markets:
            log.error("no active binance markets in the watchlist; run the migrate job to seed it")
        # Shared with the writer and the book sampler; a reload updates it in place.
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
            sync = CandleSync(
                rest=rest,
                sessions=ctx.session_factory,
                clock=ctx.clock,
                on_stored=self._repaired_event_hook(ctx),
            )
            self._books = LatestBooks(ctx.clock, max_age_s=self._settings.book_max_age_s)
            loaded = _Markets(markets, idr_markets, gecko_ids)
            async with asyncio.TaskGroup() as group:
                group.create_task(self._writer_loop(ctx, by_symbol))
                if self._settings.fx_enabled:
                    group.create_task(self._fx_loop(ctx, rest))
                else:
                    log.info("USDT/IDR candles are off (INGEST_FX_ENABLED=false)")
                if version is None:
                    self._start_market_loops(ctx, group, http, rest, sync, loaded, by_symbol)
                else:
                    group.create_task(
                        self._reload_supervisor(ctx, http, rest, sync, loaded, by_symbol, version)
                    )
                    group.create_task(self._discovery_loop(ctx, rest))

    def _start_market_loops(
        self,
        ctx: ServiceContext,
        group: asyncio.TaskGroup,
        http: httpx.AsyncClient,
        rest: BinanceRestClient,
        sync: CandleSync,
        loaded: _Markets,
        by_symbol: dict[str, MarketRef],
    ) -> None:
        """The loops that depend on the watched markets: candle sync, streams, books, price checks, IDR."""
        markets, idr_markets = loaded.binance, loaded.indodax
        books = self._books if self._books is not None else LatestBooks(ctx.clock)
        symbols = [m.exchange_symbol for m in markets]
        group.create_task(self._sync_loop(ctx, sync, markets))
        if markets:
            group.create_task(self._stream_loop(ctx, symbols))
            group.create_task(self._book_stream_loop(ctx, symbols, books))
            group.create_task(self._book_sample_loop(ctx, by_symbol, books))
            group.create_task(self._depth_loop(ctx, rest, markets))
            checker = PriceChecker(
                sessions=ctx.session_factory,
                redis=ctx.redis,
                clock=ctx.clock,
                okx=self._okx(ctx, http),
                coingecko=self._coingecko(ctx, http),
                markets=markets,
                books=books,
                coingecko_ids=loaded.gecko_ids,
                beat=lambda: ctx.watchdog.beat(PRICE_CHECK_LOOP),
            )
            group.create_task(self._price_check_loop(ctx, checker))
        if idr_markets:
            indodax = self._indodax(ctx, http)
            for loop, timeframes in IDR_LOOPS:
                group.create_task(
                    self._idr_loop(
                        ctx,
                        CandleSync(rest=indodax, sessions=ctx.session_factory, clock=ctx.clock),
                        idr_markets,
                        timeframes=timeframes,
                        loop=loop,
                    )
                )

    # --- M8: watchlist reload and daily discovery (only with UNIVERSE_ENABLED=true) ----------------------

    async def _reload_supervisor(
        self,
        ctx: ServiceContext,
        http: httpx.AsyncClient,
        rest: BinanceRestClient,
        sync: CandleSync,
        loaded: _Markets,
        by_symbol: dict[str, MarketRef],
        version: str,
    ) -> None:
        """Runs the market loops; when ``watchlist_version`` changes they are stopped and started again with
        the new markets (the writer and the USDT/IDR loop keep running). An unchanged version restarts
        nothing."""
        while not ctx.stopping.is_set():
            try:
                async with asyncio.TaskGroup() as group:
                    self._start_market_loops(ctx, group, http, rest, sync, loaded, by_symbol)
                    group.create_task(self._watch_watchlist(ctx, version))
            except* WatchlistChangedError as changed:
                first = changed.exceptions[0]
                version = first.version if isinstance(first, WatchlistChangedError) else version
            else:
                return
            loaded, version = await self._reload_markets(ctx, version)
            by_symbol.clear()
            by_symbol.update({m.exchange_symbol: m for m in loaded.binance})
            # The new series start with a backfill and gap repair.
            self._resync.set()
            log.info(
                "watchlist changed; market loops restarted",
                binance=[m.exchange_symbol for m in loaded.binance],
                indodax=[m.exchange_symbol for m in loaded.indodax],
            )

    async def _reload_markets(self, ctx: ServiceContext, version: str) -> tuple[_Markets, str]:
        """The markets and their version, read together; retried while the database fails."""
        delay = 1.0
        while True:
            try:
                async with ctx.session_factory() as session:
                    loaded = _Markets(
                        await active_markets(session, EXCHANGE),
                        await active_markets(session, IDR_EXCHANGE),
                        await coingecko_ids(session),
                    )
                    return loaded, await watchlist_version(session)
            except Exception as exc:
                log.warning("watchlist reload failed; retrying", error=f"{type(exc).__name__}: {exc}")
                await _wait_any(ctx.stopping, timeout=delay)
                delay = min(delay * 2, 30.0)
                if ctx.stopping.is_set():
                    return _Markets([], [], {}), version

    async def _discovery_missed(self, ctx: ServiceContext) -> bool:
        """Today's discovery time (WIB) has passed and there is no snapshot of today yet."""
        local = ctx.clock.now().astimezone(WIB)
        hour, minute = (int(part) for part in self._universe.discovery_time_wib.split(":"))
        if (local.hour, local.minute) < (hour, minute):
            return False
        try:
            async with ctx.session_factory() as session:
                newest = await latest_snapshot_date(session)
        except Exception as exc:
            log.warning("universe snapshot date unknown", error=f"{type(exc).__name__}: {exc}")
            return False
        return newest is None or newest < local.date()

    async def _watch_watchlist(self, ctx: ServiceContext, version: str) -> None:
        """Polls ``watchlist_version`` every ``UNIVERSE_RELOAD_INTERVAL_S``; raises WatchlistChangedError."""
        loop = WATCHLIST_LOOP
        interval = self._universe.reload_interval_s
        ctx.watchdog.register(loop, max(ctx.settings.runtime.watchdog_max_silence_s, interval * 3))
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await _wait_any(ctx.stopping, timeout=interval)
                if ctx.stopping.is_set():
                    return
                try:
                    async with ctx.session_factory() as session:
                        current = await watchlist_version(session)
                except Exception as exc:
                    log.warning("watchlist version check failed", error=f"{type(exc).__name__}: {exc}")
                    continue
                if current != version:
                    raise WatchlistChangedError(current)
        finally:
            ctx.watchdog.unregister(loop)

    async def _discovery_loop(self, ctx: ServiceContext, rest: BinanceRestClient) -> None:
        """Daily universe discovery at ``UNIVERSE_DISCOVERY_TIME_WIB`` (snapshot + watchlist plan)."""
        loop = DISCOVERY_LOOP
        try:
            rules = load_rules(self._universe.file, self._universe)
            seed = frozenset(a.symbol for a in load_watchlist(ctx.settings.runtime.watchlist_file).assets)
        except Exception as exc:
            log.error("universe discovery off: rules or watchlist file unusable", error=str(exc))
            return
        discovery = UniverseDiscovery(ctx.session_factory, ctx.clock, rest, rules, seed=seed)
        ctx.watchdog.register(loop, _SYNC_LOOP_SILENCE_S)
        try:
            # A start after today's discovery time without today's snapshot runs it at once.
            due = await self._discovery_missed(ctx)
            while not ctx.stopping.is_set():
                wait = 0.0 if due else _until_wib(ctx.clock.now(), self._universe.discovery_time_wib)
                due = False
                deadline = ctx.clock.monotonic() + wait
                while not ctx.stopping.is_set() and ctx.clock.monotonic() < deadline:
                    ctx.watchdog.beat(loop)
                    await _wait_any(ctx.stopping, timeout=min(30.0, deadline - ctx.clock.monotonic()))
                if ctx.stopping.is_set():
                    return
                ctx.watchdog.beat(loop)
                try:
                    candidates = await discovery.run_once(apply=True)
                    log.info("universe discovery finished", evaluated=len(candidates))
                except Exception as exc:
                    log.warning(
                        "universe discovery failed; next run tomorrow", error=f"{type(exc).__name__}: {exc}"
                    )
                # Never run twice in the same minute.
                await _wait_any(ctx.stopping, timeout=61.0)
        finally:
            ctx.watchdog.unregister(loop)

    def _breaker(self, ctx: ServiceContext, name: str) -> CircuitBreaker:
        return CircuitBreaker(
            name,
            RedisCircuitStore(ctx.redis),
            clock=ctx.clock,
            is_failure=lambda exc: isinstance(exc, TransientError),
            on_transition=lambda circuit, state: self._circuit_event(ctx, circuit, state),
        )

    def _okx(self, ctx: ServiceContext, http: httpx.AsyncClient) -> OkxRestClient:
        # OKX allows 20 ticker requests per 2 s per IP; five pairs every 30 s need far less.
        bucket = TokenBucket(
            "okx.rest", RedisBucketStore(ctx.redis), TokenBucketConfig(10, 2.0), clock=ctx.clock
        )
        return OkxRestClient(
            http, base_url=self._settings.okx_rest_base, bucket=bucket, breaker=self._breaker(ctx, "okx.rest")
        )

    def _coingecko(self, ctx: ServiceContext, http: httpx.AsyncClient) -> CoinGeckoClient:
        bucket = TokenBucket(
            "coingecko", RedisBucketStore(ctx.redis), TokenBucketConfig(2, 1 / 60), clock=ctx.clock
        )
        return CoinGeckoClient(
            http,
            base_url=self._settings.coingecko_rest_base,
            bucket=bucket,
            breaker=self._breaker(ctx, "coingecko"),
        )

    async def _price_check_loop(self, ctx: ServiceContext, checker: PriceChecker) -> None:
        loop = PRICE_CHECK_LOOP
        interval = self._settings.crosscheck_interval_s
        gecko_interval = self._settings.coingecko_interval_s
        # A round can wait up to a minute on the CoinGecko bucket.
        ctx.watchdog.register(loop, max(ctx.settings.runtime.watchdog_max_silence_s, interval * 3))
        last_gecko_slot: int | None = None
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                # Offset by half an interval so this does not run in the same second as the book sampler.
                await _wait_any(
                    ctx.stopping, timeout=_until_next_tick(ctx.clock.time() - interval / 2, interval)
                )
                if ctx.stopping.is_set():
                    break
                ctx.watchdog.beat(loop)
                slot = int(ctx.clock.time() // gecko_interval)
                try:
                    await checker.run_round(coingecko_due=slot != last_gecko_slot)
                    last_gecko_slot = slot
                except Exception as exc:
                    log.warning("price check round failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            ctx.watchdog.unregister(loop)

    def _indodax(self, ctx: ServiceContext, http: httpx.AsyncClient) -> IndodaxRestClient:
        per_minute = self._settings.indodax_requests_per_minute
        return IndodaxRestClient(
            http,
            base_url=self._settings.indodax_rest_base,
            bucket=TokenBucket(
                "indodax.rest",
                RedisBucketStore(ctx.redis),
                TokenBucketConfig(capacity=max(1, per_minute // 6), refill_per_s=per_minute / 60),
                clock=ctx.clock,
            ),
            breaker=self._breaker(ctx, "indodax.rest"),
            clock=ctx.clock,
        )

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

    # --- order books ----------------------------------------------------------------------------------

    async def _book_stream_loop(self, ctx: ServiceContext, symbols: list[str], books: LatestBooks) -> None:
        loop = "book_stream"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        stream = BookStream(
            ws_base=self._settings.binance_ws_base,
            symbols=symbols,
            silence_s=self._settings.stream_silence_s,
            max_age_s=self._settings.max_connection_age_s,
            clock=ctx.clock,
        )

        async def on_book(book: OrderBook) -> None:
            books.update(book)

        async def on_status(connected: bool, reason: str | None) -> None:
            with contextlib.suppress(Exception):
                await ctx.redis.hset(
                    BOOK_SOURCE_KEY,
                    mapping={
                        "connected": "1" if connected else "0",
                        "last_error": "" if connected else reason or "",
                    },
                )

        try:
            await stream.run(
                ctx.stopping, on_book, on_status=on_status, on_tick=lambda: ctx.watchdog.beat(loop)
            )
        finally:
            ctx.watchdog.unregister(loop)

    async def _book_sample_loop(
        self, ctx: ServiceContext, by_symbol: dict[str, MarketRef], books: LatestBooks
    ) -> None:
        loop = "book_sampler"
        interval = self._settings.book_sample_interval_s
        ctx.watchdog.register(loop, max(ctx.settings.runtime.watchdog_max_silence_s, interval * 3))
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await _wait_any(ctx.stopping, timeout=_until_next_tick(ctx.clock.time(), interval))
                if ctx.stopping.is_set():
                    break
                ctx.watchdog.beat(loop)
                try:
                    await self._store_book_samples(ctx, by_symbol, books)
                except Exception as exc:
                    # Samples are periodic; losing one is harmless, and the next round tries again.
                    log.warning("order book sample failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            ctx.watchdog.unregister(loop)

    async def _store_book_samples(
        self, ctx: ServiceContext, by_symbol: dict[str, MarketRef], books: LatestBooks
    ) -> int:
        snapshots = []
        for received in books.fresh():
            market = by_symbol.get(received.book.symbol)
            if market is None:
                continue
            snapshots.append(
                BookSnapshot(
                    market_id=market.market_id,
                    ts=received.received_at,
                    source="ws",
                    last_update_id=received.book.last_update_id,
                    metrics=book_metrics(received.book, requested_levels=BOOK_DEPTH_LEVELS),
                )
            )
        if not snapshots:
            return 0
        async with ctx.session_factory() as session, session.begin():
            written = await insert_book_snapshots(session, snapshots)
        await ctx.redis.hset(
            BOOK_SOURCE_KEY,
            mapping={"ts": f"{ctx.clock.time():.3f}", "markets": str(len(snapshots)), "connected": "1"},
        )
        return written

    async def _depth_loop(
        self, ctx: ServiceContext, rest: BinanceRestClient, markets: list[MarketRef]
    ) -> None:
        loop = "depth_snapshot"
        interval = self._settings.depth_snapshot_interval_s
        ctx.watchdog.register(loop, _DEPTH_LOOP_SILENCE_S)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await _wait_any(ctx.stopping, timeout=_until_next_tick(ctx.clock.time(), interval))
                if ctx.stopping.is_set():
                    break
                if ctx.clock.monotonic() < self._depth_paused_until:
                    log.info(
                        "depth snapshots paused after Retry-After",
                        seconds_left=round(self._depth_paused_until - ctx.clock.monotonic()),
                    )
                    continue
                await self._depth_round(ctx, rest, markets, loop)
        finally:
            ctx.watchdog.unregister(loop)

    async def _depth_round(
        self, ctx: ServiceContext, rest: BinanceRestClient, markets: list[MarketRef], loop: str
    ) -> None:
        for market in markets:
            if ctx.stopping.is_set():
                return
            ctx.watchdog.beat(loop)
            symbol = market.exchange_symbol
            limit = self._depth_limits.get(symbol, DEPTH_LIMITS[0])
            try:
                book = await rest.depth(symbol, limit=limit)
                snapshot = BookSnapshot(
                    market_id=market.market_id,
                    ts=ctx.clock.now(),
                    source="rest",
                    last_update_id=book.last_update_id,
                    metrics=book_metrics(book, requested_levels=limit),
                )
                async with ctx.session_factory() as session, session.begin():
                    await insert_book_snapshots(session, [snapshot])
            except (TransientError, RetryExhaustedError, CircuitOpenError, RateLimitTimeoutError) as exc:
                log.warning(
                    "depth snapshot failed; next round retries",
                    symbol=symbol,
                    error=f"{type(exc).__name__}: {exc}",
                )
                retry_after = _retry_after_s(exc)
                if retry_after is not None:
                    # R12: Binance asked us to wait (429/418); stop this round and skip rounds until then.
                    self._depth_paused_until = ctx.clock.monotonic() + retry_after
                    return
                if isinstance(exc, CircuitOpenError):
                    return
                continue
            except (BookValidationError, BinanceRequestError) as exc:
                log.warning("depth snapshot rejected", symbol=symbol, error=str(exc))
                continue
            except Exception:
                log.exception("depth snapshot error", symbol=symbol)
                continue
            new_limit = next_depth_limit(book)
            if new_limit != limit:
                log.info("depth snapshot size changed", symbol=symbol, levels=new_limit, previous=limit)
            self._depth_limits[symbol] = new_limit

    # --- backfill and gap repair -----------------------------------------------------------------------

    def _repaired_event_hook(self, ctx: ServiceContext) -> StoredHook | None:
        """R14: ``md.kline.closed`` events, marked ``repaired: true``, for Binance candles the gap repair
        filled in that closed less than ``repaired_event_max_age_s`` ago. Only the stream used to publish, so
        a candle closing during a reconnect was stored a few seconds later but never analysed. The analysis
        keeps its own stale rule; handling a candle twice is harmless (its handlers are idempotent)."""
        if not self._settings.repaired_events:
            return None
        max_age_ms = self._settings.repaired_event_max_age_s * 1000

        async def publish(market: MarketRef, timeframe: Timeframe, filled: list[Candle]) -> None:
            now_ms = ctx.clock.time() * 1000
            for candle in filled:
                if now_ms - (candle.open_time + timeframe.duration_ms) > max_age_ms:
                    continue
                await ctx.publisher.publish(
                    Streams.MD_KLINE_CLOSED,
                    EventEnvelope.create(
                        type=EventTypes.KLINE_CLOSED,
                        producer=ctx.service_name,
                        clock=ctx.clock,
                        payload={
                            "market_id": market.market_id,
                            "symbol": market.exchange_symbol,
                            "timeframe": timeframe.value,
                            "open_time": candle.open_time,
                            "close": candle.close,
                            "volume": candle.volume,
                            "repaired": True,
                        },
                    ),
                    maxlen=_KLINE_EVENTS_MAXLEN,
                )

        return publish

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

    async def _sync_all(
        self,
        ctx: ServiceContext,
        sync: CandleSync,
        markets: list[MarketRef],
        *,
        timeframes: tuple[Timeframe, ...] = ALL_TIMEFRAMES,
        loop: str = "candle_sync",
        on_series: Callable[[MarketRef, Timeframe, int], Awaitable[None]] | None = None,
    ) -> dict[str, int]:
        """Sync every series, timeframe by timeframe (1m first). Returns fetched/requests/failed totals."""
        totals = {"fetched": 0, "requests": 0, "failed": 0}
        for timeframe in timeframes:
            for market in markets:
                if ctx.stopping.is_set():
                    return totals
                ctx.watchdog.beat(loop)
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
                        return totals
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
                if on_series is not None:
                    await on_series(market, timeframe, result.fetched)
        if totals["fetched"] or totals["failed"]:
            log.info("candle sync round finished", loop=loop, **totals)
        return totals

    # --- polled sources (no kline stream) ---------------------------------------------------------------

    async def _idr_loop(
        self,
        ctx: ServiceContext,
        sync: CandleSync,
        markets: list[MarketRef],
        *,
        timeframes: tuple[Timeframe, ...],
        loop: str,
    ) -> None:
        await self._poll_loop(
            ctx,
            sync,
            markets,
            timeframes=timeframes,
            loop=loop,
            source=IDR_SOURCE,
            interval_s=self._settings.indodax_poll_interval_s,
        )

    async def _fx_loop(self, ctx: ServiceContext, rest: BinanceRestClient) -> None:
        """USDT/IDR through the shared Binance REST client: same weight bucket, same circuit breaker."""
        market = await self._ensure_fx_market(ctx)
        if market is None:
            return
        # Its own CandleSync: the poll loop replaces the progress callback, and series state stays separate.
        sync = CandleSync(rest=rest, sessions=ctx.session_factory, clock=ctx.clock)
        await self._poll_loop(
            ctx,
            sync,
            [market],
            timeframes=FX_TIMEFRAMES,
            loop=FX_LOOP,
            source=FX_SOURCE,
            interval_s=FX_POLL_INTERVAL_S,
        )

    async def _ensure_fx_market(self, ctx: ServiceContext) -> MarketRef | None:
        """Create the market rows. While the database fails this is retried every poll interval instead of
        stopping the service. None means the service stopped first."""
        ctx.watchdog.register(FX_LOOP, _SYNC_LOOP_SILENCE_S)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(FX_LOOP)
                try:
                    async with ctx.session_factory() as session, session.begin():
                        return await ensure_fx_market(session)
                except Exception as exc:
                    log.warning("USDT/IDR market not created; retrying", error=f"{type(exc).__name__}: {exc}")
                wait = _until_next_tick(ctx.clock.time() - _POLL_OFFSET_S, FX_POLL_INTERVAL_S)
                await _wait_any(ctx.stopping, timeout=wait)
            return None
        finally:
            ctx.watchdog.unregister(FX_LOOP)

    async def _poll_loop(
        self,
        ctx: ServiceContext,
        sync: CandleSync,
        markets: list[MarketRef],
        *,
        timeframes: tuple[Timeframe, ...],
        loop: str,
        source: str,
        interval_s: float,
    ) -> None:
        """Backfill and gap repair every ``interval_s``, a few seconds after the wall-clock tick, for a source
        without a kline stream. The first round backfills; later rounds pick up each newly closed candle.
        The data source heartbeat ``src:<source>`` is refreshed whenever new 1m candles were stored."""
        heartbeat_key = f"{SOURCE_HEARTBEAT_PREFIX}{source}"
        ctx.watchdog.register(loop, _SYNC_LOOP_SILENCE_S)
        sync.on_progress = lambda: ctx.watchdog.beat(loop)

        async def on_series(market: MarketRef, timeframe: Timeframe, fetched: int) -> None:
            # A healthy series gets a new bar every period: Indodax and Binance both publish zero-volume bars.
            if timeframe is Timeframe.M1 and fetched:
                with contextlib.suppress(Exception):
                    await ctx.redis.hset(
                        heartbeat_key,
                        mapping={"ts": f"{ctx.clock.time():.3f}", "last_market": market.exchange_symbol},
                    )

        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await self._sync_all(
                    ctx, sync, markets, timeframes=timeframes, loop=loop, on_series=on_series
                )
                wait = _until_next_tick(ctx.clock.time() - _POLL_OFFSET_S, interval_s)
                await _wait_any(ctx.stopping, timeout=wait)
        finally:
            ctx.watchdog.unregister(loop)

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


def _retry_after_s(exc: BaseException) -> float | None:
    """The server's Retry-After carried by a transient error, also inside an exhausted retry."""
    for error in (exc, exc.__cause__):
        if isinstance(error, TransientError) and error.retry_after_s is not None:
            return error.retry_after_s
    return None


def _until_wib(now: datetime, hh_mm: str) -> float:
    """Seconds from ``now`` until the next ``hh_mm`` (WIB)."""
    hour, minute = (int(part) for part in hh_mm.split(":"))
    local = now.astimezone(WIB)
    target = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return (target - local).total_seconds()


def _until_next_tick(now_s: float, interval_s: float) -> float:
    """Seconds until the next wall-clock multiple of ``interval_s`` (samples line up across restarts)."""
    remaining = interval_s - (now_s % interval_s)
    return remaining if remaining > 0.001 else interval_s


async def _wait_any(*events: asyncio.Event, timeout: float) -> None:  # noqa: ASYNC109
    """Return when any event is set or the timeout passes."""
    waiters = [asyncio.ensure_future(event.wait()) for event in events]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()

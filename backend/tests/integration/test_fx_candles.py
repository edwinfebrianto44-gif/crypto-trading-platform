"""USDT/IDR for paper trading against the real database: the FX market rows and the ``fx_sync`` loop
(Binance HTTP is faked; the REST client, CandleSync and the poll loop are the real ones)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.connectors.binance.rest import BinanceRestClient, is_binance_failure
from app.core.clock import FakeClock
from app.core.config import IngestorSettings
from app.core.resilience.circuit_breaker import CircuitBreaker, InMemoryCircuitStore
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.core.resilience.watchdog import Watchdog
from app.market.timeframes import Timeframe, close_time_for, floor_open_time, last_closed_open_time
from app.models import Asset, Market, WatchlistItem, candles
from app.repositories.market import (
    FX_EXCHANGE,
    FX_SYMBOL,
    MarketRef,
    active_markets,
    coingecko_ids,
    ensure_fx_market,
    fx_market,
)
from app.repositories.reference import seed_watchlist
from app.schemas.watchlist import load_watchlist
from app.services.ingestor import FX_SOURCE_KEY, FX_TIMEFRAMES, IngestorService
from tests.conftest import WATCHLIST_FILE

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 12, 30, 20, tzinfo=UTC)
# A listing three days earlier keeps the backfill small; the real pair trades since 2025-11-29.
LISTED_AT = datetime(2026, 12, 5, tzinfo=UTC)
LISTED_MS = int(LISTED_AT.timestamp() * 1000)


def kline_row(open_time: int, timeframe: Timeframe) -> list[Any]:
    """A GET /api/v3/klines row near 16,650 IDR. Every third period has no trades, like quiet USDTIDR
    minutes: Binance still publishes the bar, flat at the last price with zero volume."""
    period = open_time // timeframe.duration_ms
    price = 16_650 + period % 7
    traded = period % 3 != 0
    open_, high, low, close = (price, price + 2, price - 1, price + 1) if traded else (price,) * 4
    volume = 1200 if traded else 0
    return [
        open_time,
        f"{open_:.2f}",
        f"{high:.2f}",
        f"{low:.2f}",
        f"{close:.2f}",
        f"{volume:.8f}",
        close_time_for(open_time, timeframe),
        f"{volume * price:.2f}",
        6 if traded else 0,
        f"{volume / 2:.8f}",
        f"{volume / 2 * price:.2f}",
        "0",
    ]


class FakeBinanceKlines:
    """GET /api/v3/klines like Binance: oldest first, ``startTime <= open time <= endTime``, at most ``limit``
    rows, nothing before the listing, and the still-open current candle included."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.requests: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.requests.append(params)
        if request.url.path != "/api/v3/klines" or params.get("symbol") != FX_SYMBOL:
            return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
        timeframe = Timeframe(params["interval"])
        first = max(int(params["startTime"]), LISTED_MS)
        t = floor_open_time(first, timeframe)
        if t < first:
            t += timeframe.duration_ms
        end = min(int(params["endTime"]), floor_open_time(int(self.clock.time() * 1000), timeframe))
        rows: list[list[Any]] = []
        while t <= end and len(rows) < int(params["limit"]):
            rows.append(kline_row(t, timeframe))
            t += timeframe.duration_ms
        return httpx.Response(200, json=rows)


def make_rest(server: FakeBinanceKlines, clock: FakeClock) -> tuple[BinanceRestClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    client = BinanceRestClient(
        http,
        base_url="https://binance.test",
        weight_bucket=TokenBucket("w", InMemoryBucketStore(), TokenBucketConfig(10_000, 1000), clock=clock),
        breaker=CircuitBreaker(
            "binance.rest", InMemoryCircuitStore(), clock=clock, is_failure=is_binance_failure
        ),
    )
    return client, http


def make_ctx(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> SimpleNamespace:
    return SimpleNamespace(
        session_factory=sessions,
        redis=redis_client,
        clock=clock,
        watchdog=Watchdog(clock),
        stopping=asyncio.Event(),
    )


async def run_fx_loop(
    ctx: SimpleNamespace, rest: BinanceRestClient, *, until: Callable[[], Awaitable[bool]]
) -> None:
    """Start ``fx_sync`` as a fresh service (new in-memory sync state, like a process start), wait until
    ``until()`` holds, then stop it the way a shutdown does."""
    task = asyncio.create_task(IngestorService(IngestorSettings())._fx_loop(ctx, rest))  # type: ignore[arg-type]
    for _ in range(400):
        if await until() or task.done():
            break
        await asyncio.sleep(0.05)
    ctx.stopping.set()
    await asyncio.wait_for(task, timeout=5)


async def counts(engine: AsyncEngine) -> dict[str, int]:
    async with engine.connect() as connection:
        rows = (
            await connection.execute(select(candles.c.timeframe, func.count()).group_by(candles.c.timeframe))
        ).all()
    return {timeframe: count for timeframe, count in rows}


def expected_count(timeframe: Timeframe, clock: FakeClock) -> int:
    """Closed candles from the listing up to the clock's time."""
    last_closed = last_closed_open_time(int(clock.time() * 1000), timeframe)
    return (last_closed - LISTED_MS) // timeframe.duration_ms + 1


async def fx_row(sessions: async_sessionmaker[AsyncSession], fx: MarketRef) -> tuple[Any, ...]:
    async with sessions() as session:
        row = (
            await session.execute(
                select(
                    Market.asset_id,
                    Market.base,
                    Market.quote,
                    Market.is_primary,
                    Market.is_active,
                    Market.updated_at,
                ).where(Market.id == fx.market_id)
            )
        ).one()
    return tuple(row)


async def test_ensure_fx_market_is_idempotent_and_adds_nothing_to_the_watchlist(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        assert await fx_market(session) is None  # created on demand, not by a migration
    async with sessions() as session, session.begin():
        first = await ensure_fx_market(session)
    async with sessions() as session, session.begin():
        second = await ensure_fx_market(session)
    assert first == second
    assert (first.asset, first.exchange_symbol) == ("USDT", FX_SYMBOL)
    async with sessions() as session:
        assert await fx_market(session) == first
        assets = (await session.execute(select(Asset.symbol, Asset.name, Asset.coingecko_id))).all()
        markets = (
            await session.execute(
                select(
                    Market.id,
                    Market.exchange,
                    Market.exchange_symbol,
                    Market.base,
                    Market.quote,
                    Market.is_primary,
                    Market.is_active,
                )
            )
        ).all()
        watched = (await session.execute(select(func.count()).select_from(WatchlistItem))).scalar_one()
    assert [tuple(r) for r in assets] == [("USDT", "Tether", None)]
    assert [tuple(r) for r in markets] == [
        (first.market_id, FX_EXCHANGE, FX_SYMBOL, "USDT", "IDR", False, True)
    ]
    assert watched == 0

    # The market row belongs to ensure_fx_market: a hand edit is undone by the next call (ingestor start).
    async with sessions() as session, session.begin():
        await session.execute(update(Market).where(Market.id == first.market_id).values(is_active=False))
    async with sessions() as session, session.begin():
        assert await ensure_fx_market(session) == first
    async with sessions() as session:
        active = (
            await session.execute(select(Market.is_active).where(Market.id == first.market_id))
        ).scalar_one()
    assert active is True


async def test_fx_market_stays_off_the_watched_markets_and_seeding_leaves_it_alone(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session, session.begin():
        fx = await ensure_fx_market(session)
    before = await fx_row(sessions, fx)
    async with sessions() as session, session.begin():
        await seed_watchlist(session, load_watchlist(WATCHLIST_FILE))
    async with sessions() as session:
        binance = await active_markets(session, "binance")
        indodax = await active_markets(session, "indodax")
        gecko_ids = await coingecko_ids(session)
        usdt_watched = (
            await session.execute(
                select(func.count())
                .select_from(WatchlistItem)
                .join(Asset, Asset.id == WatchlistItem.asset_id)
                .where(Asset.symbol == "USDT")
            )
        ).scalar_one()
        assert await fx_market(session) == fx
    assert [m.exchange_symbol for m in binance] == ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
    assert fx.market_id not in {m.market_id for m in [*binance, *indodax]}
    assert "USDT" not in gecko_ids  # the price checker's CoinGecko map
    assert usdt_watched == 0
    assert await fx_row(sessions, fx) == before  # updated_at included: seeding did not touch the row


async def test_fx_loop_backfills_since_the_listing_and_refreshes_the_heartbeat(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], redis_client: Redis
) -> None:
    clock = FakeClock(NOW)
    server = FakeBinanceKlines(clock)
    rest, http = make_rest(server, clock)
    ctx = make_ctx(sessions, redis_client, clock)

    async def daily_stored() -> bool:  # 1d is the last series of a round
        return "1d" in await counts(engine)

    async with http:
        await run_fx_loop(ctx, rest, until=daily_stored)

    assert expected_count(Timeframe.M1, clock) == 3 * 1440 + 750  # 2026-12-05 00:00 to 2026-12-08 12:29
    assert await counts(engine) == {tf.value: expected_count(tf, clock) for tf in FX_TIMEFRAMES}
    async with sessions() as session:
        fx = await fx_market(session)
    assert fx is not None
    async with engine.connect() as connection:
        owners = (await connection.execute(select(candles.c.market_id, candles.c.source).distinct())).all()
        oldest = (
            await connection.execute(
                select(candles.c.timeframe, func.min(candles.c.open_time)).group_by(candles.c.timeframe)
            )
        ).all()
    first_open = {timeframe: opened for timeframe, opened in oldest}
    assert [tuple(r) for r in owners] == [(fx.market_id, "rest")]
    # 1h and 1d reach back to the listing; 1m too, because the listing is newer than 35 days here.
    assert first_open == {tf.value: LISTED_AT for tf in FX_TIMEFRAMES}
    intervals = [r["interval"] for r in server.requests]
    assert list(dict.fromkeys(intervals)) == ["1m", "1h", "1d"]  # 1m first
    assert {r["symbol"] for r in server.requests} == {FX_SYMBOL}
    heartbeat = await redis_client.hgetall(FX_SOURCE_KEY)
    assert float(heartbeat["ts"]) == pytest.approx(clock.time())
    assert heartbeat["last_market"] == FX_SYMBOL
    assert ctx.watchdog.registered() == []  # unregistered on stop


async def test_restart_after_downtime_repairs_the_gap_and_beats_again(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], redis_client: Redis
) -> None:
    clock = FakeClock(NOW)
    server = FakeBinanceKlines(clock)
    rest, http = make_rest(server, clock)

    async def daily_stored() -> bool:
        return "1d" in await counts(engine)

    async with http:
        await run_fx_loop(make_ctx(sessions, redis_client, clock), rest, until=daily_stored)
        before = await counts(engine)
        async with sessions() as session:
            fx = await fx_market(session)
        clock.advance(10 * 60)  # the ingestor was down for ten minutes

        async def gap_repaired() -> bool:
            return (await counts(engine)).get("1m") == before["1m"] + 10

        await run_fx_loop(make_ctx(sessions, redis_client, clock), rest, until=gap_repaired)

    after = await counts(engine)
    assert after["1m"] == before["1m"] + 10 == expected_count(Timeframe.M1, clock)
    assert after["1h"] == expected_count(Timeframe.H1, clock)  # 12:00 has not closed yet
    heartbeat = await redis_client.hgetall(FX_SOURCE_KEY)
    assert float(heartbeat["ts"]) == pytest.approx(clock.time())  # refreshed by the repaired 1m candles
    async with sessions() as session:
        assert await fx_market(session) == fx  # the restart reused the market

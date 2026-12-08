"""Candle storage, backfill and gap repair against the real database (Binance REST is faked)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.market.candles import Candle
from app.market.sync import CandleSync
from app.market.timeframes import Timeframe, close_time_for, floor_open_time
from app.models import candles
from app.repositories.market import MarketRef, active_markets, ms_to_dt, upsert_candles
from app.repositories.reference import seed_watchlist
from app.schemas.watchlist import load_watchlist
from tests.conftest import WATCHLIST_FILE

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 7, 20, 30, tzinfo=UTC)


def make_candle(symbol: str, timeframe: Timeframe, open_time: int, price: float = 100.0) -> Candle:
    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time_for(open_time, timeframe),
        open=price,
        high=price + 1,
        low=price - 1,
        close=price + 0.5,
        volume=10.0,
        quote_volume=1000.0,
        trades=5,
        taker_buy_base=4.0,
        taker_buy_quote=400.0,
    ).validate()


class FakeBinance:
    """Serves synthetic candles like GET /api/v3/klines, including the still-open current candle."""

    def __init__(self, clock: FakeClock, *, listed_at_ms: int = 0, missing: set[int] | None = None) -> None:
        self.clock = clock
        self.listed_at_ms = listed_at_ms
        self.missing = missing or set()
        self.requests: list[tuple[str, Timeframe, int, int]] = []

    async def klines(
        self, symbol: str, timeframe: Timeframe, *, start_ms: int, end_ms: int, limit: int = 1000
    ) -> list[Candle]:
        self.requests.append((symbol, timeframe, start_ms, end_ms))
        now_ms = int(self.clock.time() * 1000)
        current = floor_open_time(now_ms, timeframe)
        t = floor_open_time(max(start_ms, self.listed_at_ms), timeframe)
        if t < start_ms:
            t += timeframe.duration_ms
        result: list[Candle] = []
        while t <= min(end_ms, current) and len(result) < limit:
            if t not in self.missing:
                result.append(make_candle(symbol, timeframe, t))
            t += timeframe.duration_ms
        return result


@pytest.fixture
async def market(sessions: async_sessionmaker[AsyncSession]) -> MarketRef:
    async with sessions() as session, session.begin():
        await seed_watchlist(session, load_watchlist(WATCHLIST_FILE))
    async with sessions() as session:
        markets = await active_markets(session, "binance")
    assert [m.exchange_symbol for m in markets] == ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
    return markets[0]


@pytest.fixture
def now_clock() -> FakeClock:
    return FakeClock(NOW)


async def count(engine: AsyncEngine, market: MarketRef, timeframe: Timeframe) -> int:
    async with engine.connect() as connection:
        return (
            await connection.execute(
                select(func.count()).where(
                    candles.c.market_id == market.market_id, candles.c.timeframe == timeframe.value
                )
            )
        ).scalar_one()


def make_sync(
    source: FakeBinance, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> CandleSync:
    return CandleSync(rest=source, sessions=sessions, clock=clock, history_days={Timeframe.M1: 1})  # type: ignore[arg-type]


async def test_candles_table_is_a_compressed_hypertable(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT compression_enabled FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'candles'"
                )
            )
        ).one()
    assert row.compression_enabled is True


async def test_upsert_is_idempotent_and_later_values_win(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef
) -> None:
    open_time = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 60_000
    first = make_candle("BTCUSDT", Timeframe.M1, open_time, price=100.0)
    async with sessions() as session, session.begin():
        await upsert_candles(session, market.market_id, [first], source="rest")
        await upsert_candles(session, market.market_id, [replace(first, close=100.9)], source="ws")
    async with engine.connect() as connection:
        rows = (await connection.execute(select(candles.c.close, candles.c.source))).all()
    assert [tuple(r) for r in rows] == [(100.9, "ws")]


async def test_initial_backfill_stores_only_closed_candles(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    source = FakeBinance(now_clock)
    result = await make_sync(source, sessions, now_clock).sync(market, Timeframe.M1)
    expected = 24 * 60  # one day of 1m candles, up to and including the last closed one
    assert result.fetched == expected
    assert result.requests == 2  # 1000 per request
    assert await count(engine, market, Timeframe.M1) == expected
    async with engine.connect() as connection:
        newest = (await connection.execute(select(func.max(candles.c.open_time)))).scalar_one()
    assert newest == ms_to_dt(floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 60_000)


async def test_no_requests_when_nothing_is_missing(
    sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    source = FakeBinance(now_clock)
    sync = make_sync(source, sessions, now_clock)
    await sync.sync(market, Timeframe.M1)
    source.requests.clear()
    result = await sync.sync(market, Timeframe.M1)
    assert (result.requests, result.fetched, result.missing_before) == (0, 0, 0)


async def test_hole_before_newer_live_candles_is_repaired(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    source = FakeBinance(now_clock)
    sync = make_sync(source, sessions, now_clock)
    await sync.sync(market, Timeframe.M1)
    last_closed = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 60_000
    hole = (ms_to_dt(last_closed - 30 * 60_000), ms_to_dt(last_closed - 20 * 60_000))
    async with sessions() as session, session.begin():
        await session.execute(
            delete(candles).where(candles.c.open_time >= hole[0], candles.c.open_time < hole[1])
        )
    assert await count(engine, market, Timeframe.M1) == 24 * 60 - 10

    result = await sync.sync(market, Timeframe.M1)
    assert result.missing_before == 10
    assert await count(engine, market, Timeframe.M1) == 24 * 60


async def test_new_candles_after_time_passes(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    source = FakeBinance(now_clock)
    sync = make_sync(source, sessions, now_clock)
    await sync.sync(market, Timeframe.M1)
    now_clock.advance(5 * 60)
    result = await sync.sync(market, Timeframe.M1)
    assert result.fetched == 5
    assert result.requests == 1


async def test_exchange_gaps_are_not_requested_again(
    sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    last_closed = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 60_000
    outage = {last_closed - 100 * 60_000, last_closed - 99 * 60_000}
    source = FakeBinance(now_clock, missing=outage)
    sync = make_sync(source, sessions, now_clock)
    await sync.sync(market, Timeframe.M1)  # backfill: holes come from the exchange itself
    first_repair = await sync.sync(market, Timeframe.M1)
    assert first_repair.missing_before == 2
    assert first_repair.unfillable == 2
    source.requests.clear()
    assert (await sync.sync(market, Timeframe.M1)).requests == 0


async def test_live_candles_before_backfill_do_not_block_history(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    """Regression: the stream wrote candles first and the sync took them as the listing date."""
    last_closed = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 60_000
    live = [make_candle("BTCUSDT", Timeframe.M1, last_closed - i * 60_000) for i in range(3)]
    async with sessions() as session, session.begin():
        await upsert_candles(session, market.market_id, live, source="ws")
    await make_sync(FakeBinance(now_clock), sessions, now_clock).sync(market, Timeframe.M1)
    assert await count(engine, market, Timeframe.M1) == 24 * 60


async def test_interrupted_backfill_is_completed_on_next_process_start(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    """Regression: a crash mid-backfill left history ending months ago, older than the repair window."""
    last_closed = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 60_000
    history_start = last_closed - (24 * 60 - 1) * 60_000
    partial = [make_candle("BTCUSDT", Timeframe.M1, history_start + i * 60_000) for i in range(300)]
    async with sessions() as session, session.begin():
        await upsert_candles(session, market.market_id, partial, source="rest")
        await upsert_candles(
            session, market.market_id, [make_candle("BTCUSDT", Timeframe.M1, last_closed)], source="ws"
        )
    await make_sync(FakeBinance(now_clock), sessions, now_clock).sync(market, Timeframe.M1)
    assert await count(engine, market, Timeframe.M1) == 24 * 60


async def test_long_stream_outage_beyond_the_window_is_repaired(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    source = FakeBinance(now_clock)
    sync = make_sync(source, sessions, now_clock)
    await sync.sync(market, Timeframe.M1)
    now_clock.advance(20 * 3600)  # 1200 candles later, more than the 1000-candle window
    last_closed = floor_open_time(int(now_clock.time() * 1000), Timeframe.M1) - 60_000
    async with sessions() as session, session.begin():
        await upsert_candles(
            session, market.market_id, [make_candle("BTCUSDT", Timeframe.M1, last_closed)], source="ws"
        )
    await sync.sync(market, Timeframe.M1)
    async with engine.connect() as connection:
        newest_gap = (
            await connection.execute(
                text(
                    "SELECT count(*) FROM generate_series(:a, :b, interval '1 minute') AS t(ts) "
                    "WHERE NOT EXISTS (SELECT 1 FROM candles c "
                    "WHERE c.timeframe = '1m' AND c.open_time = t.ts)"
                ),
                {"a": ms_to_dt(last_closed - 1199 * 60_000), "b": ms_to_dt(last_closed)},
            )
        ).scalar_one()
    assert newest_gap == 0


async def test_restart_probes_pre_listing_history_without_reporting_gaps(
    sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    """Regression: the period before the listing date was reported as an exchange gap on every start."""
    listed_at = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 90 * 60_000
    source = FakeBinance(now_clock, listed_at_ms=listed_at)
    await make_sync(source, sessions, now_clock).sync(market, Timeframe.M1)
    restarted = make_sync(source, sessions, now_clock)  # new process: fresh in-memory state
    source.requests.clear()
    result = await restarted.sync(market, Timeframe.M1)
    assert result.requests == 1  # one probe for data older than the listing
    assert (result.fetched, result.missing_before, result.unfillable) == (0, 0, 0)


async def test_recently_listed_market_does_not_refetch_before_listing(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], market: MarketRef, now_clock: FakeClock
) -> None:
    listed_at = floor_open_time(int(NOW.timestamp() * 1000), Timeframe.M1) - 90 * 60_000
    source = FakeBinance(now_clock, listed_at_ms=listed_at)
    sync = make_sync(source, sessions, now_clock)
    await sync.sync(market, Timeframe.M1)
    assert await count(engine, market, Timeframe.M1) == 90
    source.requests.clear()
    assert (await sync.sync(market, Timeframe.M1)).requests == 0

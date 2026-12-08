"""IDR markets from Indodax: backfill, polling, NULL fields and the data source heartbeat (HTTP is faked)."""

from __future__ import annotations

import asyncio
import itertools
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.connectors.indodax.rest import IndodaxRestClient
from app.core.clock import FakeClock
from app.core.config import IngestorSettings
from app.core.resilience.circuit_breaker import CircuitBreaker, InMemoryCircuitStore
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.core.resilience.watchdog import Watchdog
from app.market.sync import CandleSync
from app.market.timeframes import Timeframe
from app.models import candles
from app.repositories.market import MarketRef, active_markets
from app.repositories.reference import seed_watchlist
from app.schemas.watchlist import load_watchlist
from app.services.ingestor import IDR_LOOPS, IDR_SOURCE_KEY, IngestorService
from tests.conftest import WATCHLIST_FILE
from tests.unit.test_indodax_connector import FakeIndodax

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 12, 30, 20, tzinfo=UTC)


@pytest.fixture
async def idr_markets(sessions: async_sessionmaker[AsyncSession]) -> list[MarketRef]:
    async with sessions() as session, session.begin():
        await seed_watchlist(session, load_watchlist(WATCHLIST_FILE))
    async with sessions() as session:
        return await active_markets(session, "indodax")


def make_client(server: FakeIndodax, clock: FakeClock) -> tuple[IndodaxRestClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return (
        IndodaxRestClient(
            http,
            base_url="https://indodax.test",
            bucket=TokenBucket("i", InMemoryBucketStore(), TokenBucketConfig(10_000, 1000), clock=clock),
            breaker=CircuitBreaker("indodax.rest", InMemoryCircuitStore(), clock=clock),
            clock=clock,
        ),
        http,
    )


async def series(engine: AsyncEngine, market: MarketRef, timeframe: Timeframe) -> list[Any]:
    async with engine.connect() as connection:
        return list(
            (
                await connection.execute(
                    select(candles)
                    .where(candles.c.market_id == market.market_id, candles.c.timeframe == timeframe.value)
                    .order_by(candles.c.open_time)
                )
            ).all()
        )


async def test_watchlist_has_an_idr_market_per_asset(idr_markets: list[MarketRef]) -> None:
    assert [m.exchange_symbol for m in idr_markets] == ["BTCIDR", "ETHIDR", "SOLIDR", "BNBIDR", "XRPIDR"]


async def test_backfill_and_polling_store_complete_series_with_null_extras(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], idr_markets: list[MarketRef]
) -> None:
    clock = FakeClock(NOW)
    server = FakeIndodax(clock)
    client, http = make_client(server, clock)
    sync = CandleSync(rest=client, sessions=sessions, clock=clock, history_days={Timeframe.M1: 2})
    market = idr_markets[0]
    async with http:
        first = await sync.sync(market, Timeframe.M1)
        assert first.fetched == 2 * 24 * 60
        clock.advance(3 * 60)
        later = await sync.sync(market, Timeframe.M1)
    assert later.fetched == 3
    stored = await series(engine, market, Timeframe.M1)
    assert len(stored) == 2 * 24 * 60 + 3
    times = [r.open_time for r in stored]
    assert all((b - a).total_seconds() == 60 for a, b in itertools.pairwise(times))  # no holes
    assert {(r.quote_volume, r.trades, r.taker_buy_base, r.taker_buy_quote) for r in stored} == {(None,) * 4}
    assert any(r.volume == 0 for r in stored)  # zero-volume bars are kept: they are real periods
    assert {r.source for r in stored} == {"rest"}


async def test_idr_loop_refreshes_the_source_heartbeat_when_new_1m_candles_arrive(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    idr_markets: list[MarketRef],
) -> None:
    clock = FakeClock(NOW)
    server = FakeIndodax(clock, listed_at_s=int(NOW.timestamp()) - 3 * 86_400)
    client, http = make_client(server, clock)
    ctx = SimpleNamespace(
        session_factory=sessions,
        redis=redis_client,
        clock=clock,
        watchdog=Watchdog(clock),
        stopping=asyncio.Event(),
    )
    service = IngestorService(IngestorSettings())
    async with http:
        tasks = [
            asyncio.create_task(
                service._idr_loop(
                    ctx,  # type: ignore[arg-type]
                    CandleSync(rest=client, sessions=sessions, clock=clock),
                    idr_markets[:2],
                    timeframes=timeframes,
                    loop=loop,
                )
            )
            for loop, timeframes in IDR_LOOPS
        ]
        for _ in range(400):  # until the first round reaches the last timeframe (1d)
            async with engine.connect() as connection:
                daily = (
                    await connection.execute(select(func.count()).where(candles.c.timeframe == "1d"))
                ).scalar_one()
            if daily or any(t.done() for t in tasks):
                break
            await asyncio.sleep(0.05)
        ctx.stopping.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
    heartbeat = await redis_client.hgetall(IDR_SOURCE_KEY)
    assert float(heartbeat["ts"]) == pytest.approx(clock.time())
    assert heartbeat["last_market"] in {"BTCIDR", "ETHIDR"}
    async with engine.connect() as connection:
        timeframes = set((await connection.execute(select(candles.c.timeframe).distinct())).scalars().all())
    assert timeframes == {"1m", "5m", "15m", "1h", "4h", "1d"}  # 1w is not collected from Indodax
    assert set(ctx.watchdog.registered()) == set()  # both loops unregistered on stop

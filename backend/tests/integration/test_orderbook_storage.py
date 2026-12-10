"""Order book snapshot storage and the ingestor's sampling/snapshot steps against the real database."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import IngestorSettings
from app.core.resilience.backoff import TransientError
from app.core.resilience.watchdog import Watchdog
from app.market.books import LatestBooks
from app.market.orderbook import BookValidationError, OrderBook, book_metrics, parse_depth
from app.models import orderbook_snapshots
from app.repositories.market import BookSnapshot, MarketRef, insert_book_snapshots
from app.services.ingestor import BOOK_SOURCE_KEY, IngestorService
from tests.unit.test_orderbook import WS_DEPTH, ladder

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 7, 20, 30, tzinfo=UTC)


def make_ctx(sessions: async_sessionmaker[AsyncSession], redis: Redis, clock: FakeClock) -> Any:
    watchdog = Watchdog(clock)
    watchdog.register("depth_snapshot", 900)
    return SimpleNamespace(
        session_factory=sessions, redis=redis, clock=clock, watchdog=watchdog, stopping=asyncio.Event()
    )


async def rows(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as connection:
        return list(
            (
                await connection.execute(
                    select(orderbook_snapshots).order_by(
                        orderbook_snapshots.c.source, orderbook_snapshots.c.market_id
                    )
                )
            ).all()
        )


async def test_orderbook_snapshots_is_a_compressed_hypertable_with_retention(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        compressed = (
            await connection.execute(
                text(
                    "SELECT compression_enabled FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'orderbook_snapshots'"
                )
            )
        ).scalar_one()
        retention = (
            await connection.execute(
                text(
                    "SELECT config->>'drop_after' FROM timescaledb_information.jobs "
                    "WHERE proc_name = 'policy_retention' AND hypertable_name = 'orderbook_snapshots'"
                )
            )
        ).scalar_one()
    assert compressed is True
    assert retention == "90 days"


async def test_insert_is_idempotent_and_keeps_unknown_depth_as_null(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    book = parse_depth("BTCUSDT", ladder(47_900.0, 0.001, 20))
    snapshot = BookSnapshot(
        market_id=markets[0].market_id,
        ts=NOW,
        source="ws",
        last_update_id=book.last_update_id,
        metrics=book_metrics(book, requested_levels=20),
    )
    async with sessions() as session, session.begin():
        assert await insert_book_snapshots(session, [snapshot]) == 1
        assert await insert_book_snapshots(session, [snapshot]) == 0
    [row] = await rows(engine)
    assert row.bid_levels == 20
    assert row.bid_depth_1pct is None  # 20 levels 0.001% apart do not reach 1%
    assert row.spread_bps == pytest.approx(snapshot.metrics.spread_bps)


async def test_book_samples_store_fresh_books_once_and_refresh_the_source_heartbeat(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    markets: list[MarketRef],
) -> None:
    clock = FakeClock(NOW)
    ctx = make_ctx(sessions, redis_client, clock)
    books = LatestBooks(clock, max_age_s=10)
    books.update(parse_depth("BTCUSDT", WS_DEPTH))
    books.update(parse_depth("XRPUSDT", ladder(0.8, 0.01, 20)))
    books.update(parse_depth("DOGEUSDT", ladder(0.1, 0.01, 20)))  # not on the watchlist: ignored
    service = IngestorService(IngestorSettings())
    by_symbol = {m.exchange_symbol: m for m in markets}

    assert await service._store_book_samples(ctx, by_symbol, books) == 2
    # The same books again (stream delivered nothing new): no duplicate rows.
    assert await service._store_book_samples(ctx, by_symbol, books) == 0
    heartbeat = await redis_client.hgetall(BOOK_SOURCE_KEY)
    assert float(heartbeat["ts"]) == pytest.approx(clock.time())
    assert heartbeat["markets"] == "2"

    clock.advance(11)  # stream stalled: books are stale, nothing is written and the heartbeat ages
    await redis_client.delete(BOOK_SOURCE_KEY)
    assert await service._store_book_samples(ctx, by_symbol, books) == 0
    assert await redis_client.hgetall(BOOK_SOURCE_KEY) == {}
    assert {r.source for r in await rows(engine)} == {"ws"}


class FakeDepthRest:
    def __init__(self, books: dict[str, OrderBook | Exception]) -> None:
        self.books = books
        self.requests: list[tuple[str, int]] = []

    async def depth(self, symbol: str, *, limit: int) -> OrderBook:
        self.requests.append((symbol, limit))
        outcome = self.books[symbol]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def test_depth_round_stores_deep_snapshots_and_adapts_their_size(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    markets: list[MarketRef],
) -> None:
    clock = FakeClock(NOW)
    ctx = make_ctx(sessions, redis_client, clock)
    rest = FakeDepthRest(
        {
            "BTCUSDT": parse_depth("BTCUSDT", ladder(47_900.0, 0.0012, 1000)),  # 1000 levels reach 1.2%
            "ETHUSDT": TransientError("timeout"),
            "SOLUSDT": BookValidationError("crossed"),
            "BNBUSDT": parse_depth("BNBUSDT", ladder(450.0, 0.01, 1000)),  # reaches 10%
            "XRPUSDT": parse_depth("XRPUSDT", ladder(0.8, 0.01, 300)),  # whole book
        }
    )
    service = IngestorService(IngestorSettings())
    await service._depth_round(ctx, rest, markets, "depth_snapshot")  # type: ignore[arg-type]

    stored = {r.market_id: r for r in await rows(engine)}
    by_id = {m.market_id: m.exchange_symbol for m in markets}
    assert sorted(by_id[i] for i in stored) == ["BNBUSDT", "BTCUSDT", "XRPUSDT"]
    btc = next(r for r in stored.values() if by_id[r.market_id] == "BTCUSDT")
    assert btc.source == "rest"
    assert btc.bid_depth_1pct is not None
    assert btc.bid_depth_2pct is None
    xrp = next(r for r in stored.values() if by_id[r.market_id] == "XRPUSDT")
    assert xrp.bid_depth_2pct is not None  # fewer levels than requested: the whole side is known
    assert service._depth_limits == {"BTCUSDT": 5000, "BNBUSDT": 1000, "XRPUSDT": 1000}

    rest.requests.clear()
    clock.advance(300)
    await service._depth_round(ctx, rest, markets, "depth_snapshot")  # type: ignore[arg-type]
    assert dict(rest.requests)["BTCUSDT"] == 5000
    assert dict(rest.requests)["ETHUSDT"] == 1000


async def test_depth_round_stops_and_pauses_when_binance_sends_retry_after(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    """R12: after HTTP 429 with Retry-After, no more snapshot requests until that time has passed."""
    clock = FakeClock(NOW)
    ctx = make_ctx(sessions, redis_client, clock)
    limited = TransientError("binance /api/v3/depth: HTTP 429 (rate limited)", retry_after_s=120.0)
    rest = FakeDepthRest(dict.fromkeys((m.exchange_symbol for m in markets), limited))
    service = IngestorService(IngestorSettings())
    await service._depth_round(ctx, rest, markets, "depth_snapshot")  # type: ignore[arg-type]
    assert len(rest.requests) == 1  # the round stopped at the first 429
    assert service._depth_paused_until == clock.monotonic() + 120.0

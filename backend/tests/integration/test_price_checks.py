"""Cross-source price check against the real database and Redis (OKX and CoinGecko are faked)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.analysis.engine import AlertEngine
from app.connectors.coingecko.rest import AggregatePrice
from app.connectors.okx.rest import OkxRequestError, Quote
from app.core.clock import FakeClock
from app.core.config import AnalysisSettings
from app.core.resilience.backoff import TransientError
from app.market.books import LatestBooks
from app.market.crosscheck import make_check
from app.market.orderbook import parse_depth
from app.market.price_checker import COINGECKO_SOURCE_KEY, OKX_SOURCE_KEY, PriceChecker
from app.market.timeframes import Timeframe
from app.models import Alert, price_checks
from app.repositories.market import MarketRef, coingecko_ids, insert_price_checks, latest_price_checks
from tests.integration.test_market_alerts_flow import EVENT_MS, M5, seed_spike
from tests.unit.test_orderbook import ladder

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 9, 2, 0, 15, tzinfo=UTC)


class FakeOkx:
    def __init__(self, mids: dict[str, float | Exception]) -> None:
        self.mids = mids
        self.requests: list[str] = []

    async def ticker(self, inst_id: str) -> Quote:
        self.requests.append(inst_id)
        outcome = self.mids[inst_id]
        if isinstance(outcome, Exception):
            raise outcome
        return Quote(bid=outcome * 0.99999, ask=outcome * 1.00001, ts_ms=0)


class FakeGecko:
    def __init__(self, prices: dict[str, AggregatePrice] | Exception) -> None:
        self.prices = prices
        self.calls = 0

    async def simple_price(self, ids: list[str]) -> dict[str, AggregatePrice]:
        self.calls += 1
        if isinstance(self.prices, Exception):
            raise self.prices
        return self.prices


def make_checker(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    clock: FakeClock,
    markets: list[MarketRef],
    ids: dict[str, str],
    okx: FakeOkx,
    gecko: FakeGecko,
) -> tuple[PriceChecker, LatestBooks]:
    books = LatestBooks(clock, max_age_s=10)
    checker = PriceChecker(
        sessions=sessions,
        redis=redis,
        clock=clock,
        okx=okx,
        coingecko=gecko,
        markets=markets,
        books=books,
        coingecko_ids=ids,
    )
    return checker, books


async def stored(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as connection:
        return list((await connection.execute(select(price_checks).order_by(price_checks.c.source))).all())


async def test_price_checks_is_a_hypertable_with_retention(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        retention = (
            await connection.execute(
                text(
                    "SELECT config->>'drop_after' FROM timescaledb_information.jobs "
                    "WHERE proc_name = 'policy_retention' AND hypertable_name = 'price_checks'"
                )
            )
        ).scalar_one()
    assert retention == "90 days"


async def test_round_compares_fresh_binance_books_with_okx_and_coingecko(
    engine: AsyncEngine,
    sessions: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    markets: list[MarketRef],
) -> None:
    clock = FakeClock(NOW)
    async with sessions() as session:
        ids = await coingecko_ids(session)
    assert ids["BTC"] == "bitcoin"
    okx = FakeOkx(
        {
            "BTC-USDT": 47_900.0 * 1.0001,  # +1 bps
            "ETH-USDT": 1_455.0 * 1.009,  # +90 bps: divergent
            "SOL-USDT": TransientError("timeout"),
            "BNB-USDT": OkxRequestError("unknown instrument"),
            "XRP-USDT": 0.8,
        }
    )
    tether = AggregatePrice(usd=0.9995, updated_at_s=int(NOW.timestamp()) - 30)
    gecko = FakeGecko(
        {
            "tether": tether,
            "bitcoin": AggregatePrice(usd=47_900.0 * 0.9995, updated_at_s=int(NOW.timestamp()) - 30),
            "ethereum": AggregatePrice(usd=1_455.0, updated_at_s=int(NOW.timestamp()) - 3600),  # stale
        }
    )
    checker, books = make_checker(sessions, redis_client, clock, markets, ids, okx, gecko)
    books.update(parse_depth("BTCUSDT", ladder(47_900.0, 0.001, 20)))
    books.update(parse_depth("ETHUSDT", ladder(1_455.0, 0.001, 20)))
    books.update(parse_depth("SOLUSDT", ladder(60.0, 0.001, 20)))
    books.update(parse_depth("BNBUSDT", ladder(450.0, 0.001, 20)))
    # No XRP book: no reference price, so XRP is not compared at all.

    checks = await checker.run_round(coingecko_due=True)
    by_key = {(c.source, c.market_id): c for c in checks}
    btc, eth = markets[0].market_id, markets[1].market_id
    assert set(by_key) == {("okx", btc), ("okx", eth), ("coingecko", btc)}
    assert by_key[("okx", btc)].deviation_bps == pytest.approx(1.0, abs=0.01)
    assert not by_key[("okx", btc)].divergent
    assert by_key[("okx", eth)].divergent
    assert by_key[("coingecko", btc)].deviation_bps == pytest.approx(0.0, abs=0.01)  # USD converted to USDT
    # R6: OKX is asked for XRP too (heartbeat), but without a Binance reference nothing is compared.
    assert "XRP-USDT" in okx.requests
    assert len(await stored(engine)) == 3
    assert (await redis_client.hgetall(OKX_SOURCE_KEY))["markets"] == "3"
    assert await redis_client.hget(COINGECKO_SOURCE_KEY, "ts") is not None

    # Next round: CoinGecko not due, books stale, OKX still answering. Its heartbeat stays fresh (R6), but
    # nothing is stored because there is no Binance reference.
    clock.advance(30)
    await redis_client.delete(OKX_SOURCE_KEY)
    assert await checker.run_round(coingecko_due=False) == []
    assert gecko.calls == 1
    assert (await redis_client.hgetall(OKX_SOURCE_KEY))["markets"] == "3"
    assert len(await stored(engine)) == 3

    # OKX down as well: no heartbeat.
    await redis_client.delete(OKX_SOURCE_KEY)
    okx.mids = dict.fromkeys(okx.mids, TransientError("down"))
    assert await checker.run_round(coingecko_due=False) == []
    assert await redis_client.hgetall(OKX_SOURCE_KEY) == {}


async def test_coingecko_freshness_empty_answers_and_watchdog_beats(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    clock = FakeClock(NOW)
    async with sessions() as session:
        ids = await coingecko_ids(session)
    now_s = int(NOW.timestamp())
    gecko = FakeGecko(
        {
            "tether": AggregatePrice(usd=1.0, updated_at_s=now_s - 10),
            "bitcoin": AggregatePrice(usd=47_900.0, updated_at_s=now_s - 90),  # R5: older than 60 s
        }
    )
    okx = FakeOkx(dict.fromkeys(["BTC-USDT", "ETH-USDT", "SOL-USDT", "BNB-USDT", "XRP-USDT"], 1.0))
    checker, books = make_checker(sessions, redis_client, clock, markets, ids, okx, gecko)
    beats: list[int] = []
    checker.beat = lambda: beats.append(1)
    books.update(parse_depth("BTCUSDT", ladder(47_900.0, 0.001, 20)))
    checks = await checker.run_round(coingecko_due=True)
    assert [c.source for c in checks] == ["okx"]  # the 90-second-old CoinGecko price is not compared
    assert len(beats) >= len(markets)  # R13: one beat per market at least
    # R10: an empty CoinGecko answer does not refresh its heartbeat.
    await redis_client.delete(COINGECKO_SOURCE_KEY)
    checker.coingecko = FakeGecko({})
    await checker.run_round(coingecko_due=True)
    assert await redis_client.hgetall(COINGECKO_SOURCE_KEY) == {}


async def test_alert_is_downgraded_when_binance_diverges_from_okx(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    await seed_spike(sessions, btc, seed=3)
    decided_at = datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 10, UTC)
    async with sessions() as session, session.begin():
        await insert_price_checks(
            session,
            [
                make_check(btc.market_id, source="okx", ts=decided_at - timedelta(seconds=20),
                           price=48_000, reference_price=47_500, typical_spread_bps=0.01),  # +105 bps
                make_check(btc.market_id, source="coingecko", ts=decided_at - timedelta(hours=1),
                           price=47_500, reference_price=47_500, typical_spread_bps=0.01),  # too old
            ],
        )  # fmt: skip
        found = await latest_price_checks(
            session,
            btc.market_id,
            since={
                "okx": decided_at - timedelta(seconds=120),
                "coingecko": decided_at - timedelta(seconds=900),
            },
        )
    assert set(found) == {"okx"}

    engine = AlertEngine(sessions=sessions, clock=FakeClock(decided_at), settings=AnalysisSettings())
    await engine.on_candle(btc, Timeframe.M5, EVENT_MS)
    async with sessions() as session:
        volume = (await session.execute(select(Alert).where(Alert.kind == "volume_anomaly"))).scalar_one()
    # HIGH on its own, lowered to MODERATE by the divergence; shadow mode then holds it back.
    assert (volume.severity, volume.status) == ("MODERATE", "SHADOW")
    assert volume.confirmation is not None
    cross = volume.confirmation["cross_check"]
    assert cross["divergent"] == ["okx"]
    assert cross["downgraded_from"] == "HIGH"
    assert set(cross["sources"]) == {"okx"}

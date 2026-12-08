"""Alert engine against the real database and Redis: detect, confirm, gate, publish, idempotency."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.engine import AlertEngine
from app.core.bus import ENVELOPE_FIELD, StreamPublisher
from app.core.clock import FakeClock
from app.core.config import AnalysisSettings
from app.core.events import EventEnvelope, Streams
from app.market.candles import Candle
from app.market.timeframes import MINUTE_MS, WEEK_MS, Timeframe, close_time_for, floor_open_time
from app.models import Alert
from app.repositories.market import MarketRef, active_markets, ms_to_dt, upsert_candles
from app.repositories.reference import seed_watchlist
from app.schemas.watchlist import load_watchlist
from tests.conftest import WATCHLIST_FILE

pytestmark = pytest.mark.integration

M5 = 5 * MINUTE_MS
# Second 5m candle of a 15m candle, so the 15m candle closes 5 minutes after it.
EVENT_MS = (
    floor_open_time(int(datetime(2026, 12, 8, 7, 0, tzinfo=UTC).timestamp() * 1000), Timeframe.M15) + M5
)


def candle(timeframe: Timeframe, open_time: int, open_: float, close: float, volume: float) -> Candle:
    return Candle(
        symbol="BTCUSDT",
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time_for(open_time, timeframe),
        open=open_,
        high=max(open_, close) * 1.0001,
        low=min(open_, close) * 0.9999,
        close=close,
        volume=volume,
        quote_volume=volume * close,
        trades=10,
        taker_buy_base=volume / 2,
        taker_buy_quote=volume * close / 2,
    ).validate()


async def seed_spike(sessions: async_sessionmaker[AsyncSession], market: MarketRef, *, seed: int) -> None:
    """8 weeks of quiet 5m history and one sharp, heavy candle at EVENT_MS."""
    rng = random.Random(seed)
    rows, price = [], 47_000.0
    for t in range(EVENT_MS - 8 * WEEK_MS - 2 * 3_600_000, EVENT_MS, M5):
        nxt = price * math.exp(rng.gauss(0, 0.0008))
        rows.append(candle(Timeframe.M5, t, price, nxt, 20 + rng.random() * 10))
        price = nxt
    rows.append(candle(Timeframe.M5, EVENT_MS, price, price * 1.02, 400.0))  # +2%, about 16x volume
    async with sessions() as session, session.begin():
        await upsert_candles(session, market.market_id, rows, source="rest")


@pytest.fixture
async def markets(sessions: async_sessionmaker[AsyncSession]) -> list[MarketRef]:
    async with sessions() as session, session.begin():
        await seed_watchlist(session, load_watchlist(WATCHLIST_FILE))
    async with sessions() as session:
        return await active_markets(session, "binance")


@pytest.fixture
async def market(sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]) -> MarketRef:
    await seed_spike(sessions, markets[0], seed=3)
    return markets[0]


def make_engine(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock, **settings: object
) -> AlertEngine:
    return AlertEngine(sessions=sessions, clock=clock, settings=AnalysisSettings(**settings))  # type: ignore[arg-type]


async def alerts(sessions: async_sessionmaker[AsyncSession]) -> dict[str, Alert]:
    async with sessions() as session:
        return {a.kind: a for a in (await session.execute(select(Alert))).scalars().all()}


async def test_detect_confirm_gate_and_publish_once(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, market: MarketRef
) -> None:
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 10, UTC))
    engine = make_engine(sessions, clock)
    await engine.on_candle(market, Timeframe.M5, EVENT_MS)
    await engine.on_candle(market, Timeframe.M5, EVENT_MS)  # redelivered event: evaluated once

    found = await alerts(sessions)
    assert set(found) == {"price_movement", "volume_anomaly"}
    price, volume = found["price_movement"], found["volume_anomaly"]
    assert (price.status, price.direction, price.severity) == ("PENDING", "up", "EXTREME")
    assert price.metrics["pair"] == "BTC/USDT"
    # The same candle moved the price, so the volume spike is confirmed at once.
    assert volume.status == "SENT"
    assert volume.confirmation is not None
    assert volume.confirmation["by"] == "price"
    assert volume.metrics["samples"] >= 100

    # The 15m candle containing the move closes up: the price alert is confirmed and passes the gate.
    fifteen = floor_open_time(EVENT_MS, Timeframe.M15)
    clock.advance(5 * 60)
    async with sessions() as session, session.begin():
        await upsert_candles(
            session, market.market_id, [candle(Timeframe.M15, fifteen, 47_000, 48_000, 900)], source="ws"
        )
    await engine.on_candle(market, Timeframe.M15, fifteen)
    price = (await alerts(sessions))["price_movement"]
    assert price.status == "SENT"
    assert price.confirmation is not None
    assert price.confirmation["timeframe"] == "15m"

    publisher = StreamPublisher(redis_client)
    assert (
        await engine.publish_decided(publisher, producer="analysis") == 1
    )  # the price alert is not settled yet
    clock.advance(20)
    assert await engine.publish_decided(publisher, producer="analysis") == 1
    assert await engine.publish_decided(publisher, producer="analysis") == 0
    entries = await redis_client.xrange(Streams.ALERTS_OUTBOX)
    envelopes = [EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD]) for _, fields in entries]
    assert {e.event_id for e in envelopes} == {price.notification_event_id, volume.notification_event_id}
    assert {e.payload["kind"] for e in envelopes} == {"price_movement", "volume_anomaly"}
    assert all(e.correlation_id in (price.id, volume.id) for e in envelopes)


async def test_pairs_spiking_on_the_same_candle_share_one_message(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    btc, eth = markets[0], markets[1]
    await seed_spike(sessions, btc, seed=3)
    await seed_spike(sessions, eth, seed=4)
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 10, UTC))
    engine = make_engine(sessions, clock, max_push_per_hour=1)
    await engine.on_candle(btc, Timeframe.M5, EVENT_MS)
    await engine.on_candle(eth, Timeframe.M5, EVENT_MS)
    async with sessions() as session:
        volume = (await session.execute(select(Alert).where(Alert.kind == "volume_anomaly"))).scalars().all()
    # The budget of one push per hour counts messages: ETH joins the BTC message instead of being dropped.
    assert sorted((a.asset, a.status) for a in volume) == [("BTC", "SENT"), ("ETH", "SENT")]

    clock.advance(20)
    publisher = StreamPublisher(redis_client)
    assert await engine.publish_decided(publisher, producer="analysis") == 1
    [(_, fields)] = await redis_client.xrange(Streams.ALERTS_OUTBOX)
    envelope = EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD])
    assert [a["asset"] for a in envelope.payload["data"]["alerts"]] == ["BTC", "ETH"]
    async with sessions() as session:
        published = (
            await session.execute(select(Alert.published_at).where(Alert.kind == "volume_anomaly"))
        ).all()
    assert all(row.published_at is not None for row in published)


async def test_cooldown_shadow_mode_and_stale_candles(
    sessions: async_sessionmaker[AsyncSession], market: MarketRef
) -> None:
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 10, UTC))
    # Without the price confirmation shortcut both alerts would wait; here only volume matters.
    engine = make_engine(sessions, clock, shadow_mode=True)
    await engine.on_candle(market, Timeframe.M5, EVENT_MS)
    first = (await alerts(sessions))["volume_anomaly"]
    assert first.status == "SENT"

    # A second spike on the next candle, same severity, inside the 30-minute HIGH cooldown.
    async with sessions() as session, session.begin():
        await upsert_candles(
            session,
            market.market_id,
            [
                candle(
                    Timeframe.M5, EVENT_MS + M5, first.metrics["close"], first.metrics["close"] * 1.02, 400.0
                )
            ],
            source="ws",
        )
    clock.advance(5 * 60)
    await engine.on_candle(market, Timeframe.M5, EVENT_MS + M5)
    async with sessions() as session:
        rows = (
            (
                await session.execute(
                    select(Alert).where(Alert.kind == "volume_anomaly").order_by(Alert.candle_open_time)
                )
            )
            .scalars()
            .all()
        )
    assert [r.status for r in rows] == ["SENT", "SUPPRESSED"]
    assert "cooldown" in (rows[1].suppression_reason or "")

    # Backlog replayed long after the fact: no new candidates.
    late = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 3600, UTC))
    async with sessions() as session, session.begin():
        await session.execute(Alert.__table__.delete())
    await make_engine(sessions, late).on_candle(market, Timeframe.M5, EVENT_MS)
    assert await alerts(sessions) == {}


async def test_candidate_without_its_confirming_candle_expires(
    sessions: async_sessionmaker[AsyncSession], market: MarketRef
) -> None:
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 10, UTC))
    engine = make_engine(sessions, clock, confirm_grace_s=600)
    await engine.on_candle(market, Timeframe.M5, EVENT_MS)
    assert (await alerts(sessions))["price_movement"].status == "PENDING"
    clock.advance(5 * 60 + 300)  # 15m close + 5 minutes: still inside the grace period
    assert await engine.expire() == 0
    clock.advance(600)
    assert await engine.expire() == 1
    price = (await alerts(sessions))["price_movement"]
    assert price.status == "SUPPRESSED"
    assert price.suppression_reason == "confirmation candle not received"
    assert price.decided_at == ms_to_dt(int(clock.time() * 1000))

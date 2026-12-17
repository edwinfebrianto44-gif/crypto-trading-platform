"""R14 against the real database and Redis: candles the gap repair fills in are announced on
``md.kline.closed`` with ``repaired: true`` and analysed like stream candles; the alert engine's stale rule
still applies."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.engine import AlertEngine
from app.core.bus import ENVELOPE_FIELD, StreamPublisher
from app.core.clock import FakeClock
from app.core.config import AnalysisSettings, IngestorSettings
from app.core.events import EventEnvelope, EventTypes, Streams
from app.market.candles import Candle
from app.market.sync import CandleSync
from app.market.timeframes import MINUTE_MS, WEEK_MS, Timeframe, close_time_for, floor_open_time
from app.models import Alert
from app.repositories.market import MarketRef, upsert_candles
from app.services.ingestor import IngestorService

pytestmark = pytest.mark.integration

# The analysis kline_consumer does not pass ``repaired`` yet (app/services/analysis.py is lead-owned); the
# tests call AlertEngine.on_candle the way it should (``handle``).

M5 = 5 * MINUTE_MS
# Second 5m candle of a 15m candle (its confirming 15m closes 5 minutes later).
EVENT_MS = (
    floor_open_time(int(datetime(2026, 12, 8, 7, 0, tzinfo=UTC).timestamp() * 1000), Timeframe.M15) + M5
)


def candle(open_time: int, open_: float, close: float, volume: float) -> Candle:
    return Candle(
        symbol="BTCUSDT",
        timeframe=Timeframe.M5,
        open_time=open_time,
        close_time=close_time_for(open_time, Timeframe.M5),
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


class Rest:
    """Binance REST stand-in: the candles in range, in order."""

    def __init__(self, candles: list[Candle]) -> None:
        self.candles = candles

    async def klines(self, symbol: str, timeframe: Timeframe, *, start_ms: int, end_ms: int) -> list[Candle]:
        return [c for c in self.candles if start_ms <= c.open_time <= end_ms][:1000]


async def seed_history(sessions: async_sessionmaker[AsyncSession], market: MarketRef) -> list[Candle]:
    """8 weeks of quiet 5m candles stored up to EVENT_MS; returns the candles from EVENT_MS on (not stored):
    a sharp, heavy candle at EVENT_MS and quiet ones after it."""
    rng = random.Random(3)
    stored, price = [], 47_000.0
    for t in range(EVENT_MS - 8 * WEEK_MS - 2 * 3_600_000, EVENT_MS, M5):
        nxt = price * math.exp(rng.gauss(0, 0.0008))
        stored.append(candle(t, price, nxt, 20 + rng.random() * 10))
        price = nxt
    async with sessions() as session, session.begin():
        await upsert_candles(session, market.market_id, stored, source="ws")
    later = [candle(EVENT_MS, price, price * 1.02, 400.0)]  # +2%, about 16x volume
    for i in range(1, 30):
        later.append(candle(EVENT_MS + i * M5, later[-1].close, later[-1].close, 25.0))
    return later


def repairing_sync(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock, rest: Rest
) -> CandleSync:
    """CandleSync wired like the ingestor: its stored-candle hook publishes the repaired events."""
    ctx = SimpleNamespace(clock=clock, publisher=StreamPublisher(redis_client), service_name="ingestor")
    hook = IngestorService(IngestorSettings())._repaired_event_hook(ctx)  # type: ignore[arg-type]
    return CandleSync(
        rest=rest, sessions=sessions, clock=clock, history_days={Timeframe.M5: 1}, on_stored=hook
    )


async def kline_events(redis_client: Redis) -> list[EventEnvelope]:
    entries = await redis_client.xrange(Streams.MD_KLINE_CLOSED)
    return [EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD]) for _, fields in entries]


async def handle(engine: AlertEngine, market: MarketRef, payload: dict[str, Any]) -> None:
    """What the analysis ``kline_consumer`` does with an event (it passes ``repaired`` through)."""
    await engine.on_candle(
        market,
        Timeframe(payload["timeframe"]),
        int(payload["open_time"]),
        repaired=bool(payload.get("repaired", False)),
    )


async def alerts(sessions: async_sessionmaker[AsyncSession]) -> dict[str, Alert]:
    async with sessions() as session:
        return {a.kind: a for a in (await session.execute(select(Alert))).scalars().all()}


async def test_a_candle_missed_during_a_reconnect_is_announced_and_analysed(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    market = markets[0]
    later = await seed_history(sessions, market)
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 40, UTC))  # the spike closed 40 s ago
    sync = repairing_sync(sessions, redis_client, clock, Rest(later))
    result = await sync.sync(market, Timeframe.M5)
    assert (result.missing_before, result.fetched) == (1, 1)

    [event] = await kline_events(redis_client)
    assert (event.type, event.producer) == (EventTypes.KLINE_CLOSED, "ingestor")
    assert event.payload == {
        "market_id": market.market_id,
        "symbol": "BTCUSDT",
        "timeframe": "5m",
        "open_time": EVENT_MS,
        "close": later[0].close,
        "volume": 400.0,
        "repaired": True,
    }
    # A second repair pass finds nothing missing and announces nothing.
    await sync.sync(market, Timeframe.M5)
    assert len(await kline_events(redis_client)) == 1

    engine = AlertEngine(sessions=sessions, clock=clock, settings=AnalysisSettings())
    await handle(engine, market, event.payload)
    found = await alerts(sessions)
    assert set(found) == {"price_movement", "volume_anomaly"}
    assert all(a.metrics["repaired"] is True for a in found.values())
    assert found["price_movement"].status == "PENDING"
    assert found["volume_anomaly"].status == "SENT"
    await handle(engine, market, event.payload)  # redelivered: evaluated once
    async with sessions() as session:
        assert len((await session.execute(select(Alert.id))).all()) == 2


async def test_a_repaired_candle_past_the_stale_rule_is_announced_but_not_alerted(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    market = markets[0]
    later = await seed_history(sessions, market)
    # The stream was down for half an hour: the spike and the six candles after it are repaired.
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 30 * 60 + 20, UTC))
    result = await repairing_sync(sessions, redis_client, clock, Rest(later)).sync(market, Timeframe.M5)
    assert result.fetched == 7

    events = await kline_events(redis_client)
    assert [e.payload["open_time"] for e in events] == [EVENT_MS + i * M5 for i in range(7)]
    assert all(e.payload["repaired"] is True for e in events)
    engine = AlertEngine(sessions=sessions, clock=clock, settings=AnalysisSettings())
    await handle(engine, market, events[0].payload)
    assert await alerts(sessions) == {}  # closed 30 minutes ago: past ALERT_STALE_AFTER_S (15 min)


async def test_repaired_candles_older_than_the_max_age_are_not_announced(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    market = markets[0]
    later = await seed_history(sessions, market)
    # 2 h 25 min after the spike closed: all 30 candles from the spike on are repaired.
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 2 * 3600 + 25 * 60 + 20, UTC))
    result = await repairing_sync(sessions, redis_client, clock, Rest(later)).sync(market, Timeframe.M5)
    assert result.fetched == len(later) == 30

    events = await kline_events(redis_client)
    max_age_ms = IngestorSettings().repaired_event_max_age_s * 1000
    now_ms = clock.time() * 1000
    expected = [c.open_time for c in later if now_ms - (c.open_time + M5) <= max_age_ms]
    assert [e.payload["open_time"] for e in events] == expected
    assert len(expected) == 24
    assert EVENT_MS not in expected  # closed 2 h 25 min ago: beyond INGEST_REPAIRED_EVENT_MAX_AGE_S (2 h)

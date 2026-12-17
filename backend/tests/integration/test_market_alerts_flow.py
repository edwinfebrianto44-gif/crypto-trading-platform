"""Alert engine against the real database and Redis: detect, confirm, gate, publish, idempotency."""

from __future__ import annotations

import math
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.detectors import DETECTOR_VERSION
from app.analysis.engine import SETTLE_S, AlertEngine, group_event_id, move_event_id
from app.analysis.gate import COVERED_REASON, GATE_VERSION
from app.core.bus import ENVELOPE_FIELD, StreamPublisher
from app.core.clock import FakeClock
from app.core.config import AnalysisSettings
from app.core.events import EventEnvelope, Streams
from app.market.candles import Candle
from app.market.crosscheck import PriceCheck
from app.market.timeframes import HOUR_MS, MINUTE_MS, WEEK_MS, Timeframe, close_time_for, floor_open_time
from app.models import Alert
from app.repositories.alerts import insert_pending_alert, price_checks_near, sent_message_count
from app.repositories.market import MarketRef, insert_price_checks, ms_to_dt, upsert_candles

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
async def market(sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]) -> MarketRef:
    await seed_spike(sessions, markets[0], seed=3)
    return markets[0]


def make_engine(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock, **settings: object
) -> AlertEngine:
    """An engine in ALERT_ORCHESTRATOR_MODE=off unless ``settings`` says otherwise (legacy messages only)."""
    values: dict[str, Any] = {"orchestrator_mode": "off", **settings}
    return AlertEngine(sessions=sessions, clock=clock, settings=AnalysisSettings(**values))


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

    assert price.metrics["detector_version"] == volume.metrics["detector_version"] == DETECTOR_VERSION == 3
    assert volume.confirmation["gate_version"] == GATE_VERSION == 2

    # The 15m candle containing the move closes with the whole move retained: confirmed, passes the gate.
    fifteen = floor_open_time(EVENT_MS, Timeframe.M15)
    prev_close, close = price.metrics["prev_close"], price.metrics["close"]
    clock.advance(5 * 60)
    async with sessions() as session, session.begin():
        await upsert_candles(
            session, market.market_id, [candle(Timeframe.M15, fifteen, prev_close, close, 900)], source="ws"
        )
    await engine.on_candle(market, Timeframe.M15, fifteen)
    price = (await alerts(sessions))["price_movement"]
    assert price.status == "SENT"
    assert price.confirmation is not None
    assert price.confirmation["timeframe"] == "15m"
    assert price.confirmation["retained_share"] == pytest.approx(1.0)
    assert price.confirmation["gate_version"] == 2

    publisher = StreamPublisher(redis_client)
    assert (
        await engine.publish_decided(publisher, producer="analysis") == 1
    )  # the price alert is not settled yet
    clock.advance(20)
    assert await engine.publish_decided(publisher, producer="analysis") == 1
    assert await engine.publish_decided(publisher, producer="analysis") == 0
    found = await alerts(sessions)
    price, volume = found["price_movement"], found["volume_anomaly"]
    entries = await redis_client.xrange(Streams.ALERTS_OUTBOX)
    envelopes = [EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD]) for _, fields in entries]
    assert {e.event_id for e in envelopes} == {price.notification_event_id, volume.notification_event_id}
    assert {e.payload["kind"] for e in envelopes} == {"price_movement", "volume_anomaly"}
    assert all(e.correlation_id in (price.id, volume.id) for e in envelopes)
    # R11: the event ID is derived from the member set and recorded on the members.
    assert price.notification_event_id == group_event_id(
        "price_movement", "5m", price.candle_open_time, [price.id]
    )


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


# --- R1, R4, R7, R11 and the M4b shadow path against the database ------------------------------------------


async def volume_alerts(sessions: async_sessionmaker[AsyncSession]) -> dict[str, Alert]:
    async with sessions() as session:
        rows = (await session.execute(select(Alert).where(Alert.kind == "volume_anomaly"))).scalars().all()
    return {a.asset: a for a in rows}


async def test_a_group_settles_per_key_and_a_member_after_publication_pays_the_budget(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    """R1 (review s2): ETH, decided 10 s after BTC, goes out in BTC's message because the settle wait is per
    key; SOL, decided after that message was published, is a message of its own and pays the budget."""
    btc, eth, sol = markets[0], markets[1], markets[2]
    for seed, member in enumerate((btc, eth, sol), start=3):
        await seed_spike(sessions, member, seed=seed)
    clock = FakeClock(datetime.fromtimestamp((EVENT_MS + M5) / 1000 + 10, UTC))
    engine = make_engine(sessions, clock, max_push_per_hour=1)
    await engine.on_candle(btc, Timeframe.M5, EVENT_MS)
    clock.advance(10)
    await engine.on_candle(eth, Timeframe.M5, EVENT_MS)
    clock.advance(10)  # BTC decided 20 s ago, ETH 10 s ago (< SETTLE_S)
    assert SETTLE_S == 15.0
    publisher = StreamPublisher(redis_client)
    assert await engine.publish_decided(publisher, producer="analysis") == 1
    [(_, fields)] = await redis_client.xrange(Streams.ALERTS_OUTBOX)
    envelope = EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD])
    assert [a["asset"] for a in envelope.payload["data"]["alerts"]] == ["BTC", "ETH"]
    found = await volume_alerts(sessions)
    members = [found["BTC"].id, found["ETH"].id]
    assert envelope.event_id == group_event_id("volume_anomaly", "5m", ms_to_dt(EVENT_MS), members)
    assert {found["BTC"].notification_event_id, found["ETH"].notification_event_id} == {envelope.event_id}
    async with sessions() as session:
        assert await sent_message_count(session, since=clock.now() - timedelta(hours=1)) == 1

    clock.advance(30)
    await engine.on_candle(sol, Timeframe.M5, EVENT_MS)
    late = (await volume_alerts(sessions))["SOL"]
    assert (late.status, late.suppression_reason) == ("SUPPRESSED", "hourly budget of 1 pushes used")
    clock.advance(20)
    assert await engine.publish_decided(publisher, producer="analysis") == 0


async def price_candidate(
    sessions: async_sessionmaker[AsyncSession],
    market: MarketRef,
    timeframe: Timeframe,
    open_ms: int,
    severity: str,
    *,
    close: float,
) -> uuid.UUID:
    """A PENDING up move from 100 to ``close`` (what the detector would store)."""
    async with sessions() as session, session.begin():
        alert_id = await insert_pending_alert(
            session,
            kind="price_movement",
            market_id=market.market_id,
            asset=market.asset,
            timeframe=timeframe.value,
            candle_open_time=ms_to_dt(open_ms),
            direction="up",
            severity=severity,
            metrics={"pair": "BTC/USDT", "exchange": "binance", "prev_close": 100.0, "close": close},
            confirm_by=ms_to_dt(open_ms + 3 * HOUR_MS),
        )
    assert alert_id is not None
    return alert_id


async def store(
    sessions: async_sessionmaker[AsyncSession],
    market: MarketRef,
    timeframe: Timeframe,
    open_ms: int,
    close: float,
) -> None:
    async with sessions() as session, session.begin():
        await upsert_candles(
            session, market.market_id, [candle(timeframe, open_ms, 100.0, close, 50.0)], source="ws"
        )


def move_to(clock: FakeClock, when: datetime) -> None:
    clock.advance((when - clock.now()).total_seconds())


def okx_check(market: MarketRef, ts: datetime, *, divergent: bool) -> PriceCheck:
    deviation = 80.0 if divergent else 5.0
    return PriceCheck(market.market_id, ts, "okx", 100.0, 100.0, deviation, 50.0)


async def test_one_move_on_5m_15m_and_1h_is_pushed_once_with_the_cross_check_at_the_close(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: list[MarketRef]
) -> None:
    """R4 (review s3) through ``covering_push``: the 15m candidate of a move already pushed on 5m is
    suppressed although the cooldown is over; the stronger 1h one passes as an escalation of the sent 5m push
    (R8).
    R7: the 1h candidate reads the price checks around its close, not the divergent one at decision time."""
    market = markets[0]
    move = int(datetime(2026, 12, 9, 3, 0, tzinfo=UTC).timestamp() * 1000)
    at = datetime.fromtimestamp
    clock = FakeClock(at((move + 15 * MINUTE_MS) / 1000 + 30, UTC))
    engine = make_engine(sessions, clock, orchestrator_mode="shadow")
    await price_candidate(sessions, market, Timeframe.M5, move, "HIGH", close=102.0)
    await store(sessions, market, Timeframe.M15, move, 102.0)  # the containing 15m keeps the whole move
    await engine.confirm_pending(market.market_id)

    move_to(clock, at((move + HOUR_MS) / 1000 + 30, UTC))  # 45 min after the 5m push: cooldown over
    await price_candidate(sessions, market, Timeframe.M15, move, "HIGH", close=102.5)
    await store(sessions, market, Timeframe.H1, move, 102.5)
    await engine.confirm_pending(market.market_id)

    close_1h = at((move + HOUR_MS) / 1000, UTC)
    decision = at((move + 2 * HOUR_MS) / 1000 + 30, UTC)
    async with sessions() as session, session.begin():
        await insert_price_checks(
            session,
            [
                okx_check(market, close_1h + timedelta(seconds=30), divergent=False),
                okx_check(market, decision - timedelta(seconds=30), divergent=True),
            ],
        )
    move_to(clock, decision)
    await price_candidate(sessions, market, Timeframe.H1, move, "EXTREME", close=102.5)
    await store(sessions, market, Timeframe.H1, move + HOUR_MS, 102.4)  # the next 1h confirms 1h
    await engine.confirm_pending(market.market_id)

    async with sessions() as session:
        rows = (await session.execute(select(Alert).order_by(Alert.decided_at))).scalars().all()
    decided = [(r.timeframe, r.status, r.suppression_reason, r.severity) for r in rows]
    assert decided == [
        ("5m", "SENT", None, "HIGH"),
        ("15m", "SUPPRESSED", COVERED_REASON, "HIGH"),
        ("1h", "SENT", None, "EXTREME"),
    ]
    one_hour = rows[2].confirmation or {}
    assert one_hour["escalated_from"] == "HIGH"
    assert one_hour["cross_check"]["divergent"] == []
    assert one_hour["cross_check"]["sources"]["okx"]["ts"] == (close_1h + timedelta(seconds=30)).isoformat()

    # Shadow mode: the two legacy messages, plus one shadow market_move per confirmed alert (the covered one
    # included: the orchestrator applies its own span rule).
    clock.advance(SETTLE_S + 5)
    publisher = StreamPublisher(redis_client)
    assert await engine.publish_decided(publisher, producer="analysis") == 2
    entries = await redis_client.xrange(Streams.ALERTS_OUTBOX)
    envelopes = [EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD]) for _, fields in entries]
    legacy = [e for e in envelopes if e.payload["kind"] == "price_movement"]
    moves = [e for e in envelopes if e.payload["kind"] == "market_move"]
    assert sorted(e.payload["data"]["timeframe"] for e in legacy) == ["1h", "5m"]
    assert {e.schema_version for e in legacy} == {1}
    assert sorted(e.event_id for e in moves) == sorted(move_event_id(r.id) for r in rows)
    assert all(e.payload["shadow"] is True and e.payload["group_key"] == "move:BTC:up" for e in moves)
    assert await engine.publish_decided(publisher, producer="analysis") == 0
    assert len(await redis_client.xrange(Streams.ALERTS_OUTBOX)) == 5


async def test_price_checks_near_reads_the_window_around_the_close(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    """R7: per source the newest check in [close - MAX_CHECK_AGE_S[source], close + 60 s]."""
    market = markets[0]
    close = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
    checks = [
        okx_check(market, close - timedelta(seconds=150), divergent=True),  # older than 120 s
        okx_check(market, close - timedelta(seconds=60), divergent=True),
        okx_check(market, close + timedelta(seconds=30), divergent=False),  # newest inside
        okx_check(market, close + timedelta(seconds=90), divergent=True),  # after the grace
        PriceCheck(market.market_id, close - timedelta(seconds=800), "coingecko", 100.0, 100.0, 90.0, 50.0),
    ]
    async with sessions() as session, session.begin():
        await insert_price_checks(session, checks)
    async with sessions() as session:
        found = await price_checks_near(session, market.market_id, at=close)
        later = await price_checks_near(session, market.market_id, at=close + timedelta(hours=1))
    assert found["okx"]["ts"] == (close + timedelta(seconds=30)).isoformat()
    assert found["okx"]["divergent"] is False
    assert found["coingecko"]["ts"] == (close - timedelta(seconds=800)).isoformat()
    assert found["coingecko"]["divergent"] is True
    assert later == {}

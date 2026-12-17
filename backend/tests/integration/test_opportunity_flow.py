"""M8 scanner against the real database: TA rows -> opportunities (plan, grade from signal_stats), the
opportunity_report request for A/B only (shadow: no ``shadow`` field, NOTIFY_PUSH_KINDS decides), and the
lifecycle (invalidated, reached_level, expired)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import OpportunitySettings
from app.core.events import Streams
from app.market.candles import Candle
from app.market.timeframes import HOUR_MS, MINUTE_MS, Timeframe, close_time_for
from app.models import Opportunity, SignalStat, signal_outcomes
from app.opportunity.runner import OpportunityRunner
from app.repositories.market import MarketRef, active_markets, dt_to_ms, upsert_candles
from app.ta.engine_core import TaSignal

pytestmark = pytest.mark.integration

T = int(datetime(2026, 12, 17, 0, 0, tzinfo=UTC).timestamp() * 1000)  # first signal candle (1h)
NOW = datetime.fromtimestamp((T + 12 * HOUR_MS) / 1000, UTC)
IDX_PRICE = 1_650_000_000.0  # BTCIDR; the factor is IDX / close = 16,500
SIGNALS = (T, T + 3 * HOUR_MS, T + 10 * HOUR_MS)


def created(open_time: int) -> datetime:
    """When the TA row of a 1h candle arrives: 30 s after its close."""
    return datetime.fromtimestamp((open_time + HOUR_MS + 30_000) / 1000, UTC)


class Publisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, Any]] = []

    async def publish(self, stream: str, envelope: Any, **kwargs: Any) -> str:
        self.published.append((stream, envelope))
        return "0-1"


def candle(symbol: str, tf: Timeframe, open_time: int, close: float, *, high: float | None = None) -> Candle:
    return Candle(
        symbol=symbol,
        timeframe=tf,
        open_time=open_time,
        close_time=close_time_for(open_time, tf),
        open=close,
        high=high if high is not None else close * 1.001,
        low=close * 0.999,
        close=close,
        volume=10.0,
        quote_volume=10.0 * close,
        trades=10,
        taker_buy_base=5.0,
        taker_buy_quote=5.0 * close,
    ).validate()


def ta_row(market: MarketRef, open_time: int, name: str = "pattern.hammer") -> TaSignal:
    return TaSignal(
        market_id=market.market_id,
        timeframe="1h",
        open_time_ms=open_time,
        name=name,
        detector_version=1,
        direction="bullish",
        params_hash="test",
        context={
            "detector": "ta20",
            "kind": "reversal",
            "candle": {
                "open": 99_500.0,
                "high": 100_100.0,
                "low": 99_000.0,
                "close": 100_000.0,
                "volume": 5.0,
            },
            "indicators": {"atr14": 1_000.0},
            "levels": {
                "atr_1h": 1_000.0,
                "support": {"price": 99_500.0},
                "support2": None,
                "resistance": {"price": 104_000.0},
                "resistance2": {"price": 108_000.0},
                "support_atr": 0.5,
            },
            "checks": {
                "near_sr": {"passed": True, "value": 0.5, "threshold": 0.5},
                "volume": {"passed": False, "value": 1.1, "threshold": 1.5},
                "regime": {"passed": None, "value": None, "threshold": None},
            },
            "warmup": {"candles": 600, "stable": True, "ema200_stable": True},
        },
        checks_passed=1,
    )


async def setup_prices(sessions: async_sessionmaker[AsyncSession], btc: MarketRef) -> None:
    async with sessions() as session, session.begin():
        idr = next(m for m in await active_markets(session, "indodax") if m.asset == "BTC")
        # A fresh IDX price at each arrival time.
        idx = [
            candle("BTCIDR", Timeframe.M1, (dt_to_ms(created(s)) // MINUTE_MS - 2) * MINUTE_MS, IDX_PRICE)
            for s in SIGNALS
        ]
        await upsert_candles(session, idr.market_id, idx, source="rest")
        # 1h candles after the signals: T+1h quiet, T+2h closes below the invalidation, T+4h reaches R1.
        hourly = [
            candle("BTCUSDT", Timeframe.H1, T + HOUR_MS, 99_800.0),
            candle("BTCUSDT", Timeframe.H1, T + 2 * HOUR_MS, 98_000.0),
            candle("BTCUSDT", Timeframe.H1, T + 4 * HOUR_MS, 102_000.0, high=105_000.0),
        ]
        await upsert_candles(session, btc.market_id, hourly, source="rest")
        session.add(
            SignalStat(
                run_id=uuid.uuid4(),
                name="pattern.morning_star",
                detector_version=1,
                timeframe="1h",
                scope="ALL",
                params_hash="test",
                dataset_hash="test",
                period_start=NOW - timedelta(days=400),
                period_end=NOW - timedelta(days=10),
                split="out_of_sample",
                horizon="4h",
                cost_model="ajaib_assumed_v1",
                n=60,
                hits=40,
                hit_rate=40 / 60,
                wilson_lo=0.6,
                wilson_hi=0.75,
                mean_net=0.01,
                baseline_hit_rate=0.5,
                passes_claim_rule=True,
                code_version="test",
            )
        )


async def opportunities(sessions: async_sessionmaker[AsyncSession]) -> dict[str, Opportunity]:
    async with sessions() as session:
        rows = (await session.execute(select(Opportunity).order_by(Opportunity.signal_open_time))).scalars()
        return {f"{row.setup_name}@{dt_to_ms(row.signal_open_time)}": row for row in rows}


async def test_opportunities_reports_and_lifecycle(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = next(m for m in markets if m.asset == "BTC")
    await setup_prices(sessions, btc)
    publisher: Any = Publisher()
    clock = FakeClock(created(T) - timedelta(seconds=1))
    runner = OpportunityRunner(sessions, clock, OpportunitySettings(), publisher=publisher)
    runner.set_markets(markets)

    rows = [
        ta_row(btc, T),  # no statistics: grade D, stored only
        ta_row(btc, T + 3 * HOUR_MS, "pattern.morning_star"),  # passing claim rule: grade A, report
        ta_row(btc, T + 10 * HOUR_MS),
    ]
    for signal in rows:  # each row as the TA engine hands it over, after its candle closed
        clock.advance((created(signal.open_time_ms) - clock.now()).total_seconds())
        assert (
            await runner.on_signals(btc, [signal, ta_row(btc, signal.open_time_ms, "regime.trend_up")]) == 1
        )
    assert await runner.on_signals(btc, rows) == 0  # once per signal (the first two also expired)
    other = OpportunityRunner(sessions, clock, OpportunitySettings())
    other.set_markets([m for m in markets if m.asset != "BTC"])
    assert await other.on_signals(btc, rows) == 0  # not watched

    stored = await opportunities(sessions)
    first, graded, late = (
        stored[f"pattern.hammer@{T}"],
        stored[f"pattern.morning_star@{T + 3 * HOUR_MS}"],
        stored[f"pattern.hammer@{T + 10 * HOUR_MS}"],
    )
    factor = Decimal(16_500)
    assert first.evidence_grade == "D"
    assert first.stats_id is None
    assert first.status == "open"
    assert graded.evidence_grade == "A"
    assert graded.stats_id is not None
    for row in stored.values():
        assert 0 < row.invalidation_price < row.watch_zone_low <= row.watch_zone_high <= row.chase_limit_price
        assert Decimal(row.costs["break_even"]) > row.watch_zone_high
        assert row.costs["round_trip"] == pytest.approx(0.0101)
        assert row.rules_version == 1
        assert row.price_refs["primary"] == "IDX"
    assert first.watch_zone_high == Decimal(100_000) * factor
    assert first.reference_levels == [
        {"name": "R1", "price_idr": str((Decimal(104_000) * factor).quantize(Decimal("1E-10")))},
        {"name": "R2", "price_idr": str((Decimal(108_000) * factor).quantize(Decimal("1E-10")))},
    ]
    assert first.expires_at == datetime.fromtimestamp((T + 5 * HOUR_MS) / 1000, UTC)

    # One report, for the A row only; P2 and no shadow field (the orchestrator keeps it in shadow).
    assert len(publisher.published) == 1
    stream, envelope = publisher.published[0]
    assert stream == Streams.ALERTS_OUTBOX
    payload = envelope.payload
    assert payload["kind"] == "opportunity_report"
    assert payload["priority"] == "P2"
    assert "shadow" not in payload
    assert payload["data"]["opportunity_id"] == str(graded.id)
    assert payload["data"]["grade"] == "A"
    assert payload["data"]["checks_passed"] == 1
    assert payload["data"]["checks_known"] == 2
    assert payload["dedupe_key"] == f"opportunity:{graded.id}"

    # Lifecycle: the T+2h close is below the invalidation of the first row only.
    assert await runner.on_candle(btc, "1h", T + 2 * HOUR_MS) == 1
    # T+4h reaches R1 of the A row.
    assert await runner.on_candle(btc, Timeframe.H1, T + 4 * HOUR_MS) == 1
    # The last row expires at T+15h without any candle.
    later = OpportunityRunner(sessions, FakeClock(NOW + timedelta(hours=4)), OpportunitySettings())
    assert await later.lifecycle() == 1
    assert await later.lifecycle() == 0
    stored = await opportunities(sessions)
    assert stored[f"pattern.hammer@{T}"].status == "invalidated"
    assert stored[f"pattern.hammer@{T}"].closed_at == datetime.fromtimestamp((T + 3 * HOUR_MS) / 1000, UTC)
    assert stored[f"pattern.morning_star@{T + 3 * HOUR_MS}"].status == "reached_level"
    assert stored[f"pattern.hammer@{T + 10 * HOUR_MS}"].status == "expired"
    assert late.id == stored[f"pattern.hammer@{T + 10 * HOUR_MS}"].id


async def test_degraded_live_outcomes_turn_a_into_c(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = next(m for m in markets if m.asset == "BTC")
    await setup_prices(sessions, btc)
    async with sessions() as session, session.begin():
        # 100 live outcomes with a negative mean net return (app.research.outcomes.DEGRADE_MIN_N).
        await session.execute(
            insert(signal_outcomes),
            [
                {
                    "market_id": btc.market_id,
                    "timeframe": "1h",
                    "open_time": datetime.fromtimestamp((T - (k + 10) * HOUR_MS) / 1000, UTC),
                    "name": "pattern.morning_star",
                    "detector_version": 1,
                    "horizon": 4,
                    "cost_model": "ajaib_assumed_v1",
                    "entry_time": NOW,
                    "entry_price": 1.0,
                    "exit_time": NOW,
                    "exit_price": 0.99,
                    "ret_gross": -0.005,
                    "ret_net": -0.015,
                    "mae": -0.02,
                    "mfe": 0.0,
                }
                for k in range(100)
            ],
        )
    publisher: Any = Publisher()
    runner = OpportunityRunner(sessions, FakeClock(created(T)), OpportunitySettings(), publisher=publisher)
    assert await runner.on_signals(btc, [ta_row(btc, T, "pattern.morning_star")]) == 1
    (row,) = (await opportunities(sessions)).values()
    assert row.evidence_grade == "C"
    assert row.evidence["live_degraded"] is True
    assert publisher.published == []


async def test_no_fresh_idr_price_stores_nothing(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = next(m for m in markets if m.asset == "BTC")
    runner = OpportunityRunner(sessions, FakeClock(created(T)), OpportunitySettings())
    assert await runner.on_signals(btc, [ta_row(btc, T)]) == 0
    assert await opportunities(sessions) == {}


async def test_disabled_runner_stores_nothing(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = next(m for m in markets if m.asset == "BTC")
    await setup_prices(sessions, btc)
    runner = OpportunityRunner(sessions, FakeClock(NOW), OpportunitySettings(enabled=False))
    assert await runner.on_signals(btc, [ta_row(btc, T)]) == 0

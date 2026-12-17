"""TA runner (M5, shadow) against the real database: stored candles give ``ta_signals`` rows, a second run
stores nothing, the catch-up fills a 2 h gap, the repaired flag is recorded, the consumer runs the TA engine
after the alert engine, and the ``ta-bench`` pass is timed."""

from __future__ import annotations

import math
import random
import statistics
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.engine import AlertEngine
from app.core.clock import FakeClock
from app.core.config import AnalysisSettings, TaSettings
from app.core.events import EventTypes
from app.market.candles import Candle
from app.market.timeframes import HOUR_MS, Timeframe, close_time_for, floor_open_time
from app.models.market import candles
from app.models.signals import ta_signals
from app.repositories.market import MarketRef, dt_to_ms, ms_to_dt, upsert_candles
from app.repositories.ta import latest_regime, levels_for, recent_ta_signals, ta_progress
from app.services.analysis import handle_kline
from app.ta.commands import BENCH_TARGET_S, bench, report
from app.ta.engine_core import DETECTOR_VERSION, TaSignal
from app.ta.runner import TaRunner

pytestmark = pytest.mark.integration

B = int(datetime(2026, 12, 17, 8, 0, tzinfo=UTC).timestamp() * 1000)  # a 4h boundary, not a day boundary
PATTERN_TFS = (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4)
COUNTS = {Timeframe.M5: 650, Timeframe.M15: 620, Timeframe.H1: 620, Timeframe.H4: 620, Timeframe.D1: 120}
NESTED = 25  # the newest 5m candles: each one an inside bar of the one before
GAP_5M = 24  # the newest 5m candles (2 h) were stored by the gap repair (source "rest")


def series(timeframe: Timeframe, seed: int) -> list[tuple[int, float, float, float, float, float]]:
    """(open time, open, high, low, close, volume), the newest closing at or before B."""
    rng = random.Random(seed)
    duration = timeframe.duration_ms
    newest = floor_open_time(B, timeframe) - duration
    count = COUNTS[timeframe]
    out, price = [], 100.0
    for i in range(count):
        open_time = newest - (count - 1 - i) * duration
        close = price * math.exp(rng.gauss(0.0, 0.01))
        high = max(price, close) * (1 + abs(rng.gauss(0.0, 0.004)))
        low = min(price, close) * (1 - abs(rng.gauss(0.0, 0.004)))
        out.append((open_time, price, high, low, close, 10 + rng.random() * 10))
        price = close
    if timeframe is Timeframe.M5:
        centre = price
        for j in range(NESTED):
            index = count - NESTED + j
            half = centre * 0.01 * 0.9**j
            open_, close = (centre - half / 2, centre + half / 2)[:: 1 if j % 2 else -1]
            out[index] = (out[index][0], open_, centre + half, centre - half, close, 15.0)
    return out


def candle(symbol: str, timeframe: Timeframe, row: tuple[int, float, float, float, float, float]) -> Candle:
    open_time, open_, high, low, close, volume = row
    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time_for(open_time, timeframe),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        quote_volume=volume * close,
        trades=10,
        taker_buy_base=volume / 2,
        taker_buy_quote=volume * close / 2,
    ).validate()


async def seed(sessions: async_sessionmaker[AsyncSession], market: MarketRef, seed_base: int = 0) -> None:
    async with sessions() as session, session.begin():
        for k, timeframe in enumerate(COUNTS):
            rows = series(timeframe, seed_base * 10 + k)
            items = [candle(market.exchange_symbol, timeframe, row) for row in rows]
            if timeframe is Timeframe.M5:
                await upsert_candles(session, market.market_id, items[:-GAP_5M], source="ws")
                await upsert_candles(session, market.market_id, items[-GAP_5M:], source="rest")
            else:
                await upsert_candles(session, market.market_id, items, source="ws")


async def stored_rows(sessions: async_sessionmaker[AsyncSession]) -> list[Any]:
    async with sessions() as session:
        return list((await session.execute(select(ta_signals))).all())


def at(ms: int) -> FakeClock:
    return FakeClock(ms_to_dt(ms))


async def test_stored_candles_give_rows_and_a_second_run_stores_nothing(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    await seed(sessions, btc)
    runner = TaRunner(sessions, at(B + 30_000), TaSettings())
    first = {}
    for timeframe in PATTERN_TFS:
        first[timeframe] = await runner.on_candle(
            btc, timeframe, B - timeframe.duration_ms, repaired=timeframe is Timeframe.M5
        )
    assert first[Timeframe.M5] >= 1  # at least the inside bar
    assert first[Timeframe.H1] >= 1  # at least the regime row
    assert first[Timeframe.H4] >= 1
    rows = await stored_rows(sessions)
    assert len(rows) == sum(first.values())
    assert all(row.shadow for row in rows)
    assert {row.detector_version for row in rows} == {DETECTOR_VERSION}
    names = {(row.timeframe, row.name) for row in rows}
    assert ("5m", "pattern.inside_bar") in names
    assert any(tf == "1h" and name.startswith("regime.") for tf, name in names)
    assert any(tf == "4h" and name.startswith("regime.") for tf, name in names)
    # The repaired flag of the event is recorded in the pattern rows of that candle only.
    for row in rows:
        if row.name.startswith("pattern."):
            assert row.context["repaired"] is (row.timeframe == "5m")
    async with sessions() as session:
        for timeframe in PATTERN_TFS:
            assert await ta_progress(session, btc.market_id, timeframe) == B - timeframe.duration_ms

    # The consumer saw no 1d event: the catch-up adds the 1d regime row (no 1d progress yet), nothing else.
    assert await runner.catch_up([btc]) == 1
    rows = await stored_rows(sessions)
    assert [r.timeframe for r in rows if r.timeframe == "1d"] == ["1d"]
    # Running twice stores nothing new, with the cache and with a fresh runner (database frames).
    for again in (runner, TaRunner(sessions, at(B + 30_000), TaSettings())):
        for timeframe in PATTERN_TFS:
            assert await again.on_candle(btc, timeframe, B - timeframe.duration_ms) == 0
        assert await again.catch_up([btc]) == 0
    assert len(await stored_rows(sessions)) == len(rows)

    # The live path (cached frames) and the database path give the same rows.
    dry = TaRunner(sessions, at(B + 30_000), TaSettings(), store=False)
    for timeframe in PATTERN_TFS:
        open_time = B - timeframe.duration_ms
        again_rows = await dry.evaluate_range(btc, timeframe, start_ms=open_time, end_ms=open_time)
        stored = sorted(
            (r.name, r.direction, r.checks_passed)
            for r in rows
            if r.timeframe == timeframe.value and dt_to_ms(r.open_time) == open_time
        )
        assert sorted((s.name, s.direction, s.checks_passed) for s in again_rows) == stored

    # Readers.
    async with sessions() as session:
        recent = await recent_ta_signals(session, since_ms=B - 48 * HOUR_MS, market_id=btc.market_id)
        assert len(recent) == len(rows)
        regime = await latest_regime(session, btc.market_id, Timeframe.H1)
        assert regime is not None
        assert regime.open_time_ms == B - HOUR_MS
        assert await latest_regime(session, btc.market_id, Timeframe.H1, at_ms=B - 1) is None
        levels = await levels_for(session, btc, ms_to_dt(B + 30_000))
        assert levels is not None
        assert levels.atr_1h is not None
        assert levels.levels


async def test_catch_up_after_a_two_hour_gap_records_repaired_candles(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    await seed(sessions, btc)
    start = B - 2 * HOUR_MS + 30_000
    clock = at(start)
    runner = TaRunner(sessions, clock, TaSettings())
    seen: list[TaSignal] = []

    async def on_signals(market: MarketRef, signals: Any) -> None:
        assert market == btc
        seen.extend(signals)

    runner.on_signals = on_signals
    for timeframe in PATTERN_TFS:
        newest = floor_open_time(start, timeframe) - timeframe.duration_ms
        await runner.on_candle(btc, timeframe, newest)
    before = len(await stored_rows(sessions))
    assert len(seen) == before

    clock.advance(2 * 3600)  # two hours later, the consumer saw nothing
    runner.set_markets([btc])
    written = await runner.catch_up()
    assert written > 0
    assert len(seen) == before + written
    async with sessions() as session:
        for timeframe in PATTERN_TFS:
            assert await ta_progress(session, btc.market_id, timeframe) == B - timeframe.duration_ms
    rows = await stored_rows(sessions)
    assert len(rows) == before + written
    gap = {B - (i + 1) * Timeframe.M5.duration_ms for i in range(GAP_5M)}
    inside = {
        dt_to_ms(r.open_time): r for r in rows if r.timeframe == "5m" and r.name == "pattern.inside_bar"
    }
    assert gap <= set(inside)
    assert all(inside[t].context["repaired"] is True for t in gap)  # stored by REST: repaired
    regime_1h = {dt_to_ms(r.open_time) for r in rows if r.timeframe == "1h" and r.name.startswith("regime.")}
    assert {B - 2 * HOUR_MS, B - HOUR_MS} <= regime_1h
    assert await runner.catch_up() == 0


async def test_the_catch_up_waits_for_a_missing_candle(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    await seed(sessions, btc)
    missing = B - 12 * Timeframe.M5.duration_ms
    async with sessions() as session, session.begin():
        await session.execute(
            candles.delete().where(
                candles.c.market_id == btc.market_id,
                candles.c.timeframe == "5m",
                candles.c.open_time == ms_to_dt(missing),
            )
        )
    start = B - 2 * HOUR_MS + 30_000
    clock = at(start)
    runner = TaRunner(sessions, clock, TaSettings(timeframes="5m", regime_timeframes="1h"))
    await runner.on_candle(btc, Timeframe.M5, floor_open_time(start, Timeframe.M5) - Timeframe.M5.duration_ms)
    clock.advance(2 * 3600)
    await runner.catch_up([btc])
    async with sessions() as session:
        assert await ta_progress(session, btc.market_id, Timeframe.M5) == missing - Timeframe.M5.duration_ms
    assert await runner.catch_up([btc]) == 0  # still waiting for the gap repair
    clock.advance(7 * 3600)  # missing for longer than 6 h: skipped
    assert await runner.catch_up([btc]) > 0
    async with sessions() as session:
        assert await ta_progress(session, btc.market_id, Timeframe.M5) == B - Timeframe.M5.duration_ms


async def test_the_consumer_runs_the_ta_engine_after_the_alert_engine(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    await seed(sessions, btc)
    clock = at(B + 30_000)
    engine = AlertEngine(sessions=sessions, clock=clock, settings=AnalysisSettings())
    runner = TaRunner(sessions, clock, TaSettings())
    envelope = SimpleNamespace(
        type=EventTypes.KLINE_CLOSED,
        payload={"market_id": btc.market_id, "timeframe": "5m", "open_time": B - 300_000, "repaired": True},
    )
    await handle_kline(envelope, {btc.market_id: btc}, engine, runner)  # type: ignore[arg-type]
    rows = await stored_rows(sessions)
    assert rows
    assert all(r.context["repaired"] is True for r in rows if r.name.startswith("pattern."))


async def test_ta_bench_pass_over_five_assets(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    for i, market in enumerate(markets):
        await seed(sessions, market, seed_base=i)
    result = await bench(sessions, markets, TaSettings(), passes=3)
    assert result is not None
    print("\n" + report(result, len(markets)))
    assert result.calls == len(markets) * 4
    assert statistics.median(result.cold_s) < BENCH_TARGET_S
    assert len(await stored_rows(sessions)) == 0  # the bench stores nothing

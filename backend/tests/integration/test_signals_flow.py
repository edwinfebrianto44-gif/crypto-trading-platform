"""Signal rule in the database: migration, live evaluation and paper trades, backtest storage, CLI."""

from __future__ import annotations

import math
import random
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.market.candles import Candle
from app.market.timeframes import Timeframe, close_time_for
from app.models import PaperTrade, SignalStat, candles, ta_signals
from app.repositories.market import MarketRef, ms_to_dt, upsert_candles
from app.repositories.signals import latest_stats_run, save_signal_stats
from app.research.backtest import Split, run_backtest, simulate, stat_rows
from app.research.commands import signals_backtest, signals_report
from app.ta.bars import Bar
from app.ta.live import SignalRunner
from app.ta.paper import AJAIB_ASSUMED
from app.ta.rules import DEFAULT_PARAMS, DIRECTIONS, RULE_NAME, RULE_VERSION, evaluate_series

pytestmark = pytest.mark.integration

H4 = Timeframe.H4.duration_ms
START = datetime(2025, 1, 1, tzinfo=UTC)
START_MS = int(START.timestamp() * 1000)


def walk(seed: int, count: int) -> list[Bar]:
    """Random walk with trends long enough to produce BELI and JUAL decisions."""
    rng = random.Random(seed)
    bars, price, drift = [], 100.0, 0.0
    for i in range(count):
        if i % 60 == 0:
            drift = rng.choice((-0.006, 0.006))
        close = price * math.exp(rng.gauss(drift, 0.015))
        high = max(price, close) * (1 + abs(rng.gauss(0.0, 0.004)))
        low = min(price, close) * (1 - abs(rng.gauss(0.0, 0.004)))
        bars.append(Bar(START_MS + i * H4, price, high, low, close))
        price = close
    return bars


async def store(sessions: async_sessionmaker[AsyncSession], market: MarketRef, bars: list[Bar]) -> None:
    items = [
        Candle(
            symbol=market.exchange_symbol,
            timeframe=Timeframe.H4,
            open_time=b.open_time,
            close_time=close_time_for(b.open_time, Timeframe.H4),
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=1.0,
            quote_volume=b.close,
            trades=1,
            taker_buy_base=0.5,
            taker_buy_quote=b.close / 2,
        ).validate()
        for b in bars
    ]
    async with sessions() as session, session.begin():
        await upsert_candles(session, market.market_id, items, source="rest")


def after_close(bars: list[Bar], index: int) -> FakeClock:
    return FakeClock(ms_to_dt(bars[index].open_time + H4 + 60_000))


async def test_tables_and_policies(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        compressed = (
            await connection.execute(
                text(
                    "SELECT compression_enabled FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'ta_signals'"
                )
            )
        ).scalar_one()
        retention = (
            await connection.execute(
                text(
                    "SELECT config->>'drop_after' FROM timescaledb_information.jobs "
                    "WHERE proc_name = 'policy_retention' AND hypertable_name = 'ta_signals'"
                )
            )
        ).scalar_one()
        tables = set(
            (
                await connection.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE tablename IN ('paper_trades', 'signal_stats')"
                    )
                )
            ).scalars()
        )
    assert compressed is True
    assert retention == "365 days"
    assert tables == {"paper_trades", "signal_stats"}


async def test_live_paper_trading_equals_the_batch_backtest(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    bars = walk(7, 700)
    await store(sessions, btc, bars)
    first = 600

    runner = SignalRunner(sessions=sessions, clock=after_close(bars, first), history=1000)
    assert await runner.run_once([btc]) == 1  # paper trading starts at the newest closed candle
    runner = SignalRunner(sessions=sessions, clock=after_close(bars, 699), history=1000)
    assert await runner.run_once([btc]) == 99  # catch-up, in order
    assert await runner.run_once([btc]) == 0  # nothing evaluated twice

    async with sessions() as session:
        rows = (
            await session.execute(
                select(
                    ta_signals.c.open_time,
                    ta_signals.c.direction,
                    ta_signals.c.shadow,
                    ta_signals.c.params_hash,
                )
                .where(ta_signals.c.market_id == btc.market_id)
                .order_by(ta_signals.c.open_time)
            )
        ).all()
        trades = list((await session.execute(select(PaperTrade).order_by(PaperTrade.entry_time))).scalars())

    evaluations = evaluate_series(bars, DEFAULT_PARAMS)
    assert [r.open_time for r in rows] == [ms_to_dt(b.open_time) for b in bars[first:]]
    expected_directions = []
    for evaluation in evaluations[first:]:
        assert evaluation is not None
        expected_directions.append(DIRECTIONS[evaluation.action])
    assert [r.direction for r in rows] == expected_directions
    assert all(r.shadow and r.params_hash == DEFAULT_PARAMS.params_hash for r in rows)

    # The batch run over the same candles, starting like the live run: no decision before the first candle.
    live_start = list(evaluations)
    live_start[first - 1] = None
    batch = simulate(
        bars,
        live_start,
        Split("full", bars[first].open_time, bars[-1].open_time + H4),
        AJAIB_ASSUMED,
        scope="BTC",
        duration_ms=H4,
    )
    assert batch is not None
    closed_batch = [t for t in batch.trades if t.exit_reason == "signal"]
    closed_live = [t for t in trades if t.status == "closed"]
    assert closed_batch, "the test series must produce at least one complete trade"
    assert [(t.entry_time, t.entry_price, t.exit_time, t.exit_price) for t in closed_live] == [
        (ms_to_dt(t.entry_time), t.entry_price, ms_to_dt(t.exit_time), t.exit_price) for t in closed_batch
    ]
    for live, expected in zip(closed_live, closed_batch, strict=True):
        assert live.ret_net == pytest.approx(expected.ret_net, rel=1e-12)
        assert live.mae == pytest.approx(expected.mae, rel=1e-12)
        assert live.candles_held == expected.candles_held
        assert live.cost_model == AJAIB_ASSUMED.name
    still_open = [t for t in batch.trades if t.exit_reason == "period_end"]
    assert len([t for t in trades if t.status == "open"]) == len(still_open)


async def test_a_missing_candle_is_waited_for_then_skipped_when_it_stays_missing(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    btc = markets[0]
    bars = walk(11, 400)
    await store(sessions, btc, bars[:390])
    assert await SignalRunner(sessions=sessions, clock=after_close(bars, 389)).run_once([btc]) == 1

    # Candle 391 is in the database, 390 is not yet: the runner waits for 390.
    await store(sessions, btc, [bars[391]])
    assert await SignalRunner(sessions=sessions, clock=after_close(bars, 391)).run_once([btc]) == 0
    await store(sessions, btc, [bars[390]])
    assert await SignalRunner(sessions=sessions, clock=after_close(bars, 391)).run_once([btc]) == 2

    # Candle 392 never arrives; after six hours the runner moves on to the next ones.
    await store(sessions, btc, bars[393:396])
    late = SignalRunner(sessions=sessions, clock=after_close(bars, 395))
    assert await late.run_once([btc]) == 3
    async with sessions() as session:
        stored = (
            await session.execute(
                select(func.count()).select_from(ta_signals).where(ta_signals.c.market_id == btc.market_id)
            )
        ).scalar_one()
    assert stored == 1 + 2 + 3


async def test_backtest_results_are_stored_and_read_back(sessions: async_sessionmaker[AsyncSession]) -> None:
    series = {"AAA": walk(1, 900), "BBB": walk(2, 900)}
    result = run_backtest(
        series,
        start=START_MS + 600 * H4,
        split_at=START_MS + 750 * H4,
        end=START_MS + 900 * H4,
        params=DEFAULT_PARAMS,
        costs=AJAIB_ASSUMED,
        duration_ms=H4,
    )
    run_id = uuid.uuid4()
    rows = stat_rows(
        result, run_id=run_id, code_version="test", timeframe="4h", name=RULE_NAME, version=RULE_VERSION
    )
    async with sessions() as session, session.begin():
        assert await save_signal_stats(session, rows) == len(rows)
    async with sessions() as session:
        stored = await latest_stats_run(session, name_prefix=RULE_NAME, version=RULE_VERSION)
    assert len(stored) == len(rows)
    assert {s.run_id for s in stored} == {run_id}
    assert {s.dataset_hash for s in stored} == {result.dataset_hash}


async def test_cli_backtest_and_report(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], capsys: pytest.CaptureFixture[str]
) -> None:
    for seed, market in enumerate(markets, start=20):
        await store(sessions, market, walk(seed, 900))
    code = await signals_backtest(
        start=date(2025, 4, 11),
        split=date(2025, 5, 6),
        end=date(2025, 5, 31),
        save=True,
        detail=True,
        allow_gaps=False,
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Claim rule" in out
    assert "dataset sha256" in out
    assert "saved" in out
    async with sessions() as session:
        saved = (await session.execute(select(func.count()).select_from(SignalStat))).scalar_one()
    assert saved > 0

    # Not enough warm-up before an earlier start: refused with an explanation.
    assert (
        await signals_backtest(
            start=date(2025, 2, 1),
            split=date(2025, 3, 1),
            end=date(2025, 4, 1),
            save=False,
            detail=False,
            allow_gaps=False,
        )
        == 1
    )
    assert "warm-up" in capsys.readouterr().out

    btc = markets[0]
    bars = walk(20, 900)
    await SignalRunner(sessions=sessions, clock=after_close(bars, 800), history=500).run_once([btc])
    await SignalRunner(sessions=sessions, clock=after_close(bars, 899), history=500).run_once([btc])
    assert await signals_report(days=100_000) == 0
    report = capsys.readouterr().out
    assert "paper trading, nothing is sent" in report
    assert "Latest decision per asset" in report
    assert "Saved backtest" in report


async def test_gaps_stop_the_cli_backtest(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], capsys: pytest.CaptureFixture[str]
) -> None:
    for seed, market in enumerate(markets, start=40):
        await store(sessions, market, walk(seed, 900))
    async with sessions() as session, session.begin():
        await session.execute(
            delete(candles).where(
                candles.c.market_id == markets[1].market_id,
                candles.c.open_time == ms_to_dt(START_MS + 700 * H4),
            )
        )
    args = {"start": date(2025, 4, 11), "split": date(2025, 5, 6), "end": date(2025, 5, 31), "save": False}
    assert await signals_backtest(**args, detail=False, allow_gaps=False) == 1
    assert "1 gaps" in capsys.readouterr().out
    assert await signals_backtest(**args, detail=False, allow_gaps=True) == 0

"""Verification checks of paper trading (app/paper/verify.py) on a run that the real engine drove in the
database: every check passes on clean data and fails on tampered data (BLUEPRINT.md §10 H1 to H4).

The run is short: T0 to T0 + 16 hours, the five watchlist assets, synthetic candles. Every asset falls slowly,
and its 4h candle that opens at T0 + 4h drops 4%, so ``risk_overlay_v1`` holds at T0 + 4h, exits with X2 at
T0 + 8h and waits at T0 + 12h. The engine is stepped every 30 minutes, 5 seconds after the half hour.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.market.candles import Candle
from app.market.timeframes import Timeframe, close_time_for
from app.models import PaperAccount, PaperDecision, PaperEquity, PaperFill, PaperRun, candles
from app.paper.config import RunConfig, code_hash, config_hash
from app.paper.engine import PaperEngine
from app.paper.verify import (
    CheckResult,
    check_accounting,
    check_coverage,
    check_data,
    check_decisions,
    check_look_ahead,
    daily_check,
)
from app.repositories.market import FX_SYMBOL, MarketRef, dt_to_ms, ensure_fx_market, upsert_candles

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 19, tzinfo=UTC)  # 07:00 WIB
T_END = T0 + timedelta(hours=16)  # the engine uses the run's t_end, not config.days
AFTER = T_END + timedelta(hours=1)
FIRST_STEP = T0 + timedelta(seconds=5)
LAST_STEP = T_END + timedelta(minutes=30, seconds=5)  # marks t_end and closes the run
STEP = timedelta(minutes=30)
MINUTE = timedelta(minutes=1)
H4 = timedelta(hours=4)
ASSETS = ("BTC", "ETH", "SOL", "BNB", "XRP")
BASE_USDT = {"BTC": 100_000.0, "ETH": 3_000.0, "SOL": 150.0, "BNB": 600.0, "XRP": 2.0}
HISTORY_4H = 120  # candles before T0; MIN_REQUIRED_BARS is 60
HISTORY_1D = 90
DROP = 1  # the 4h candle that opens at T0 + 4h
MINUTES_BEFORE = 60  # 1m candles from T0 - 1 hour to t_end + 1 hour
PAPER_TABLES = (
    "paper_equity",
    "paper_fills",
    "paper_decisions",
    "paper_accounts",
    "paper_events",
    "paper_universe_sources",
    "paper_runs",
)


@pytest.fixture(autouse=True)
async def clean_paper_tables(engine: AsyncEngine) -> None:
    """The shared fixture truncates the market tables; no paper table references them."""
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(PAPER_TABLES)} RESTART IDENTITY CASCADE"))


# --- synthetic market data ------------------------------------------------------------------------------


def level(index: int) -> float:
    """Price multiple at the open of the 4h candle ``index`` (0 opens at T0): -0.2% per candle, and -4% in
    the candle that opens at T0 + 4h."""
    value: float = 0.998**index
    return value * 0.96 if index > DROP else value


def level_at(moment: datetime) -> float:
    """The multiple inside a 4h candle, moving in a straight line from its open to its close."""
    offset = moment - T0
    index = offset // H4
    fraction = (offset - index * H4) / H4
    return level(index) + (level(index + 1) - level(index)) * fraction


def candle(
    symbol: str, timeframe: Timeframe, opened: datetime, open_: float, close: float, volume: float
) -> Candle:
    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=dt_to_ms(opened),
        close_time=close_time_for(dt_to_ms(opened), timeframe),
        open=open_,
        high=round(max(open_, close) * 1.0005, 4),
        low=round(min(open_, close) * 0.9995, 4),
        close=close,
        volume=volume,
        quote_volume=volume * close,
        trades=10,
        taker_buy_base=volume / 2,
        taker_buy_quote=volume * close / 2,
    ).validate()


def asset_candles(asset: str) -> list[Candle]:
    """1d, 4h and 1m candles of <ASSET>USDT; prices have at most 4 decimals, like Binance ticks."""
    symbol, base = f"{asset}USDT", BASE_USDT[asset]

    def price(multiple: float) -> float:
        return round(base * multiple, 4)

    days = [
        candle(symbol, Timeframe.D1, T0 + timedelta(days=j), price(0.995**j), price(0.995 ** (j + 1)), 6000.0)
        for j in range(-HISTORY_1D, 0)
    ]
    four = [
        candle(symbol, Timeframe.H4, T0 + k * H4, price(level(k)), price(level(k + 1)), 1000.0)
        for k in range(-HISTORY_4H, 4)
    ]
    first = T0 - MINUTES_BEFORE * MINUTE
    count = int((T_END - first) / MINUTE) + MINUTES_BEFORE
    minutes = [
        candle(symbol, Timeframe.M1, m, price(level_at(m)), price(level_at(m + MINUTE)), 10.0)
        for m in (first + i * MINUTE for i in range(count))
    ]
    return [*days, *four, *minutes]


def fx_candles() -> list[Candle]:
    """USDTIDR 1m candles that move by whole rupiah, so a changed minute shows."""
    first = T0 - MINUTES_BEFORE * MINUTE
    count = int((T_END - first) / MINUTE) + MINUTES_BEFORE
    found = []
    for i in range(count):
        opened = first + i * MINUTE
        step = (opened - T0) // MINUTE
        found.append(
            candle(FX_SYMBOL, Timeframe.M1, opened, 16_650.0 + step % 7, 16_650.0 + (step + 1) % 7, 50.0)
        )
    return found


# --- the run --------------------------------------------------------------------------------------------


def jump(clock: FakeClock, to: datetime) -> None:
    clock.advance((to - clock.now()).total_seconds())


async def drive(paper: PaperEngine, clock: FakeClock, until: datetime) -> None:
    """One engine step every 30 minutes up to ``until``."""
    while clock.now() <= until:
        await paper.step()
        clock.advance(STEP.total_seconds())


@pytest.fixture
async def prepared(sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]) -> uuid.UUID:
    """Candles for the five assets and USDTIDR, and a frozen run that starts at T0."""
    by_asset = {market.asset: market for market in markets}
    assert sorted(by_asset) == sorted(ASSETS)
    async with sessions() as session, session.begin():
        fx = await ensure_fx_market(session)
        for asset in ASSETS:
            await upsert_candles(session, by_asset[asset].market_id, asset_candles(asset), source="rest")
        await upsert_candles(session, fx.market_id, fx_candles(), source="rest")
    config = RunConfig(assets=ASSETS)
    async with sessions() as session, session.begin():
        run = PaperRun(
            code="verify-test",
            kind="forward",
            status="frozen",
            capital_idr=config.capital,
            t0=T0,
            t_end=T_END,
            assets=list(ASSETS),
            config=config.as_dict(),
            config_sha256=config_hash(config),
            code_sha256=code_hash(),
            frozen_at=T0 - timedelta(days=1),
        )
        session.add(run)
        await session.flush()
        run_id: uuid.UUID = run.id
    return run_id


@pytest.fixture
async def clean_run(sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID) -> uuid.UUID:
    """The run driven from T0 to its close without downtime."""
    clock = FakeClock(FIRST_STEP)
    await drive(PaperEngine(sessions, clock), clock, LAST_STEP)
    return prepared


async def run_checks(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> dict[str, CheckResult]:
    async with sessions() as session:
        return {
            "accounting": await check_accounting(session, run_id),
            "decisions": await check_decisions(session, run_id, since=T0, until=T_END),
            "look_ahead": await check_look_ahead(session, run_id),
            "data": await check_data(session, run_id, since=T0, until=T_END),
            "coverage": await check_coverage(session, run_id, now=AFTER),
        }


async def account_id(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, code: str) -> uuid.UUID:
    async with sessions() as session:
        found: uuid.UUID = (
            await session.execute(
                select(PaperAccount.id).where(PaperAccount.run_id == run_id, PaperAccount.code == code)
            )
        ).scalar_one()
    return found


def market_id(markets: list[MarketRef], asset: str) -> int:
    return next(m.market_id for m in markets if m.asset == asset)


def failed(results: dict[str, CheckResult]) -> dict[str, list[str]]:
    return {name: result.problems for name, result in results.items() if not result.ok}


# --- clean run ------------------------------------------------------------------------------------------


async def test_every_check_passes_on_the_clean_run(
    sessions: async_sessionmaker[AsyncSession], clean_run: uuid.UUID
) -> None:
    utama = await account_id(sessions, clean_run, "utama")
    async with sessions() as session:
        run = await session.get(PaperRun, clean_run)
        btc = (
            await session.execute(
                select(PaperDecision.action)
                .where(PaperDecision.account_id == utama, PaperDecision.asset == "BTC")
                .order_by(PaperDecision.decision_time)
            )
        ).scalars()
        actions = list(btc)
        fills = (await session.execute(select(func.count()).select_from(PaperFill))).scalar_one()
    assert run is not None
    assert run.status == "closed"
    assert actions == ["enter", "hold", "exit", "hold"]  # the data does what the module docstring says
    assert fills == 20  # 15 initial buys (utama, bh_ew5, five single-asset benchmarks) and 5 exits

    results = await run_checks(sessions, clean_run)
    assert failed(results) == {}

    accounting = results["accounting"].metrics
    assert (accounting["accounts"], accounting["fills"], accounting["marks"]) == (8, 20, 8 * 17)
    assert accounting["marks_unverified"] == 0
    assert accounting["by_account"]["kas"]["cash_idr"] == "500000.00"
    assert accounting["by_account"]["utama"]["quantities"] == {}  # everything sold at T0 + 8h
    assert set(accounting["by_account"]["bh_ew5"]["quantities"]) == set(ASSETS)
    assert all(summary["missing_hours"] == 0 for summary in accounting["by_account"].values())

    decisions = results["decisions"].metrics
    assert decisions["actions"] == {"enter": 5, "exit": 5, "hold": 10}
    assert (decisions["initial"], decisions["checked"], decisions["mismatches"]) == (5, 15, 0)

    look_ahead = results["look_ahead"].metrics
    assert (look_ahead["decisions"], look_ahead["fills"]) == (30, 20)

    data = results["data"].metrics
    assert set(data["markets"]) == {*(f"{asset}USDT" for asset in ASSETS), FX_SYMBOL}
    assert all(m["expected"] == m["stored"] == 16 * 60 for m in data["markets"].values())
    assert data["stale_timeframes"]["4h"] == data["stale_timeframes"]["1d"] == 0

    coverage = results["coverage"].metrics
    assert (coverage["scheduled"], coverage["on_time"], coverage["coverage_pct"]) == (15, 15, 100.0)

    async with sessions() as session:
        daily = await daily_check(session, clean_run, now=AFTER)
    assert daily.ok, daily.problems
    assert set(daily.metrics) == {"accounting", "decisions", "look_ahead", "data", "coverage"}
    assert daily.as_json()["metrics"]["decisions"]["checked"] == 15


# --- tampered data --------------------------------------------------------------------------------------


async def test_a_changed_fill_amount_fails_the_accounting_check(
    sessions: async_sessionmaker[AsyncSession], clean_run: uuid.UUID
) -> None:
    utama = await account_id(sessions, clean_run, "utama")
    sale = (PaperFill.account_id == utama, PaperFill.asset == "BTC", PaperFill.side == "sell")
    async with sessions() as session, session.begin():
        before = (await session.execute(select(PaperFill).where(*sale))).scalar_one()
        sold_at, stored_after = before.fill_time, before.cash_after_idr
        # Still a valid sale (cash = gross - fee - tax), so accounts.replay alone would accept it.
        await session.execute(
            update(PaperFill)
            .where(*sale)
            .values(
                fee_idr=PaperFill.fee_idr - Decimal("0.01"), cash_idr=PaperFill.cash_idr + Decimal("0.01")
            )
        )
    async with sessions() as session:
        marks = (
            await session.execute(
                select(PaperEquity.ts).where(PaperEquity.account_id == utama, PaperEquity.ts > sold_at)
            )
        ).scalars()
        later = sorted(marks)

    results = await run_checks(sessions, clean_run)
    assert set(failed(results)) == {"accounting"}
    when = f"utama:BTC:{sold_at.isoformat()}"
    fields = "cash_idr,market_value_idr,liquidation_value_idr,BTC.cash_idr"
    assert len(later) == 8  # T0 + 9h to t_end
    assert set(results["accounting"].problems) == {
        f"cash_after_mismatch:{when}:{stored_after}!={stored_after + Decimal('0.01')}",
        f"fill_mismatch:{when}:fee_idr,cash_idr",
        *(f"mark_mismatch:utama:{ts.isoformat()}:{fields}" for ts in later),
    }


async def test_a_candle_deleted_after_a_decision_fails_the_replay(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], clean_run: uuid.UUID
) -> None:
    btc = market_id(markets, "BTC")
    async with sessions() as session, session.begin():
        await session.execute(
            delete(candles).where(
                candles.c.market_id == btc, candles.c.timeframe == "4h", candles.c.open_time == T0
            )
        )

    results = await run_checks(sessions, clean_run)
    assert set(failed(results)) == {"decisions"}
    problems = results["decisions"].problems
    # T0 + 4h lost its newest 4h candle; T0 + 8h lost the peak since the entry, so X2 no longer exits.
    assert f"decision_mismatch:BTC:{(T0 + H4).isoformat()}:hold!=skip" in problems
    assert f"inputs_mismatch:BTC:{(T0 + H4).isoformat()}:4h" in problems
    assert f"decision_mismatch:BTC:{(T0 + 2 * H4).isoformat()}:exit!=hold" in problems
    assert all(":BTC:" in problem for problem in problems)
    assert results["decisions"].metrics["mismatches"] == 3  # every BTC decision after T0 read that candle


async def test_missing_minutes_fail_the_data_check_and_the_mark_prices(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], clean_run: uuid.UUID
) -> None:
    btc = market_id(markets, "BTC")
    gap = T0 + timedelta(hours=4, minutes=50)
    async with sessions() as session, session.begin():
        await session.execute(
            delete(candles).where(
                candles.c.market_id == btc,
                candles.c.timeframe == "1m",
                candles.c.open_time >= gap,
                candles.c.open_time < gap + 10 * MINUTE,
            )
        )

    results = await run_checks(sessions, clean_run)
    assert set(failed(results)) == {"accounting", "data"}
    assert results["data"].problems == [f"candles_incomplete:BTCUSDT:{950 / 960 * 100:.3f}<99.5"]
    market = results["data"].metrics["markets"]["BTCUSDT"]
    assert (market["stored"], market["gaps"], market["longest_gap_minutes"]) == (950, 1, 10)
    assert market["longest_gap_start"] == gap.isoformat()
    # The marks at T0 + 5h of utama, bh_ew5 and bh_btc priced BTC with the close of 04:59.
    last_minute = (T0 + timedelta(hours=5) - MINUTE).isoformat()
    assert results["accounting"].problems == [f"data_revised:BTCUSDT:{last_minute}:close:missing"]


async def test_a_wrong_mark_inserted_directly_fails_the_accounting_check(
    sessions: async_sessionmaker[AsyncSession], clean_run: uuid.UUID
) -> None:
    benchmark = await account_id(sessions, clean_run, "bh_ew5")
    ts = T_END + timedelta(minutes=10)
    async with sessions() as session, session.begin():
        last = (
            await session.execute(
                select(PaperEquity).where(PaperEquity.account_id == benchmark, PaperEquity.ts == T_END)
            )
        ).scalar_one()
        session.add(
            PaperEquity(
                account_id=benchmark,
                ts=ts,
                run_id=clean_run,
                cash_idr=last.cash_idr,
                market_value_idr=last.market_value_idr + Decimal(1),
                liquidation_value_idr=last.liquidation_value_idr,
                positions=dict(last.positions),
            )
        )

    results = await run_checks(sessions, clean_run)
    assert set(failed(results)) == {"accounting"}
    assert results["accounting"].problems == [f"mark_mismatch:bh_ew5:{ts.isoformat()}:market_value_idr"]


# --- downtime -------------------------------------------------------------------------------------------


async def test_downtime_lowers_the_coverage_but_every_decision_replays(
    sessions: async_sessionmaker[AsyncSession], prepared: uuid.UUID
) -> None:
    clock = FakeClock(FIRST_STEP)
    paper = PaperEngine(sessions, clock)
    await drive(paper, clock, T0 + timedelta(hours=3, seconds=5))
    back = T0 + timedelta(hours=12, minutes=30, seconds=5)  # down from T0 + 3h30m
    jump(clock, back)
    await drive(paper, clock, LAST_STEP)

    results = await run_checks(sessions, prepared)
    assert failed(results) == {"coverage": ["coverage_low:0.00<95.0"]}
    coverage = results["coverage"].metrics
    assert (coverage["on_time"], coverage["late"], coverage["skipped"]) == (0, 5, {"superseded": 10})
    decisions = results["decisions"].metrics
    assert decisions["actions"] == {"enter": 5, "exit": 5, "skip": 10}
    assert (decisions["not_replayed"], decisions["checked"], decisions["mismatches"]) == (10, 5, 0)
    async with sessions() as session:
        exits = (await session.execute(select(PaperFill.fill_time).where(PaperFill.side == "sell"))).scalars()
        assert set(exits) == {back.replace(second=0) + MINUTE}  # filled at the price when it was processed

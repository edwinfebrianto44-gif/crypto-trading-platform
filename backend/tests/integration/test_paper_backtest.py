"""Backtest from stored candles (app/paper/backtest.py ``run_backtest``, BLUEPRINT.md §13).

The five watchlist assets get synthetic Binance <ASSET>USDT candles: 4h from 300 candles before START to the
end, 1d from 300 days before START. Every asset rises 0.05% per 4h; BTC's candle that opens 24 h after START
falls 15% and the next six rise 5% each, so risk_overlay_v1 exits BTC with X2 and enters again. USDTIDR has
1h candles from START to the end. Loading them from the database must give exactly what ``simulate`` gives
for the same candles in memory.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.market.candles import Candle
from app.market.timeframes import Timeframe, close_time_for
from app.models import candles
from app.paper.backtest import IDR, USDT, BacktestDataError, run_backtest, simulate
from app.paper.config import RunConfig
from app.paper.features import Series
from app.repositories.market import FX_SYMBOL, MarketRef, dt_to_ms, ensure_fx_market, upsert_candles
from app.ta.bars import Bar

pytestmark = pytest.mark.integration

START = datetime(2026, 3, 1, tzinfo=UTC)
END = START + timedelta(days=3)
H4 = timedelta(hours=4)
ASSETS = ("BTC", "ETH", "SOL", "BNB", "XRP")
BASE_USDT = {"BTC": 100_000.0, "ETH": 3_000.0, "SOL": 150.0, "BNB": 600.0, "XRP": 2.0}
WARMUP = 300
WICK = 0.002
CONFIG = RunConfig()


def candle(
    symbol: str, timeframe: Timeframe, opened: datetime, open_: float, close: float, volume: float
) -> Candle:
    """Up candles: high 0.2% above the close, low 0.1% below the open; down candles the other way round."""
    if close >= open_:
        high, low = close * (1 + WICK), open_ * (1 - WICK / 2)
    else:
        high, low = open_ * (1 + WICK / 2), close * (1 - WICK)
    open_ms = dt_to_ms(opened)
    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_ms,
        close_time=close_time_for(open_ms, timeframe),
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


def four_hour_candles(asset: str) -> list[Candle]:
    """Candle k opens at START + k x 4h, from k = -300 to the last one before END."""
    first = -WARMUP
    count = WARMUP + int((END - START) / H4)
    price, found = BASE_USDT[asset], []
    for k in range(first, first + count):
        step = 1.0005
        if asset == "BTC" and k == 6:
            step = 0.85
        elif asset == "BTC" and 7 <= k <= 12:
            step = 1.05
        found.append(candle(f"{asset}USDT", Timeframe.H4, START + k * H4, price, price * step, 1000.0))
        price *= step
    return found


def daily_candles(asset: str) -> list[Candle]:
    """1d candles from 300 days before START to the day before END, rising 0.3% a day."""
    days = WARMUP + int((END - START) / timedelta(days=1))
    price, found = BASE_USDT[asset] * 0.4, []
    for d in range(-WARMUP, days - WARMUP):
        found.append(
            candle(f"{asset}USDT", Timeframe.D1, START + timedelta(days=d), price, price * 1.003, 6000.0)
        )
        price *= 1.003
    return found


def fx_candles(first: datetime = START) -> list[Candle]:
    """USDTIDR 1h candles from ``first`` to END (inclusive), one rupiah higher every hour."""
    hours = int((END - first) / timedelta(hours=1))
    return [
        candle(FX_SYMBOL, Timeframe.H1, first + timedelta(hours=h), 16_000.0 + h, 16_001.0 + h, 50.0)
        for h in range(hours + 1)
    ]


def as_series(timeframe: Timeframe, stored: list[Candle]) -> Series:
    bars = [Bar(c.open_time, c.open, c.high, c.low, c.close) for c in stored]
    return Series(timeframe, bars, [c.volume for c in stored])


STORED = {asset: (four_hour_candles(asset), daily_candles(asset)) for asset in ASSETS}
MEMORY = {
    asset: {Timeframe.H4: as_series(Timeframe.H4, four), Timeframe.D1: as_series(Timeframe.D1, day)}
    for asset, (four, day) in STORED.items()
}


async def store_candles(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], *, fx_from: datetime | None = START
) -> None:
    """The asset candles, and the USDTIDR market with its 1h candles from ``fx_from`` (none when None)."""
    by_asset = {market.asset: market for market in markets}
    assert sorted(by_asset) == sorted(ASSETS)
    async with sessions() as session, session.begin():
        for asset, (four, day) in STORED.items():
            await upsert_candles(session, by_asset[asset].market_id, [*four, *day], source="rest")
        if fx_from is not None:
            fx = await ensure_fx_market(session)
            await upsert_candles(session, fx.market_id, fx_candles(fx_from), source="rest")


async def test_the_database_path_gives_what_simulate_gives_for_the_same_candles(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    await store_candles(sessions, markets)
    async with sessions() as session:
        result = await run_backtest(session, assets=ASSETS, start=START, end=END, config=CONFIG)
    rates = {c.open_time: c.open for c in fx_candles()}
    assert result == simulate(MEMORY, assets=ASSETS, start=START, end=END, config=CONFIG, fx=rates)
    assert result.currency == IDR
    assert result.benchmarks_missing == ()
    assert [a.code for a in result.accounts] == [
        "utama",
        "bh_ew5",
        "bh_btc",
        "bh_eth",
        "bh_sol",
        "bh_bnb",
        "bh_xrp",
        "kas",
    ]
    btc = [(d.time, d.action, d.reasons[0]) for d in result.decisions_of("BTC") if d.action != "hold"]
    assert btc == [(START + 7 * H4, "exit", "X2"), (START + 13 * H4, "enter", "N")]
    assert all(d.action == "hold" for asset in ASSETS[1:] for d in result.decisions_of(asset))
    assert result.candles["BTC:4h"] == WARMUP + 18
    assert result.fx_rates == 19


async def test_usdt_mode_needs_no_usdt_idr_history_and_idr_mode_says_so(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    await store_candles(sessions, markets, fx_from=None)
    async with sessions() as session:
        with pytest.raises(BacktestDataError, match=r"currency='USDT'"):
            await run_backtest(session, assets=ASSETS, start=START, end=END, config=CONFIG)
        result = await run_backtest(
            session, assets=ASSETS, start=START, end=END, config=CONFIG, currency=USDT
        )
    assert result == simulate(MEMORY, assets=ASSETS, start=START, end=END, config=CONFIG)
    assert (result.currency, result.fx_rates) == (USDT, 0)


async def test_usdt_idr_history_that_starts_late_is_refused(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    await store_candles(sessions, markets, fx_from=START + timedelta(days=1))
    async with sessions() as session:
        with pytest.raises(BacktestDataError) as caught:
            await run_backtest(session, assets=ASSETS, start=START, end=END, config=CONFIG)
    (problem,) = caught.value.problems
    assert problem.startswith(f"{FX_SYMBOL} 1h: no open at 6 of the 19 4h boundaries")
    assert "currency='USDT'" in problem


async def test_a_gap_in_the_stored_candles_and_an_unknown_asset_are_refused(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    await store_candles(sessions, markets)
    eth = next(m.market_id for m in markets if m.asset == "ETH")
    async with sessions() as session, session.begin():
        await session.execute(
            delete(candles).where(
                candles.c.market_id == eth,
                candles.c.timeframe == "4h",
                candles.c.open_time == START + 2 * H4,
            )
        )
    async with sessions() as session:
        with pytest.raises(BacktestDataError) as caught:
            await run_backtest(session, assets=ASSETS, start=START, end=END, config=CONFIG)
        assert caught.value.problems == (
            "ETH 4h: 1 gaps, 317 of 318 candles; first gap after 2026-03-01 04:00 UTC",
        )
        with pytest.raises(BacktestDataError, match="DOGE: no active Binance DOGEUSDT market"):
            await run_backtest(session, assets=("DOGE",), start=START, end=END, config=CONFIG)

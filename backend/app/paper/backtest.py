"""Backtest of ``risk_overlay_v1`` on stored candles (docs/paper-trading/BLUEPRINT.md §6, §9, §13).

Virtual money only: nothing here talks to an exchange. Every result is labelled "BACKTEST, bukan hasil uji
forward" and is kept apart from the forward run (§3, §13).

The backtest runs the live engine's own code on history:

- decision times: ``engine.decision_times``, every 4h close after ``start`` and before ``end``. Only the
  strategy account ``utama`` decides; the initial allocation of every account is decided at ``start``.
- accounts: ``engine.account_plan`` (capital / n per asset for ``utama`` and ``bh_ew5``, the whole capital for
  each ``bh_<asset>`` that has data, ``kas``).
- features: ``features.compute_features`` on the 300 newest closed 4h and 1d candles (``LOOKBACK``), the
  window that ``features.load_series`` gives the live engine.
- decisions: ``strategy.decide`` with ``engine.sleeve_state`` built from the fills so far (24-hour rules
  from decision times, the highest close since entry from the fill time).
- fills, costs and values: ``accounts.buy_with_cash``, ``sell_all``, ``apply``, ``market_value`` and
  ``liquidation_value``; prices with ``prices.to_decimal`` and ``prices.mid_price``.
- metrics: ``app.paper.metrics``.

Differences from the forward run:

- Lower timeframes. 5m, 15m and 1h are passed as empty Series. ``decide`` reads only ``Features.strategy``,
  which comes from 4h and 1d, and ``inputs_sha256`` covers only 4h and 1d, so the decisions and input hashes
  are the ones the live engine gets from the same 4h and 1d candles. Report-only values (24h change, trends
  and patterns of the lower timeframes, the multi-timeframe note) are missing.
- Fill price and time. A decision at t fills at the open of the 4h candle that starts at t, the first price
  after the decision. The live engine fills at the open of the first 1m candle after the decision was
  processed (§5), normally t + 1 minute. Both are the first price after the decision, but not the same one.
- 24-hour counters. ``SleeveState`` measures the X1 minimum hold, the re-entry cooldown and the entry limit
  from decision times, live and here, so a counter allows the action at the 6th decision (24 h) in both.
  ``DecisionRecord.at_24h_boundary`` marks decisions taken exactly at that limit (for the record only).
- Prices. IDR price = Binance USDT price x USDT/IDR, the open of the 1h USDTIDR candle that starts at the fill
  or mark time. The live engine uses 1m candles: the open of the fill minute, and for a mark the close of the
  minute before it. Without USDT/IDR history the backtest runs in USDT mode: the rate is 1 and every amount is
  in USDT, so returns are comparable with IDR mode and amounts are not.
- Marks. Every account is valued at every 4h close from ``start`` to ``end`` (live: every hour), at the close
  of the 4h candle that ends then, with the fills before that time as the live marks. The mark at ``start``
  is therefore the capital in cash.

Metrics (§9) use the liquidation values at 00:00 UTC: total return and P/L of the final value, the maximum
drawdown, and the Sharpe ratio of the daily returns with its bootstrap interval, the interval only when
``metrics.sharpe`` gives a value. The maximum drawdown is also given for the 4h marks.

Data is refused on gaps, like the signals backtest (app/research/). The 4h and 1d candles of every strategy
asset must be complete from 300 candles before ``start`` (the live engine's window) to the last candle the
period uses, the 4h candles of a benchmark-only asset from ``start`` to ``end``, and in IDR mode the USDT/IDR
rate at every 4h boundary from ``start`` to ``end``. Anything missing raises BacktestDataError; nothing is
filled in. A benchmark asset without any candle in the period is left out and listed. ``dataset_hash`` covers
the OHLC of every candle used and the USDT/IDR rates used; ``volume_sha256`` covers the volumes, which the
entry rule reads.

A limit of the reused code: ``features.max_close_since`` only sees the candles it is given, the 300-candle 4h
window (50 days). For a position held longer than that, X2's "highest close since the entry" is the highest
close of the last 50 days. The 30-day forward run never holds that long; this backtest can.
``DecisionRecord.peak_since_entry`` is the highest close since the entry over all loaded candles, so the
report counts the decisions where the two differ.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.market.timeframes import Timeframe, floor_open_time, last_closed_open_time
from app.models import PaperFill, PaperRun
from app.models.market import candles
from app.paper import metrics
from app.paper.accounts import (
    BUY,
    CENT,
    SELL,
    Costs,
    Fill,
    Sleeve,
    apply,
    buy_with_cash,
    liquidation_value,
    market_value,
    sell_all,
)
from app.paper.config import CASH, EQUAL_WEIGHT, FROZEN_MODULES, UTAMA, RunConfig, code_hash, config_hash
from app.paper.engine import INITIAL, account_plan, decision_times, sleeve_state
from app.paper.features import FEATURE_TIMEFRAMES, LOOKBACK, REQUIRED_TIMEFRAMES, Series, compute_features
from app.paper.prices import market_ids, mid_price, to_decimal
from app.paper.strategy import ENTER, EXIT, HOLD, SKIP, decide
from app.repositories.market import FX_SYMBOL, dt_to_ms, fx_market, ms_to_dt
from app.repositories.signals import load_bars
from app.ta.bars import Bar, dataset_hash, gaps

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

BACKTEST_VERSION = 1
LABEL = "BACKTEST, bukan hasil uji forward"
IDR = "IDR"
USDT = "USDT"
CURRENCIES = (IDR, USDT)
WARMUP_CANDLES = LOOKBACK  # 4h and 1d candles before ``start``: the window the live engine loads
FX_SERIES = f"{FX_SYMBOL}:1h"
# The frozen modules (code_hash(), as the forward run records it) plus this module, which prices the backtest.
BACKTEST_MODULES = (*FROZEN_MODULES, "app.paper.backtest")
EXIT_HORIZONS = (("24h", timedelta(hours=24)), ("72h", timedelta(hours=72)), ("7d", timedelta(days=7)))
H4 = Timeframe.H4
D1 = Timeframe.D1
H4_MS = H4.duration_ms
D1_MS = D1.duration_ms
STEP = timedelta(milliseconds=H4_MS)
STEP_HOURS = STEP / timedelta(hours=1)
ZERO = Decimal(0)
ONE = Decimal(1)
LOWER_TIMEFRAMES = tuple(tf for tf in FEATURE_TIMEFRAMES if tf not in REQUIRED_TIMEFRAMES)


class BacktestDataError(ValueError):
    """The candles or the USDT/IDR rates do not cover the period. ``problems`` lists every finding."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))


# --- results ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """One decision of the strategy account, as the live engine would store it in ``paper_decisions``."""

    asset: str
    time: datetime  # decision time, a 4h close
    action: str  # hold, enter, exit or skip
    reasons: tuple[str, ...]
    inputs: dict[str, Any]  # Features.strategy: everything decide() read
    inputs_sha256: str
    data_cutoff: datetime | None
    risk_fraction: float | None
    holding: bool  # the sleeve held its asset before the decision
    # The action happened only because a fill here is at its decision time (module docstring): an X1 exit
    # exactly min_hold_hours after the entry or an entry exactly reentry_cooldown_hours after the exit.
    at_24h_boundary: bool
    # Highest 4h close since the entry over every loaded candle; None without a position. The decision used
    # inputs["max_close_since_entry"], the highest close inside the 300-candle window.
    peak_since_entry: float | None


@dataclass(frozen=True, slots=True)
class FillEvent:
    """One simulated fill (the amounts of a ``paper_fills`` row)."""

    account: str
    asset: str
    decision_time: datetime
    time: datetime  # open time of the 4h candle whose open is the price: the decision time
    reasons: tuple[str, ...]  # ("initial_allocation",) or the decision's reasons
    price_usdt: Decimal
    usdt_idr: Decimal  # 1 in USDT mode
    fill: Fill
    cash_before: Decimal
    cash_after: Decimal
    risk: Decimal | None  # 1R of an entry: position at the mid price x risk_fraction (as report.py does)

    @property
    def initial(self) -> bool:
        return INITIAL in self.reasons


@dataclass(frozen=True, slots=True)
class Mark:
    """Value of one account at one 4h close, before the fills at that time."""

    time: datetime
    cash: Decimal
    market_value: Decimal
    liquidation_value: Decimal


@dataclass(frozen=True, slots=True)
class DrawdownResult:
    max_drawdown: float  # positive fraction: 0.25 is 25% below the peak
    peak_time: datetime
    trough_time: datetime
    recovered: bool


@dataclass(frozen=True, slots=True)
class CostTotals:
    fills: int
    fee: Decimal
    tax: Decimal
    slippage: Decimal

    @property
    def total(self) -> Decimal:
        return self.fee + self.tax + self.slippage


@dataclass(frozen=True, slots=True)
class SleeveEnd:
    """One sleeve at the end, valued at the final mark price."""

    asset: str
    initial_cash: Decimal
    cash: Decimal
    quantity: Decimal
    market_value: Decimal  # cash + position at the mid price
    liquidation_value: Decimal  # cash + what selling the position would return

    @property
    def holding(self) -> bool:
        return self.quantity > 0


@dataclass(frozen=True, slots=True)
class AccountResult:
    code: str
    kind: str  # strategy or benchmark
    strategy: str  # risk_overlay_v1, buy_and_hold or cash
    initial: Decimal  # the capital, as paper_accounts.initial_cash_idr
    sleeves: tuple[SleeveEnd, ...]
    fills: tuple[FillEvent, ...]
    marks: tuple[Mark, ...]
    total_return: float  # final liquidation value / initial - 1
    pnl: Decimal  # final liquidation value - initial
    drawdown_daily: DrawdownResult | None  # liquidation values at 00:00 UTC
    drawdown_market: DrawdownResult | None  # market values at every 4h mark
    drawdown_liquidation: DrawdownResult | None  # liquidation values at every 4h mark
    daily_returns: int
    sharpe: float | None
    sharpe_interval: tuple[float, float] | None
    round_trips: tuple[metrics.RoundTrip, ...]
    open_legs: tuple[metrics.FillRecord, ...]
    trades: metrics.TradeStats
    costs: CostTotals  # every fill
    strategy_costs: CostTotals  # fills after the initial allocation

    @property
    def final(self) -> Mark:
        return self.marks[-1]


@dataclass(frozen=True, slots=True)
class SleeveComparison:
    """A sleeve of ``utama`` against the same sleeve of ``bh_ew5`` at the end: the decision value (§9)."""

    asset: str
    strategy_value: Decimal  # liquidation value
    benchmark_value: Decimal
    difference: Decimal
    difference_pct: float  # of the sleeve's starting cash, as a fraction
    strategy_fills: int  # fills after the initial allocation
    holding_at_end: bool


@dataclass(frozen=True, slots=True)
class ExitReview:
    """An exit of ``utama`` and the price change after it (§9 "keluar vs tetap memegang")."""

    asset: str
    decision_time: datetime
    exit_time: datetime
    reasons: tuple[str, ...]
    exit_price: Decimal  # mid price of the fill, before costs
    later_prices: dict[str, Decimal | None]  # mark prices at +24h, +72h, +7d and the end
    changes: dict[str, float | None]  # metrics.exit_vs_hold: negative when the price fell after the exit


@dataclass(frozen=True, slots=True)
class BacktestResult:
    version: int
    strategy: str
    currency: str  # IDR or USDT
    assets: tuple[str, ...]
    start: datetime
    end: datetime
    warmup_candles: int
    benchmarks_missing: tuple[str, ...]  # benchmark assets without candles in the period
    config: RunConfig
    config_sha256: str
    code_sha256: str  # code_hash(): the frozen modules, as the forward run records them
    backtest_sha256: str  # the frozen modules and app.paper.backtest
    dataset_hash: str
    volume_sha256: str
    candles: dict[str, int]  # "BTC:4h": candles used, warm-up included
    fx_rates: int  # USDT/IDR rates used; 0 in USDT mode
    decisions: tuple[DecisionRecord, ...]
    accounts: tuple[AccountResult, ...]
    sleeves: tuple[SleeveComparison, ...]
    exits: tuple[ExitReview, ...]

    def account(self, code: str) -> AccountResult:
        for account in self.accounts:
            if account.code == code:
                return account
        raise KeyError(code)

    @property
    def costs(self) -> Costs:
        return self.config.cost_model()

    def decisions_of(self, asset: str) -> list[DecisionRecord]:
        return [decision for decision in self.decisions if decision.asset == asset]


# --- period and data --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Period:
    start: datetime
    end: datetime
    marks: tuple[datetime, ...]  # start, start + 4h, ..., end
    decisions: tuple[datetime, ...]  # after start and before end (engine.decision_times)

    @property
    def start_ms(self) -> int:
        return dt_to_ms(self.start)

    @property
    def end_ms(self) -> int:
        return dt_to_ms(self.end)

    @property
    def first_4h(self) -> int:
        return self.start_ms - WARMUP_CANDLES * H4_MS

    @property
    def last_4h(self) -> int:
        return self.end_ms - H4_MS  # its close is the final mark

    @property
    def first_1d(self) -> int:
        return floor_open_time(self.start_ms, D1) - WARMUP_CANDLES * D1_MS

    @property
    def last_1d(self) -> int:
        latest = self.decisions[-1] if self.decisions else self.start
        return last_closed_open_time(dt_to_ms(latest), D1)


def _period(start: datetime, end: datetime) -> _Period:
    for name, moment in (("start", start), ("end", end)):
        if moment.utcoffset() is None:
            raise ValueError(f"{name} {moment.isoformat()} has no time zone")
        ms = dt_to_ms(moment)
        if moment.microsecond or floor_open_time(ms, H4) != ms:
            raise ValueError(f"{name} {moment.isoformat()} is not a 4h close (00, 04, ..., 20 UTC)")
    first, last = start.astimezone(UTC), end.astimezone(UTC)
    if last <= first:
        raise ValueError("end must be after start")
    count = (last - first) // STEP
    marks = tuple(first + k * STEP for k in range(count + 1))
    return _Period(first, last, marks, tuple(decision_times(first, last, last, STEP)))


def _iso(ms: int) -> str:
    return ms_to_dt(ms).strftime("%Y-%m-%d %H:%M UTC")


def _window(
    asset: str, series: Series | None, timeframe: Timeframe, first: int, last: int, problems: list[str]
) -> Series:
    """The candles of ``series`` with first <= open_time <= last. Records a problem unless all are there."""
    label = f"{asset} {timeframe.value}"
    needed = f"needed from {_iso(first)} to {_iso(last)}"
    if series is None:
        problems.append(f"{label}: no candles; {needed}")
        return Series(timeframe, [], [])
    if series.timeframe is not timeframe:
        raise ValueError(f"{label}: the series holds {series.timeframe.value} candles")
    if len(series.bars) != len(series.volumes):
        raise ValueError(f"{label}: {len(series.bars)} candles but {len(series.volumes)} volumes")
    keep = [i for i, bar in enumerate(series.bars) if first <= bar.open_time <= last]
    bars = [series.bars[i] for i in keep]
    volumes = [series.volumes[i] for i in keep]
    if not bars:
        problems.append(f"{label}: no candles; {needed}")
        return Series(timeframe, bars, volumes)
    if bars[0].open_time != first or bars[-1].open_time != last:
        problems.append(
            f"{label}: candles from {_iso(bars[0].open_time)} to {_iso(bars[-1].open_time)}; {needed} "
            f"(warm-up of {WARMUP_CANDLES} candles included for strategy assets)"
        )
    found = gaps(bars, timeframe.duration_ms)
    if found:
        expected = (last - first) // timeframe.duration_ms + 1
        problems.append(
            f"{label}: {len(found)} gaps, {len(bars)} of {expected} candles; "
            f"first gap after {_iso(found[0][0])}"
        )
    return Series(timeframe, bars, volumes)


@dataclass(frozen=True, slots=True)
class _Prices:
    """The candles one asset uses, with lookups by open time."""

    four: Series
    daily: Series | None
    four_times: list[int]
    daily_times: list[int]
    by_open: dict[int, Bar]

    @classmethod
    def of(cls, four: Series, daily: Series | None) -> _Prices:
        return cls(
            four=four,
            daily=daily,
            four_times=[bar.open_time for bar in four.bars],
            daily_times=[] if daily is None else [bar.open_time for bar in daily.bars],
            by_open={bar.open_time: bar for bar in four.bars},
        )


@dataclass(frozen=True, slots=True)
class _Market:
    prices: dict[str, _Prices]
    rates: dict[int, Decimal] | None  # USDT/IDR per 4h boundary; None in USDT mode

    def rate(self, ms: int) -> Decimal:
        return ONE if self.rates is None else self.rates[ms]

    def fill_quote(self, asset: str, ms: int) -> tuple[Decimal, Decimal, Decimal]:
        """(USDT price, USDT/IDR, mid price) of a fill at ``ms``: the open of the 4h candle starting then."""
        price = to_decimal(self.prices[asset].by_open[ms].open)
        rate = self.rate(ms)
        return price, rate, mid_price(price, rate)

    def mark_mid(self, asset: str, ms: int) -> Decimal:
        """Mid price at the 4h close ``ms``: the close of the 4h candle that ends then."""
        price = to_decimal(self.prices[asset].by_open[ms - H4_MS].close)
        return mid_price(price, self.rate(ms))


def _rates(fx: Mapping[int, float] | None, period: _Period, problems: list[str]) -> dict[int, Decimal] | None:
    if fx is None:
        return None
    needed = [dt_to_ms(moment) for moment in period.marks]
    missing = [ms for ms in needed if ms not in fx]
    if missing:
        problems.append(
            f"{FX_SYMBOL} 1h: no open at {len(missing)} of the {len(needed)} 4h boundaries from "
            f"{_iso(needed[0])} to {_iso(needed[-1])} (first {_iso(missing[0])}); store USDT/IDR 1h candles "
            "for the period, choose a period they cover, or run the backtest in USDT mode (currency='USDT')"
        )
    invalid = [ms for ms in needed if ms in fx and not (math.isfinite(fx[ms]) and fx[ms] > 0)]
    if invalid:
        problems.append(f"{FX_SYMBOL} 1h: rate not positive at {_iso(invalid[0])}")
    return {ms: to_decimal(fx[ms]) for ms in needed if ms in fx}


def _hashes(market: _Market) -> tuple[str, str, dict[str, int]]:
    """dataset_hash of the OHLC of every candle used plus the USDT/IDR rates used (as candles whose four
    prices are the rate), the SHA-256 of the volumes, and the candle count per series."""
    named: list[tuple[str, list[Bar]]] = []
    counts: dict[str, int] = {}
    volumes = hashlib.sha256()
    for asset in sorted(market.prices):
        data = market.prices[asset]
        for series in (data.four, data.daily):
            if series is None:
                continue
            name = f"{asset}:{series.timeframe.value}"
            named.append((name, series.bars))
            counts[name] = len(series.bars)
            for bar, volume in zip(series.bars, series.volumes, strict=True):
                volumes.update(f"{name},{bar.open_time},{volume!r}\n".encode())
    if market.rates is not None:
        rates = [
            Bar(ms, float(rate), float(rate), float(rate), float(rate)) for ms, rate in market.rates.items()
        ]
        named.append((FX_SERIES, sorted(rates, key=lambda bar: bar.open_time)))
    return dataset_hash(named), volumes.hexdigest(), counts


# --- simulation -------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Book:
    """One account while the simulation runs."""

    code: str
    kind: str
    strategy: str
    initial: Decimal
    starting: dict[str, Decimal]
    sleeves: dict[str, Sleeve]
    fills: list[FillEvent] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)


@dataclass(slots=True)
class _Peak:
    """Running highest 4h close since the last entry, over every loaded candle."""

    upto: int = 0  # candles before this index are in ``best``
    best: float | None = None

    def reset(self, first: int) -> None:
        self.upto, self.best = first, None

    def through(self, bars: Sequence[Bar], stop: int) -> float | None:
        for bar in bars[self.upto : stop]:
            self.best = bar.close if self.best is None else max(self.best, bar.close)
        self.upto = max(self.upto, stop)
        return self.best


def _first_closed_after(data: _Prices, ms: int) -> int:
    """Index of the first 4h candle that closes after ``ms``, the first one features.max_close_since counts
    for an entry at ``ms`` (its close time open + 4h - 1 ms is after ``ms``)."""
    return bisect_right(data.four_times, ms - H4_MS + 1)


def _tail(series: Series, stop: int) -> Series:
    """The LOOKBACK newest of ``series[:stop]``: the window features.load_series gives the live engine."""
    first = max(0, stop - LOOKBACK)
    return Series(series.timeframe, series.bars[first:stop], series.volumes[first:stop])


def _risk(fill: Fill, fraction: float | None) -> Decimal | None:
    """1R of an entry as app/paper/report.py derives it: the position at the mid price x risk_fraction."""
    if fraction is None or not math.isfinite(fraction):
        return None
    value = (fill.quantity * fill.mid_price_idr * Decimal(str(fraction))).quantize(CENT)
    return value if value > 0 else None


def _fill(
    book: _Book,
    asset: str,
    action: str,
    moment: datetime,
    reasons: tuple[str, ...],
    risk_fraction: float | None,
    market: _Market,
    costs: Costs,
) -> FillEvent:
    """Fill ``action`` for one sleeve at the open of the 4h candle that starts at ``moment``, with the checks
    of engine._fill_one. The live engine cancels a fill that fails them; that cannot happen when the fills
    follow decide(), so here it raises."""
    sleeve = book.sleeves[asset]
    price, rate, mid = market.fill_quote(asset, dt_to_ms(moment))
    if action == ENTER:
        if sleeve.holding or sleeve.cash_idr <= 0:
            raise RuntimeError(f"{book.code} {asset}: entry at {moment.isoformat()} with nothing to buy")
        fill = buy_with_cash(sleeve.cash_idr, mid, costs)
    else:
        if not sleeve.holding:
            raise RuntimeError(f"{book.code} {asset}: exit at {moment.isoformat()} with nothing to sell")
        fill = sell_all(sleeve.quantity, mid, costs)
    after = apply(sleeve, fill)
    book.sleeves[asset] = after
    event = FillEvent(
        account=book.code,
        asset=asset,
        decision_time=moment,
        time=moment,
        reasons=reasons,
        price_usdt=price,
        usdt_idr=rate,
        fill=fill,
        cash_before=sleeve.cash_idr,
        cash_after=after.cash_idr,
        risk=_risk(fill, risk_fraction) if fill.side == BUY else None,
    )
    book.fills.append(event)
    return event


def _mark(book: _Book, moment: datetime, market: _Market, costs: Costs) -> Mark:
    """Cash plus holdings at the 4h close, like engine._mark_one: the sum of the sleeves, or the initial cash
    of an account without sleeves."""
    if not book.sleeves:
        return Mark(moment, book.initial, book.initial, book.initial)
    ms = dt_to_ms(moment)
    cash = value = liquid = ZERO
    for asset, sleeve in book.sleeves.items():
        cash += sleeve.cash_idr
        if sleeve.holding:
            mid = market.mark_mid(asset, ms)
            value += market_value(sleeve.quantity, mid)
            liquid += liquidation_value(sleeve.quantity, mid, costs)
    return Mark(moment, cash, cash + value, cash + liquid)


def _boundary(action: str, reasons: tuple[str, ...], checks: Mapping[str, Any], config: RunConfig) -> bool:
    params = config.strategy
    if action == EXIT and reasons[:1] == ("X1",):
        held = checks.get("hours_since_entry")
        return isinstance(held, float) and held < params.min_hold_hours + STEP_HOURS
    if action == ENTER:
        since = checks.get("hours_since_exit")
        return isinstance(since, float) and since < params.reentry_cooldown_hours + STEP_HOURS
    return False


def _decide(
    asset: str,
    moment: datetime,
    book: _Book,
    rows: list[PaperFill],
    peak: _Peak,
    market: _Market,
    config: RunConfig,
    costs: Costs,
) -> DecisionRecord:
    """One decision of the strategy account and its fill, as engine._decide_asset and engine._fill_one."""
    data = market.prices[asset]
    if data.daily is None:
        raise RuntimeError(f"{asset}: a strategy asset without daily candles")
    ms = dt_to_ms(moment)
    state = sleeve_state(rows, moment)
    closed_4h = bisect_right(data.four_times, ms - H4_MS)
    closed_1d = bisect_right(data.daily_times, last_closed_open_time(ms, D1))
    windows = {
        H4: _tail(data.four, closed_4h),
        D1: _tail(data.daily, closed_1d),
        **{timeframe: Series(timeframe, [], []) for timeframe in LOWER_TIMEFRAMES},
    }
    features = compute_features(asset, moment, windows, config.strategy, entry_time=state.last_entry_at)
    peak_since_entry = peak.through(data.four.bars, closed_4h) if state.holding else None
    if features.required_ok:
        decision = decide(features.strategy, state, config.strategy, moment)
        action, reasons, fraction = decision.action, decision.reasons, decision.risk_fraction
        boundary = _boundary(action, reasons, decision.checks, config)
    else:  # the live engine records skip (data_missing); the data checks make this unreachable here
        action, reasons, fraction, boundary = SKIP, ("data_missing", *features.missing), None, False
    if action in (ENTER, EXIT):
        event = _fill(book, asset, action, moment, reasons, fraction, market, costs)
        rows.append(PaperFill(side=event.fill.side, fill_time=event.time))
        if event.fill.side == BUY:
            peak.reset(_first_closed_after(data, ms))
    return DecisionRecord(
        asset=asset,
        time=moment,
        action=action,
        reasons=reasons,
        inputs=dict(features.strategy),
        inputs_sha256=features.inputs_sha256,
        data_cutoff=features.data_cutoff,
        risk_fraction=fraction,
        holding=state.holding,
        at_24h_boundary=boundary,
        peak_since_entry=peak_since_entry,
    )


def _drawdown(points: Sequence[tuple[datetime, Decimal]]) -> DrawdownResult | None:
    values = [value for _, value in points]
    if not values or min(values) <= 0:
        return None
    found = metrics.max_drawdown(values)
    return DrawdownResult(
        max_drawdown=found.max_drawdown,
        peak_time=points[found.peak_index][0],
        trough_time=points[found.trough_index][0],
        recovered=found.recovered,
    )


def _costs(events: Iterable[FillEvent]) -> CostTotals:
    chosen = list(events)
    return CostTotals(
        fills=len(chosen),
        fee=sum((e.fill.fee_idr for e in chosen), ZERO),
        tax=sum((e.fill.tax_idr for e in chosen), ZERO),
        slippage=sum((e.fill.slippage_idr for e in chosen), ZERO),
    )


def _account_result(book: _Book, market: _Market, period: _Period, config: RunConfig) -> AccountResult:
    costs = config.cost_model()
    marks = tuple(book.marks)
    final = marks[-1]
    pnl = final.liquidation_value - book.initial
    liquid = [(mark.time, mark.liquidation_value) for mark in marks]
    returns = metrics.daily_returns(metrics.daily_values(liquid))
    periods = config.sharpe_periods_per_year
    sharpe = metrics.sharpe(returns, periods_per_year=periods)
    interval = metrics.sharpe_interval(returns, periods_per_year=periods) if sharpe is not None else None
    records = [
        metrics.FillRecord(
            asset=e.asset,
            side=e.fill.side,
            time=e.time,
            quantity=e.fill.quantity,
            cash_idr=e.fill.cash_idr,
            risk_idr=e.risk,
        )
        for e in book.fills
    ]
    closed, open_legs = metrics.round_trips(records)
    sleeves = []
    for asset, sleeve in book.sleeves.items():
        value = liquidation = ZERO
        if sleeve.holding:
            mid = market.mark_mid(asset, period.end_ms)
            value = market_value(sleeve.quantity, mid)
            liquidation = liquidation_value(sleeve.quantity, mid, costs)
        sleeves.append(
            SleeveEnd(
                asset=asset,
                initial_cash=book.starting[asset],
                cash=sleeve.cash_idr,
                quantity=sleeve.quantity,
                market_value=sleeve.cash_idr + value,
                liquidation_value=sleeve.cash_idr + liquidation,
            )
        )
    return AccountResult(
        code=book.code,
        kind=book.kind,
        strategy=book.strategy,
        initial=book.initial,
        sleeves=tuple(sleeves),
        fills=tuple(book.fills),
        marks=marks,
        total_return=float(pnl / book.initial),
        pnl=pnl,
        drawdown_daily=_drawdown(
            [(datetime(d.year, d.month, d.day, tzinfo=UTC), v) for d, v in metrics.daily_values(liquid)]
        ),
        drawdown_market=_drawdown([(mark.time, mark.market_value) for mark in marks]),
        drawdown_liquidation=_drawdown(liquid),
        daily_returns=len(returns),
        sharpe=sharpe,
        sharpe_interval=interval,
        round_trips=tuple(closed),
        open_legs=tuple(open_legs),
        trades=metrics.trade_stats(closed),
        costs=_costs(book.fills),
        strategy_costs=_costs(e for e in book.fills if not e.initial),
    )


def _exit_reviews(account: AccountResult, market: _Market, period: _Period) -> tuple[ExitReview, ...]:
    reviews = []
    for event in account.fills:
        if event.fill.side != SELL:
            continue
        later: dict[str, Decimal | None] = {}
        for label, delta in EXIT_HORIZONS:
            target = event.time + delta
            later[label] = market.mark_mid(event.asset, dt_to_ms(target)) if target <= period.end else None
        later["end"] = market.mark_mid(event.asset, period.end_ms)
        changes = metrics.exit_vs_hold(
            float(event.fill.mid_price_idr),
            {label: None if price is None else float(price) for label, price in later.items()},
        )
        reviews.append(
            ExitReview(
                asset=event.asset,
                decision_time=event.decision_time,
                exit_time=event.time,
                reasons=event.reasons,
                exit_price=event.fill.mid_price_idr,
                later_prices=later,
                changes=changes,
            )
        )
    return tuple(reviews)


def _comparisons(strategy: AccountResult, benchmark: AccountResult) -> tuple[SleeveComparison, ...]:
    theirs = {sleeve.asset: sleeve for sleeve in benchmark.sleeves}
    fills = Counter(e.asset for e in strategy.fills if not e.initial)
    rows = []
    for mine in strategy.sleeves:
        other = theirs[mine.asset]
        difference = mine.liquidation_value - other.liquidation_value
        rows.append(
            SleeveComparison(
                asset=mine.asset,
                strategy_value=mine.liquidation_value,
                benchmark_value=other.liquidation_value,
                difference=difference,
                difference_pct=float(difference / mine.initial_cash),
                strategy_fills=fills.get(mine.asset, 0),
                holding_at_end=mine.holding,
            )
        )
    return tuple(rows)


def simulate(
    series: Mapping[str, Mapping[Timeframe, Series]],
    *,
    assets: Sequence[str],
    start: datetime,
    end: datetime,
    config: RunConfig,
    fx: Mapping[int, float] | None = None,
    progress: Callable[[datetime], None] | None = None,
) -> BacktestResult:
    """Run ``risk_overlay_v1`` and the benchmarks over in-memory candles (module docstring).

    - ``series``: per asset, its 4h and 1d candles with volumes (Series), oldest first. Strategy assets need
      both from 300 candles before ``start``; a benchmark-only asset (in config.benchmark_assets, not in
      ``assets``) needs 4h from ``start`` and is left out when it has no candle in the period. Candles
      outside the needed range are ignored.
    - ``start`` and ``end``: 4h closes (UTC 00, 04, ..., 20), timezone-aware. Decisions at every 4h close
      strictly between them; marks at every 4h close from ``start`` to ``end``.
    - ``fx``: USDT/IDR per open time in ms of a 1h USDTIDR candle (its open), for IDR mode; None for USDT
      mode, where the rate is 1 and amounts are USDT.
    - ``progress``: called with the time after every 00:00 UTC step, for long runs.

    Raises BacktestDataError when candles or rates are missing, ValueError for an invalid period or config.
    """
    if Timeframe(config.decision_timeframe) is not H4:
        raise ValueError(f"the backtest fills at 4h opens; decision_timeframe is {config.decision_timeframe}")
    period = _period(start, end)
    names = tuple(assets)
    if not names or len(set(names)) != len(names):
        raise ValueError("assets must be a non-empty list without repeats")
    problems: list[str] = []
    prices: dict[str, _Prices] = {}
    for asset in names:
        given = series.get(asset, {})
        four = _window(asset, given.get(H4), H4, period.first_4h, period.last_4h, problems)
        daily = _window(asset, given.get(D1), D1, period.first_1d, period.last_1d, problems)
        prices[asset] = _Prices.of(four, daily)
    for asset in config.benchmark_assets:
        if asset in names:
            continue
        given_4h = series.get(asset, {}).get(H4)
        if given_4h is None or not any(
            period.start_ms <= bar.open_time <= period.last_4h for bar in given_4h.bars
        ):
            continue  # no data in the period: this benchmark is left out
        four = _window(asset, given_4h, H4, period.start_ms, period.last_4h, problems)
        prices[asset] = _Prices.of(four, None)
    rates = _rates(fx, period, problems)
    if problems:
        raise BacktestDataError(problems)
    market = _Market(prices, rates)
    costs = config.cost_model()

    # Accounts as the live engine creates them; a benchmark without data is left out.
    plan = account_plan(PaperRun(assets=list(names)), config)
    books = [
        _Book(
            code=entry["code"],
            kind=entry["kind"],
            strategy=entry["strategy"],
            initial=config.capital,
            starting={asset: Decimal(cash) for asset, cash in entry["sleeves"].items()},
            sleeves={asset: Sleeve(asset, Decimal(cash)) for asset, cash in entry["sleeves"].items()},
        )
        for entry in plan
        if all(asset in prices for asset in entry["sleeves"])
    ]
    strategy_book = next(book for book in books if book.code == UTAMA)
    rows: dict[str, list[PaperFill]] = {asset: [] for asset in names}  # fills for engine.sleeve_state
    peaks = {asset: _Peak() for asset in names}
    decisions: list[DecisionRecord] = []
    for moment in period.marks:
        for book in books:
            book.marks.append(_mark(book, moment, market, costs))  # before the fills at this time
        if moment == period.start:
            for book in books:
                for asset in list(book.sleeves):
                    event = _fill(book, asset, ENTER, moment, (INITIAL,), None, market, costs)
                    if book is strategy_book:
                        rows[asset].append(PaperFill(side=event.fill.side, fill_time=event.time))
            for asset in names:
                peaks[asset].reset(_first_closed_after(prices[asset], period.start_ms))
        elif moment < period.end:
            for asset in names:
                decisions.append(
                    _decide(asset, moment, strategy_book, rows[asset], peaks[asset], market, config, costs)
                )
        if progress is not None and moment.hour == 0:
            progress(moment)

    accounts = tuple(_account_result(book, market, period, config) for book in books)
    by_code = {account.code: account for account in accounts}
    strategy = by_code[UTAMA]
    dataset, volume, counts = _hashes(market)
    return BacktestResult(
        version=BACKTEST_VERSION,
        strategy=config.strategy.name,
        currency=USDT if rates is None else IDR,
        assets=names,
        start=period.start,
        end=period.end,
        warmup_candles=WARMUP_CANDLES,
        benchmarks_missing=tuple(
            asset for asset in config.benchmark_assets if asset not in names and asset not in prices
        ),
        config=config,
        config_sha256=config_hash(config),
        code_sha256=code_hash(),
        backtest_sha256=code_hash(BACKTEST_MODULES),
        dataset_hash=dataset,
        volume_sha256=volume,
        candles=counts,
        fx_rates=0 if rates is None else len(rates),
        decisions=tuple(decisions),
        accounts=accounts,
        sleeves=_comparisons(strategy, by_code[EQUAL_WEIGHT]),
        exits=_exit_reviews(strategy, market, period),
    )


# --- database ---------------------------------------------------------------------------------------------


async def _load_series(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, start_ms: int, end_ms: int
) -> Series:
    """Candles with ``start_ms <= open_time < end_ms`` and their volumes, oldest first (the load_bars pattern
    of app/repositories/signals.py, with the volume the entry rule needs)."""
    rows = (
        await session.execute(
            select(
                candles.c.open_time,
                candles.c.open,
                candles.c.high,
                candles.c.low,
                candles.c.close,
                candles.c.volume,
            )
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time >= ms_to_dt(start_ms),
                candles.c.open_time < ms_to_dt(end_ms),
            )
            .order_by(candles.c.open_time)
        )
    ).all()
    return Series(
        timeframe,
        [
            Bar(dt_to_ms(r.open_time), float(r.open), float(r.high), float(r.low), float(r.close))
            for r in rows
        ],
        [float(r.volume) for r in rows],
    )


async def run_backtest(
    session: AsyncSession,
    *,
    assets: Sequence[str],
    start: datetime,
    end: datetime,
    config: RunConfig,
    currency: str = IDR,
    progress: Callable[[datetime], None] | None = None,
) -> BacktestResult:
    """Load Binance <ASSET>USDT 4h and 1d candles (and USDTIDR 1h in IDR mode) and run ``simulate``.

    Reads only. ``simulate`` is CPU-bound (about 35 ms per decision, so minutes for 12 months of five assets)
    and runs in a worker thread, so the event loop stays responsive; the session's read transaction stays
    open meanwhile. Raises BacktestDataError when a strategy asset has no active Binance USDT market, when
    candles are missing or have gaps, or in IDR mode when the USDT/IDR history does not cover the period (the
    message suggests ``currency="USDT"``).
    """
    if currency not in CURRENCIES:
        raise ValueError(f"currency must be one of {', '.join(CURRENCIES)}, not {currency!r}")
    period = _period(start, end)
    names = tuple(assets)
    extra = [asset for asset in config.benchmark_assets if asset not in names]
    ids = await market_ids(session, [*names, *extra])
    absent = [f"{asset}: no active Binance {asset}USDT market" for asset in names if asset not in ids]
    if absent:
        raise BacktestDataError(absent)
    series: dict[str, dict[Timeframe, Series]] = {}
    for asset in names:
        market_id = ids[asset].usdt
        series[asset] = {
            H4: await _load_series(session, market_id, H4, start_ms=period.first_4h, end_ms=period.end_ms),
            D1: await _load_series(
                session, market_id, D1, start_ms=period.first_1d, end_ms=period.last_1d + D1_MS
            ),
        }
    for asset in extra:
        if asset in ids:
            four = await _load_series(
                session, ids[asset].usdt, H4, start_ms=period.start_ms, end_ms=period.end_ms
            )
            series[asset] = {H4: four}
    fx: dict[int, float] | None = None
    if currency == IDR:
        fx_ref = await fx_market(session)
        if fx_ref is None:
            message = (
                f"no {FX_SYMBOL} market: the ingestor has not stored USDT/IDR yet; "
                "run the backtest in USDT mode (currency='USDT')"
            )
            raise BacktestDataError([message])
        bars = await load_bars(
            session,
            fx_ref.market_id,
            Timeframe.H1,
            start_ms=period.start_ms,
            end_ms=period.end_ms + Timeframe.H1.duration_ms,
        )
        fx = {bar.open_time: bar.open for bar in bars}
    return await asyncio.to_thread(
        simulate, series, assets=names, start=start, end=end, config=config, fx=fx, progress=progress
    )


# --- report -----------------------------------------------------------------------------------------------

MINUS = "\u2212"
TIMES = "\u00d7"
EN_DASH = "\u2013"
UNKNOWN = "-"
HORIZON_TEXT = (("24h", "+24 jam"), ("72h", "+72 jam"), ("7d", "+7 hari"), ("end", "akhir"))


def _group(digits: str) -> str:
    parts: list[str] = []
    while len(digits) > 3:
        parts.insert(0, digits[-3:])
        digits = digits[:-3]
    parts.insert(0, digits)
    return ".".join(parts)


def _int(value: int) -> str:
    """A count with dots between thousands: ``10.945``."""
    return (MINUS if value < 0 else "") + _group(str(abs(value)))


def _decimal_text(value: Decimal, decimals: int) -> str:
    """Absolute value with dots between thousands and a decimal comma."""
    rounded = abs(value).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    whole, _, fraction = format(rounded, "f").partition(".")
    return _group(whole) + (f",{fraction}" if fraction else "")


def _sign(negative: bool, signed: bool) -> str:
    if negative:
        return MINUS
    return "+" if signed else ""


def _money(value: Decimal | None, currency: str, *, signed: bool = False) -> str:
    """``Rp100.000`` (whole rupiah) or ``100.000,00 USDT``; the minus sign below zero."""
    if value is None:
        return UNKNOWN
    decimals = 0 if currency == IDR else 2
    rounded = value.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    body = _decimal_text(rounded, decimals)
    text = f"Rp{body}" if currency == IDR else f"{body} USDT"
    return _sign(rounded < 0, signed) + text


def _unit_price(value: Decimal | None, currency: str) -> str:
    if value is None:
        return UNKNOWN
    if currency == IDR:
        return f"Rp{_decimal_text(value, 0 if value >= 1000 else 4)}"
    return f"{_decimal_text(value, 2 if value >= 100 else 6)} USDT"


def _number(value: float | None, decimals: int = 2) -> str:
    """``1.234,56`` with the minus sign below zero; ``-`` when unknown."""
    if value is None or not math.isfinite(value):
        return UNKNOWN
    rounded = Decimal(repr(value)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    return _sign(rounded < 0, False) + _decimal_text(rounded, decimals)


def _pct(value: float | None, decimals: int = 1, *, signed: bool = True) -> str:
    """A fraction as a percentage: 0.123 is ``+12,3%``."""
    if value is None or not math.isfinite(value):
        return UNKNOWN
    rounded = Decimal(repr(value * 100)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    return _sign(rounded < 0, signed) + _decimal_text(rounded, decimals) + "%"


def _when(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _day(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d")


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|")


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    return lines


def _heading(text: str) -> str:
    return f"## {text} ({LABEL})"


def _per_asset(result: BacktestResult) -> Decimal | None:
    sleeves = result.account(UTAMA).sleeves
    return sleeves[0].initial_cash if sleeves else None


def _account_text(account: AccountResult, result: BacktestResult) -> str:
    per = _money(_per_asset(result), result.currency)
    if account.code == UTAMA:
        return f"`{result.strategy}`, {per} per aset"
    if account.code == EQUAL_WEIGHT:
        return f"beli lalu tahan, sama bobot, {per} per aset"
    if account.code == CASH:
        return "tunai, tanpa bunga"
    asset = account.sleeves[0].asset if account.sleeves else UNKNOWN
    return f"beli lalu tahan {asset} dengan seluruh modal"


def _drawdown_cell(drawdown: DrawdownResult | None) -> str:
    if drawdown is None:
        return UNKNOWN
    if drawdown.max_drawdown == 0:
        return _pct(0.0, signed=False)
    dates = f"{_day(drawdown.peak_time)} {EN_DASH} {_day(drawdown.trough_time)}"
    return f"{_pct(drawdown.max_drawdown, signed=False)} ({dates})"


def _sharpe_cell(account: AccountResult) -> str:
    if account.sharpe is None:
        return UNKNOWN
    text = _number(account.sharpe)
    if account.sharpe_interval is not None:
        low, high = account.sharpe_interval
        text += f" ({_number(low)} sampai {_number(high)})"
    return text


def _rule(decision: DecisionRecord) -> str:
    return decision.reasons[0] if decision.reasons else UNKNOWN


def _count(decisions: Iterable[DecisionRecord], action: str, rule: str | None = None) -> int:
    return sum(1 for d in decisions if d.action == action and (rule is None or _rule(d) == rule))


def _summary(result: BacktestResult) -> list[str]:
    strategy = result.account(UTAMA)
    benchmark = result.account(EQUAL_WEIGHT)
    currency = result.currency
    decisions = result.decisions
    days = (result.end - result.start) / timedelta(days=1)
    per_asset = len(decisions) // len(result.assets)
    difference = strategy.final.liquidation_value - benchmark.final.liquidation_value
    mode = (
        f"{IDR} (harga Binance USDT {TIMES} USDT/IDR)"
        if currency == IDR
        else f"{USDT} (tanpa kurs USDT/IDR, semua jumlah dalam USDT)"
    )
    exits = _count(decisions, EXIT)
    costs = strategy.strategy_costs
    return [
        _heading("Ringkasan"),
        "",
        f"- Periode {_when(result.start)} sampai {_when(result.end)} ({_number(days, 0)} hari), "
        f"{_int(per_asset)} keputusan per aset, satu di setiap candle 4 jam yang tutup.",
        f"- Aset: {', '.join(result.assets)}. Mata uang: {mode}.",
        f"- `{UTAMA}`: nilai likuidasi akhir {_money(strategy.final.liquidation_value, currency)}, "
        f"return {_pct(strategy.total_return)}.",
        f"- `{EQUAL_WEIGHT}`: nilai likuidasi akhir {_money(benchmark.final.liquidation_value, currency)}, "
        f"return {_pct(benchmark.total_return)}.",
        f"- Selisih `{UTAMA}` dengan `{EQUAL_WEIGHT}` (nilai keputusan): "
        f"{_money(difference, currency, signed=True)}.",
        f"- Keputusan `{UTAMA}`: {exits} keluar (X1 {_count(decisions, EXIT, 'X1')}, "
        f"X2 {_count(decisions, EXIT, 'X2')}), {_count(decisions, ENTER)} masuk lagi, "
        f"{_int(_count(decisions, HOLD))} tahan atau tunggu, {_int(_count(decisions, SKIP))} dilewati.",
        f"- Round trip yang ditutup: {strategy.trades.count}. Biaya transaksi strategi di luar pembelian "
        f"awal: {_money(costs.total, currency)} dari {costs.fills} fill.",
        "- Tidak ada klaim keunggulan. Backtest ini seluruhnya in-sample dan tidak memenuhi aturan klaim "
        "(bagian terakhir).",
        "",
    ]


def _data_section(result: BacktestResult) -> list[str]:
    costs = result.costs
    currency = result.currency
    candle_counts = ", ".join(f"{name} {_int(count)}" for name, count in sorted(result.candles.items()))
    fx = (
        f"{_int(result.fx_rates)} open candle 1 jam {FX_SYMBOL} (Binance), satu di setiap batas 4 jam"
        if currency == IDR
        else "tidak dipakai (mode USDT, kurs 1)"
    )
    missing = ", ".join(f"`bh_{asset.lower()}`" for asset in result.benchmarks_missing) or "tidak ada"
    warmup = result.warmup_candles
    rates = (
        f"`{costs.name}`: fee {_pct(float(costs.fee), 2, signed=False)} dan slippage "
        f"{_pct(float(costs.slippage), 2, signed=False)} per sisi, PPh jual "
        f"{_pct(float(costs.sell_tax), 2, signed=False)}"
    )
    capital = (
        f"{_money(result.config.capital, currency)} per akun; `{UTAMA}` dan `{EQUAL_WEIGHT}` "
        f"{_money(_per_asset(result), currency)} per aset"
    )
    rows = [
        ("Periode", f"{_when(result.start)} sampai {_when(result.end)}"),
        ("Warm-up", f"{warmup} candle 4h dan {warmup} candle 1d sebelum awal periode"),
        ("Candle yang dipakai", candle_counts),
        ("Kurs USDT/IDR", fx),
        ("Kelengkapan data", "tanpa celah (backtest menolak data yang bercelah)"),
        ("Benchmark tanpa data", missing),
        ("`dataset_hash` (OHLC semua candle dan kurs yang dipakai)", f"`{result.dataset_hash}`"),
        ("Hash volume", f"`{result.volume_sha256}`"),
        ("`code_hash()` (modul yang dibekukan, sama dengan uji forward)", f"`{result.code_sha256}`"),
        ("Hash kode termasuk `app.paper.backtest`", f"`{result.backtest_sha256}`"),
        ("`config_hash`", f"`{result.config_sha256}`"),
        ("Versi backtest", str(result.version)),
        ("Biaya (asumsi)", rates),
        ("Modal", capital),
    ]
    return [_heading("Data dan reproduksi"), "", *_table(("Hal", "Nilai"), rows), ""]


def _method_section(result: BacktestResult) -> list[str]:
    p = result.config.strategy
    params = (
        f"EMA {p.ema_fast}/{p.ema_slow}, ATR {p.atr_period}, MACD {p.macd_fast}/{p.macd_slow}/"
        f"{p.macd_signal}, fractal {p.swing_left}/{p.swing_right}, X2 {_number(p.stop_atr_multiple, 1)} "
        f"{TIMES} ATR, minimal {p.min_hold_hours} jam setelah masuk untuk X1, jeda "
        f"{p.reentry_cooldown_hours} jam setelah keluar untuk masuk lagi"
    )
    periods = result.config.sharpe_periods_per_year
    return [
        _heading("Cara simulasi"),
        "",
        "- Kode yang sama dengan engine live: fitur `compute_features`, keputusan `decide` dengan "
        "`sleeve_state`, jadwal `decision_times`, akun `account_plan`, fill dan biaya `buy_with_cash` "
        "dan `sell_all`, nilai `market_value` dan `liquidation_value`, metrik `app/paper/metrics.py`.",
        "- Keputusan di setiap candle 4 jam yang tutup setelah awal periode dan sebelum akhir periode. "
        f"Fitur hanya dari candle yang sudah tutup: {LOOKBACK} candle 4h dan {LOOKBACK} candle 1d "
        "terakhir, seperti engine live.",
        "- Timeframe 5m, 15m, dan 1h dikirim kosong. Strategi hanya membaca 4h dan 1d, jadi keputusan "
        "dan `inputs_sha256` tidak berubah. Yang tidak ada hanya angka laporan: perubahan 24 jam, serta "
        "tren dan pola timeframe kecil.",
        "- Alokasi awal semua akun diputuskan di awal periode. Setiap fill memakai open candle 4 jam yang "
        "dimulai pada waktu keputusan, dengan biaya yang sama untuk semua akun.",
        "- Nilai setiap akun dicatat di setiap candle 4 jam yang tutup, dari close candle itu, sebelum "
        "fill pada waktu yang sama. Nilai di awal periode adalah modal tunai.",
        "- Return total, laba/rugi, drawdown harian, dan Sharpe memakai nilai likuidasi pukul 00:00 UTC. "
        f"Sharpe: return harian, rf 0, {TIMES} \u221a{periods}, hanya bila ada minimal 20 return harian "
        "yang tidak semuanya sama, dengan interval bootstrap blok 95%.",
        f"- Parameter `{p.name}`: {params}.",
        "",
    ]


def _accounts_section(result: BacktestResult) -> list[str]:
    currency = result.currency
    rows = [
        (
            f"`{account.code}`",
            _account_text(account, result),
            _money(account.final.liquidation_value, currency),
            _pct(account.total_return),
            _money(account.pnl, currency, signed=True),
            _drawdown_cell(account.drawdown_daily),
            _drawdown_cell(account.drawdown_market),
            _sharpe_cell(account),
            account.costs.fills,
            _money(account.costs.total, currency),
        )
        for account in result.accounts
    ]
    headers = (
        "Akun",
        "Isi",
        "Nilai likuidasi akhir",
        "Return",
        "Laba/rugi",
        "Max DD 00:00 UTC (likuidasi)",
        "Max DD 4 jam (nilai pasar)",
        "Sharpe (interval 95%)",
        "Fill",
        "Fee + pajak + slippage",
    )
    lines = [_heading("Hasil per akun"), "", *_table(headers, rows), ""]
    if result.benchmarks_missing:
        names = ", ".join(f"`bh_{asset.lower()}`" for asset in result.benchmarks_missing)
        lines += [f"Benchmark tanpa candle di periode ini tidak dihitung: {names}.", ""]
    lines += [
        "Semua akun dibandingkan dengan nilai likuidasi (setelah biaya jual). Sharpe ditulis `-` bila "
        "kurang dari 20 return harian atau semua return sama (misalnya `kas`).",
        "",
    ]
    return lines


def _trade_lines(result: BacktestResult) -> list[str]:
    strategy = result.account(UTAMA)
    currency = result.currency
    stats = strategy.trades
    if not stats.count:
        return ["Tidak ada round trip yang ditutup di periode ini.", ""]
    interval = "tanpa interval"
    if stats.wilson_lo is not None and stats.wilson_hi is not None:
        low = _pct(stats.wilson_lo, 0, signed=False)
        interval = f"Wilson 95% {low}{EN_DASH}{_pct(stats.wilson_hi, 0, signed=False)}"
    rows = [
        (
            trip.asset,
            _when(trip.entry_time),
            _when(trip.exit_time),
            _money(trip.cost_idr, currency),
            _money(trip.proceeds_idr, currency),
            _money(trip.pnl_idr, currency, signed=True),
            _pct(trip.pnl_pct),
            _number(trip.r_multiple),
        )
        for trip in strategy.round_trips
    ]
    headers = ("Aset", "Masuk (fill)", "Keluar (fill)", "Dibayar", "Diterima", "Laba/rugi", "%", "R")
    return [
        f"Round trip yang ditutup, bersih biaya: {stats.count}, untung {stats.wins}, rugi {stats.losses}, "
        f"win rate {_pct(stats.win_rate, 0, signed=False)} ({interval}).",
        f"Rata-rata untung {_money(stats.avg_win_idr, currency)}, rata-rata rugi "
        f"{_money(stats.avg_loss_idr, currency)}, profit factor {_number(stats.profit_factor)}, total "
        f"{_money(stats.total_pnl_idr, currency, signed=True)}.",
        f"Rata-rata R {_number(stats.avg_r_multiple)} dari {stats.r_count} round trip yang punya 1R "
        "(alokasi awal tidak punya 1R).",
        "",
        *_table(headers, rows),
        "",
    ]


def _decisions_section(result: BacktestResult) -> list[str]:
    strategy = result.account(UTAMA)
    rows = []
    for asset in result.assets:
        own = result.decisions_of(asset)
        rows.append(
            (
                asset,
                _int(_count(own, HOLD, "hold")),
                _int(_count(own, HOLD, "wait")),
                _count(own, EXIT, "X1"),
                _count(own, EXIT, "X2"),
                _count(own, ENTER),
                _count(own, SKIP),
            )
        )
    headers = (
        "Aset",
        "Tahan (memegang)",
        "Tunggu (tunai)",
        "Keluar X1",
        "Keluar X2",
        "Masuk lagi",
        "Dilewati",
    )
    return [
        _heading(f"Keputusan dan transaksi `{UTAMA}`"),
        "",
        *_table(headers, rows),
        "",
        *_trade_lines(result),
        f"Posisi yang masih terbuka di akhir: {len(strategy.open_legs)}; dinilai dengan nilai likuidasi "
        "akhir.",
        "",
    ]


def _sleeves_section(result: BacktestResult) -> list[str]:
    currency = result.currency
    rows = [
        (
            row.asset,
            _money(row.strategy_value, currency),
            _money(row.benchmark_value, currency),
            _money(row.difference, currency, signed=True),
            _pct(row.difference_pct),
            row.strategy_fills,
            "memegang" if row.holding_at_end else "tunai",
        )
        for row in result.sleeves
    ]
    headers = (
        "Aset",
        f"Kantong `{UTAMA}`",
        f"Kantong `{EQUAL_WEIGHT}`",
        "Selisih",
        "Selisih (% modal kantong)",
        "Fill strategi",
        "Akhir",
    )
    return [
        _heading(f"Per aset: `{UTAMA}` vs `{EQUAL_WEIGHT}`"),
        "",
        "Nilai likuidasi akhir setiap kantong. Kedua kantong mulai dengan pembelian awal yang sama, jadi "
        "selisihnya adalah nilai keputusan strategi.",
        "",
        *_table(headers, rows),
        "",
    ]


def _exits_section(result: BacktestResult) -> list[str]:
    currency = result.currency
    lines = [_heading("Keluar vs tetap memegang"), ""]
    if not result.exits:
        return [*lines, f"`{UTAMA}` tidak pernah keluar di periode ini.", ""]
    rows = [
        (
            review.asset,
            _when(review.exit_time),
            review.reasons[0] if review.reasons else UNKNOWN,
            _unit_price(review.exit_price, currency),
            *(_pct(review.changes.get(key)) for key, _ in HORIZON_TEXT),
        )
        for review in result.exits
    ]
    lower = sum(1 for review in result.exits if (review.changes.get("end") or 0.0) < 0)
    headers = ("Aset", "Keluar (fill)", "Aturan", "Harga keluar", *(text for _, text in HORIZON_TEXT))
    return [
        *lines,
        "Perubahan harga simulasi (sebelum biaya) setelah setiap keluar. Negatif: harga turun setelah "
        "keluar, jadi keluar menghindari penurunan itu. Positif: kenaikan yang terlewat. `-`: horizon "
        "melewati akhir periode.",
        "",
        *_table(headers, rows),
        "",
        f"Harga di akhir periode lebih rendah dari harga keluar pada {lower} dari {len(result.exits)} "
        "keluar.",
        "",
    ]


def peak_window_effects(result: BacktestResult) -> tuple[int, list[DecisionRecord]]:
    """Decisions whose 300-candle peak (what X2 used) is below the highest close since the entry, and the
    decisions among them where X2 would have exited with the peak since the entry."""
    params = result.config.strategy
    limited = 0
    missed: list[DecisionRecord] = []
    for decision in result.decisions:
        window = decision.inputs.get("max_close_since_entry")
        full = decision.peak_since_entry
        if not isinstance(window, float) or full is None or window >= full:
            continue
        limited += 1
        close, atr_value = decision.inputs.get("close_4h"), decision.inputs.get("atr_4h")
        if (
            decision.action != EXIT
            and isinstance(close, float)
            and isinstance(atr_value, float)
            and decision.inputs.get("trend_4h") == "down"
            and close <= full - params.stop_atr_multiple * atr_value
        ):
            missed.append(decision)
    return limited, missed


def _caveats_section(result: BacktestResult) -> list[str]:
    costs = result.costs
    boundary = sum(1 for d in result.decisions if d.at_24h_boundary)
    limited, missed = peak_window_effects(result)
    first: dict[str, DecisionRecord] = {}
    for decision in missed:
        first.setdefault(decision.asset, decision)
    examples = ", ".join(f"{d.asset} {_when(d.time)}" for d in first.values())
    days = LOOKBACK * H4_MS // D1_MS
    fee, slippage = _pct(float(costs.fee), 2, signed=False), _pct(float(costs.slippage), 2, signed=False)
    tax = _pct(float(costs.sell_tax), 2, signed=False)
    lines = [
        _heading("Catatan dan bias"),
        "",
        "- **Survivorship.** Kelima aset dipilih dengan pengetahuan hari ini (BLUEPRINT §4 dan §13). Aset "
        "yang dulu besar lalu jatuh atau hilang tidak ikut, jadi hasilnya bias ke atas.",
        "- **In-sample.** Aturan `risk_overlay_v1` ditulis setelah melihat bahwa tahun ini turun, jadi "
        "periode ini bukan data yang belum pernah dilihat. Parameternya nilai baku buku teks (EMA 20/50, "
        f"ATR 14, MACD 12/26/9, fractal 2/2, 3 {TIMES} ATR) dan tidak disetel pada data ini.",
        f"- **Biaya adalah asumsi.** `{costs.name}`: fee {fee} dan slippage {slippage} per sisi, PPh jual "
        f"{tax}. Fee Ajaib sebenarnya belum diketahui. Spread, kedalaman order book, dan ukuran order "
        "minimum tidak dimodelkan.",
        "- **Harga fill.** Backtest mengisi di open candle 4 jam yang dimulai pada waktu keputusan. Engine "
        "live mengisi di open candle 1 menit pertama setelah keputusan diproses. Keduanya harga pertama "
        "setelah keputusan, tetapi angkanya tidak sama.",
        "- **Penghitung 24 jam.** Batas 24 jam (minimal memegang untuk X1, jeda masuk lagi, batas masuk "
        "per 24 jam) dihitung dari waktu keputusan, di backtest maupun di engine live, jadi lepas di "
        f"keputusan ke-6. {boundary} keputusan di backtest ini terjadi tepat di batas itu.",
        f"- **Titik tertinggi X2.** Seperti engine live, X2 memakai close tertinggi di dalam {LOOKBACK} "
        f"candle 4 jam terakhir ({days} hari). Untuk posisi yang dipegang lebih lama, titik tertinggi "
        f"sebelum itu tidak terlihat. Di backtest ini {_int(limited)} keputusan memakai titik tertinggi yang "
        f"lebih rendah dari titik tertinggi sejak masuk. Pada {len(missed)} keputusan, X2 akan terpicu "
        "bila titik tertinggi sejak masuk yang dipakai" + (f" (pertama: {examples})." if examples else "."),
    ]
    if result.currency == IDR:
        lines.append(
            f"- **Kurs.** Harga rupiah = harga Binance USDT {TIMES} open candle 1 jam {FX_SYMBOL} pada "
            "waktu fill atau penilaian. Engine live memakai candle 1 menit. Harga Indodax tidak dipakai."
        )
    else:
        lines.append(
            "- **Mode USDT.** Histori USDT/IDR tidak dipakai, jadi kurs dianggap 1 dan semua jumlah dalam "
            "USDT. Persentase bisa dibandingkan dengan mode IDR, jumlahnya tidak, dan perubahan kurs "
            "USDT/IDR tidak ikut."
        )
    lines += [
        "- **Nilai tiap 4 jam.** Uji forward mencatat nilai tiap jam. Penurunan di dalam 4 jam tidak "
        "terlihat di drawdown backtest.",
        "- **Satu periode.** Hasil berlaku untuk kondisi pasar periode ini saja.",
        "",
    ]
    return lines


def _claims_section(result: BacktestResult) -> list[str]:
    trips = result.account(UTAMA).trades.count
    count = f"{trips} (kurang dari 100)" if trips < 100 else f"{trips}, tetapi semuanya in-sample"
    return [
        _heading("Disiplin klaim"),
        "",
        "Aturan klaim sama dengan uji sinyal v1 (`docs/SIGNALS.md`, `docs/upgrade/AGENT_DESIGN.md` §8): "
        "keunggulan baru boleh disebut bila n out-of-sample minimal 100, lolos koreksi "
        f"Benjamini{EN_DASH}Hochberg q \u2264 0,05, biaya dihitung, dan hasilnya lebih baik dari "
        "pembanding di in-sample maupun out-of-sample.",
        "",
        "- Backtest ini seluruhnya in-sample: tidak ada periode out-of-sample.",
        f"- Round trip yang ditutup: {count}.",
        "- Tidak ada uji signifikansi dan tidak ada koreksi uji berganda.",
        "- Karena itu backtest ini tidak lolos aturan klaim. Tidak ada keunggulan yang diklaim, juga bila "
        f"`{UTAMA}` lebih baik dari `{EQUAL_WEIGHT}`. Angka di laporan ini hanya deskripsi.",
        "- Hasil yang lebih buruk dari menahan tetap dilaporkan apa adanya (BLUEPRINT §6).",
        "",
    ]


def report_markdown(result: BacktestResult) -> str:
    """Indonesian Markdown of a backtest. The title and every section heading carry the backtest label."""
    title = f"# Backtest `{result.strategy}`: {_day(result.start)} sampai {_day(result.end)} ({LABEL})"
    lines = [
        title,
        "",
        "Semua transaksi di laporan ini adalah simulasi dengan uang virtual pada data historis. Tidak ada "
        f"angka dari uji forward. Dibuat oleh `app/paper/backtest.py` versi {result.version}. Hasil "
        "backtest dilaporkan terpisah dari uji forward (BLUEPRINT §3 dan §13).",
        "",
        *_summary(result),
        *_data_section(result),
        *_method_section(result),
        *_accounts_section(result),
        *_decisions_section(result),
        *_sleeves_section(result),
        *_exits_section(result),
        *_caveats_section(result),
        *_claims_section(result),
    ]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n"

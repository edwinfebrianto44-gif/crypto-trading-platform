"""Performance metrics for the 30-day paper-trading validation (docs/paper-trading/BLUEPRINT.md §9).

Pure functions without I/O. Money values are ``Decimal`` (rupiah), ratios are ``float``. Each public
function states the exact definition it computes, because the metric definitions are frozen with the run
configuration (§3).

Limits of evidence (§1): from 30 daily returns an annualised Sharpe ratio has a standard error of about
sqrt(365 / 30) = 3.5 (Lo 2002), and 5 wins in 10 round trips give a Wilson 95% interval of 24%-76%. Reports
should show sharpe_interval() and the Wilson interval next to the point values.

tests/unit/test_paper_metrics.py compares Sharpe, the maximum drawdown and the bootstrap interval with
empyrical-reloaded 0.7.3 and numpy (tests/unit/data/metrics_reference.json) and with hand calculations.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import pairwise

from app.research.stats import wilson

CENT = Decimal("0.01")
ZERO = Decimal(0)
WHIPSAW_WINDOW = timedelta(hours=72)
_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
_DAY = timedelta(days=1)


def _check_positive(values: Sequence[Decimal]) -> None:
    for index, value in enumerate(values):
        if value <= 0:
            raise ValueError(f"values must be positive; value {index} is {value}")


def _simple_return(previous: Decimal, current: Decimal) -> float:
    with localcontext(_CONTEXT):
        return float((current - previous) / previous)


def simple_returns(values: Sequence[Decimal]) -> list[float]:
    """Simple returns of consecutive values: r_i = V_i / V_(i-1) - 1 for i = 1 .. n - 1.

    n values give n - 1 returns. Each return is computed as (V_i - V_(i-1)) / V_(i-1) with 50 significant
    digits and then rounded to the nearest float. Raises ValueError when a value is not positive.
    """
    _check_positive(values)
    return [_simple_return(previous, current) for previous, current in pairwise(values)]


@dataclass(frozen=True, slots=True)
class Drawdown:
    """The deepest fall of a value series below its running peak."""

    max_drawdown: float  # positive fraction: 0.25 is 25% below the peak; 0.0 when the series never falls
    peak_index: int  # index of the peak that fall started from
    trough_index: int  # index of the lowest value of that fall
    recovered: bool  # a value after the trough reached the peak value again (True without a fall)


def max_drawdown(values: Sequence[Decimal]) -> Drawdown:
    """Maximum drawdown: the largest (P_i - V_i) / P_i, where P_i = max(V_0, ..., V_i) is the running peak.

    - The first value counts as a peak, so a fall right after the start counts. empyrical-reloaded anchors
      its equity curve at a starting value in the same way (and reports the drawdown as a negative number).
    - peak_index is the last index at or before the trough where the value equalled the running peak, and
      trough_index the lowest point of the fall. Of equally deep falls the first one is reported.
    - recovered is True when some value after the trough is at least the peak value.
    - A series that never falls below an earlier value gives 0.0 with peak_index = trough_index = 0 and
      recovered True.

    §9 applies it to the hourly market values and, separately, to the hourly liquidation values. Raises
    ValueError for an empty series or a value that is not positive.
    """
    if not values:
        raise ValueError("max_drawdown needs at least one value")
    _check_positive(values)
    with localcontext(_CONTEXT):
        peak, peak_index = values[0], 0
        deepest, deepest_peak, deepest_trough = ZERO, 0, 0
        for index, value in enumerate(values):
            if value >= peak:
                peak, peak_index = value, index
                continue
            fall = (peak - value) / peak
            if fall > deepest:
                deepest, deepest_peak, deepest_trough = fall, peak_index, index
        peak_value = values[deepest_peak]
        recovered = deepest == 0 or any(value >= peak_value for value in values[deepest_trough + 1 :])
        return Drawdown(float(deepest), deepest_peak, deepest_trough, recovered)


def _as_utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise ValueError(f"time {moment.isoformat()} has no time zone")
    return moment.astimezone(UTC)


def _is_midnight(utc: datetime) -> bool:
    return (utc.hour, utc.minute, utc.second, utc.microsecond) == (0, 0, 0, 0)


def _midnight_values(points: Sequence[tuple[datetime, Decimal]]) -> dict[date, Decimal]:
    """Values of the marks at exactly 00:00 UTC by UTC date. Checks the time zone of every point."""
    found: dict[date, Decimal] = {}
    for moment, value in points:
        utc = _as_utc(moment)
        if not _is_midnight(utc):
            continue
        if utc.date() in found:
            raise ValueError(f"two marks at {utc.isoformat()}")
        found[utc.date()] = value
    return found


def daily_values(points: Sequence[tuple[datetime, Decimal]]) -> list[tuple[date, Decimal]]:
    """The value at exactly 00:00:00 UTC of each day, as (UTC date, value) in date order.

    ``points`` are the hourly marks of one account (timezone-aware times, any order). A day without a mark
    at exactly 00:00 UTC is left out; its value is never taken from another hour. missing_days() lists the
    days left out for the report, and daily_returns() gives no return across them. Raises ValueError for a
    time without a time zone or two marks at the same midnight.
    """
    return sorted(_midnight_values(points).items())


def missing_days(points: Sequence[tuple[datetime, Decimal]]) -> list[date]:
    """The UTC dates whose 00:00 UTC lies between the first and the last point (inclusive) without a mark.

    These are the days daily_values() leaves out. A series that starts after midnight is not missing that
    first day: its first expected mark is the next midnight. Same errors as daily_values().
    """
    found = _midnight_values(points)
    if not points:
        return []
    times = [_as_utc(moment) for moment, _ in points]
    first, last = min(times), max(times)
    day = first.date() if _is_midnight(first) else first.date() + _DAY
    missing: list[date] = []
    while day <= last.date():
        if day not in found:
            missing.append(day)
        day += _DAY
    return missing


def daily_returns(daily: Sequence[tuple[date, Decimal]]) -> list[float]:
    """Simple returns between the values of consecutive calendar days, in date order.

    ``daily`` is the output of daily_values(). Two values more than one day apart (a missing midnight
    between them) give no return, so every return covers exactly one day, as sharpe() with 365 periods a
    year assumes. Same formula as simple_returns(). Raises ValueError when the dates do not strictly
    increase or a value is not positive.
    """
    _check_positive([value for _, value in daily])
    returns: list[float] = []
    for (previous_day, previous), (day, current) in pairwise(daily):
        if day <= previous_day:
            raise ValueError(f"dates must strictly increase: {day} after {previous_day}")
        if day - previous_day == _DAY:
            returns.append(_simple_return(previous, current))
    return returns


def _annualised_sharpe(returns: Sequence[float], periods_per_year: int) -> float | None:
    # Equal values have a standard deviation of exactly 0, but the float mean they are centred on can be off
    # in the last bit and leave a tiny positive residue; empyrical-reloaded 0.7.3 guards the same way.
    if max(returns) == min(returns):
        return None
    n = len(returns)
    mean = math.fsum(returns) / n
    deviations = [r - mean for r in returns]
    std = math.sqrt(math.sumprod(deviations, deviations) / (n - 1))  # sumprod: extended precision
    if std == 0.0:  # differences too small for a float square
        return None
    return mean / std * math.sqrt(periods_per_year)


def sharpe(returns: Sequence[float], periods_per_year: int = 365, min_returns: int = 20) -> float | None:
    """Annualised Sharpe ratio with a risk-free rate of 0: mean(r) / s(r) * sqrt(periods_per_year).

    s is the sample standard deviation (divisor n - 1), as in empyrical-reloaded. §9 uses the daily returns
    at 00:00 UTC (daily_returns()) with 365 periods a year; the libraries default to 252 trading days.
    None with fewer than ``min_returns`` returns (and always with fewer than 2), or when all returns are
    equal (s = 0, for example a cash account). Raises ValueError for a return that is not finite or
    periods_per_year below 1.
    """
    if periods_per_year < 1:
        raise ValueError("periods_per_year must be at least 1")
    if not all(math.isfinite(r) for r in returns):
        raise ValueError("returns must be finite")
    if len(returns) < max(min_returns, 2):
        return None
    return _annualised_sharpe(returns, periods_per_year)


def _quantile(ordered: Sequence[float], q: float) -> float:
    """Quantile of sorted values, interpolated linearly between order statistics (numpy's default)."""
    position = (len(ordered) - 1) * q
    below = math.floor(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def sharpe_interval(
    returns: Sequence[float],
    *,
    block: int = 5,
    samples: int = 2000,
    seed: int = 20261219,
    level: float = 0.95,
    periods_per_year: int = 365,
    min_returns: int = 20,
) -> tuple[float, float] | None:
    """Moving-block bootstrap percentile interval for sharpe() (Künsch 1989).

    With n returns, each of ``samples`` resamples joins ceil(n / block) blocks of ``block`` consecutive
    returns and keeps the first n. Block starts are drawn uniformly from 0 .. n - block with
    random.Random(seed).randrange(n - block + 1), resample by resample and block by block. Blocks keep the
    short-run dependence of daily returns that resampling single days would break. The bounds are the
    (1 - level) / 2 and (1 + level) / 2 quantiles of the resampled Sharpe ratios, interpolated linearly
    between order statistics (numpy's default method). Resamples whose returns are all equal have no Sharpe
    ratio and are left out.

    None when sharpe(returns, periods_per_year, min_returns) is None, or when no resample has a Sharpe
    ratio. Raises ValueError unless 1 <= block <= n, samples >= 1 and 0 < level < 1.
    """
    if block < 1:
        raise ValueError("block must be at least 1")
    if samples < 1:
        raise ValueError("samples must be at least 1")
    if not 0 < level < 1:
        raise ValueError("level must be between 0 and 1")
    if sharpe(returns, periods_per_year, min_returns) is None:
        return None
    n = len(returns)
    if block > n:
        raise ValueError(f"block {block} is longer than the {n} returns")
    data = list(returns)
    starts = n - block + 1
    blocks = math.ceil(n / block)
    rng = random.Random(seed)  # noqa: S311 - seeded on purpose: the interval must be reproducible
    ratios: list[float] = []
    for _ in range(samples):
        resample: list[float] = []
        for _ in range(blocks):
            start = rng.randrange(starts)
            resample.extend(data[start : start + block])
        ratio = _annualised_sharpe(resample[:n], periods_per_year)
        if ratio is not None:
            ratios.append(ratio)
    if not ratios:
        return None
    ratios.sort()
    return _quantile(ratios, (1 - level) / 2), _quantile(ratios, (1 + level) / 2)


@dataclass(frozen=True, slots=True)
class FillRecord:
    """A simulated fill as the metrics need it."""

    asset: str
    side: str  # "buy" or "sell"
    time: datetime  # timezone-aware
    quantity: Decimal  # units bought or sold
    cash_idr: Decimal  # paid for a buy (all costs included) or received for a sell (after all costs)
    risk_idr: Decimal | None = None  # 1R of a buy (§6): the rupiah at risk down to the initial risk level

    def __post_init__(self) -> None:
        if self.side not in ("buy", "sell"):
            raise ValueError(f"side must be 'buy' or 'sell', not {self.side!r}")
        if self.time.utcoffset() is None:
            raise ValueError(f"fill time {self.time.isoformat()} has no time zone")
        if self.quantity <= 0 or self.cash_idr <= 0:
            raise ValueError("quantity and cash_idr must be positive")
        if self.risk_idr is not None and (self.side != "buy" or self.risk_idr <= 0):
            raise ValueError("risk_idr is a positive amount on a buy")


@dataclass(frozen=True, slots=True)
class RoundTrip:
    """A closed leg: a buy and the sell that closed it, net of all costs."""

    asset: str
    entry_time: datetime
    exit_time: datetime
    cost_idr: Decimal  # paid at entry, costs included
    proceeds_idr: Decimal  # received at exit, after costs
    pnl_idr: Decimal  # proceeds_idr - cost_idr
    pnl_pct: float  # pnl_idr / cost_idr as a fraction (0.02 = 2%)
    r_multiple: float | None  # pnl_idr / 1R; None when the buy recorded no 1R
    quantity: Decimal  # units bought and sold

    @property
    def entry_price_idr(self) -> Decimal:
        """Cost per unit, costs included."""
        with localcontext(_CONTEXT):
            return self.cost_idr / self.quantity

    @property
    def exit_price_idr(self) -> Decimal:
        """Proceeds per unit, after costs."""
        with localcontext(_CONTEXT):
            return self.proceeds_idr / self.quantity


def round_trips(fills: Sequence[FillRecord]) -> tuple[list[RoundTrip], list[FillRecord]]:
    """Pair fills into round trips per asset (§9: a round trip runs from an entry to its exit in a sleeve).

    Fills are taken in time order; equal times keep the input order. A buy opens a leg in its asset and the
    next sell of that asset closes the whole leg, because the engine always sells the whole sleeve.
    Returns the closed round trips in exit order and the buys whose legs are still open, in entry order.

    pnl_idr = proceeds - cost, pnl_pct = pnl_idr / cost, r_multiple = pnl_idr / risk_idr of the buy (None
    without risk_idr). Raises ValueError for a sell without an open leg, a buy while its asset has an open
    leg, or a sell whose quantity differs from the open leg's.
    """
    open_legs: dict[str, FillRecord] = {}
    closed: list[RoundTrip] = []
    with localcontext(_CONTEXT):
        for fill in sorted(fills, key=lambda f: f.time):
            entry = open_legs.get(fill.asset)
            if fill.side == "buy":
                if entry is not None:
                    raise ValueError(f"{fill.asset}: buy at {fill.time.isoformat()} while a leg is open")
                open_legs[fill.asset] = fill
                continue
            if entry is None:
                raise ValueError(f"{fill.asset}: sell at {fill.time.isoformat()} without an open leg")
            if fill.quantity != entry.quantity:
                raise ValueError(
                    f"{fill.asset}: sell of {fill.quantity} does not close the open leg of {entry.quantity}"
                )
            del open_legs[fill.asset]
            pnl = fill.cash_idr - entry.cash_idr
            closed.append(
                RoundTrip(
                    asset=fill.asset,
                    entry_time=entry.time,
                    exit_time=fill.time,
                    cost_idr=entry.cash_idr,
                    proceeds_idr=fill.cash_idr,
                    pnl_idr=pnl,
                    pnl_pct=float(pnl / entry.cash_idr),
                    r_multiple=None if entry.risk_idr is None else float(pnl / entry.risk_idr),
                    quantity=entry.quantity,
                )
            )
    return closed, sorted(open_legs.values(), key=lambda f: f.time)


@dataclass(frozen=True, slots=True)
class TradeStats:
    """Statistics of closed round trips, net of costs (§9)."""

    count: int
    wins: int  # pnl_idr > 0
    losses: int  # pnl_idr < 0; a round trip with a P/L of exactly 0 is neither
    win_rate: float | None  # wins / count
    wilson_lo: float | None  # Wilson 95% interval of the win rate
    wilson_hi: float | None
    avg_win_idr: Decimal | None  # mean P/L of the wins, to the cent
    avg_loss_idr: Decimal | None  # mean P/L of the losses (negative), to the cent
    profit_factor: float | None  # sum of the wins / |sum of the losses|; None without losses
    total_pnl_idr: Decimal
    avg_r_multiple: float | None  # mean r_multiple of the round trips that have one
    r_count: int  # round trips with an r_multiple


def trade_stats(closed: Sequence[RoundTrip]) -> TradeStats:
    """Win rate, averages, profit factor, total P/L and mean R of closed round trips (§9).

    - A win has pnl_idr > 0 and a loss pnl_idr < 0. win_rate = wins / count, with the Wilson score interval
      for 95% (app.research.stats.wilson); None without round trips.
    - avg_win_idr and avg_loss_idr are the mean pnl_idr of the wins and of the losses (the latter negative),
      rounded half-even to the cent.
    - profit_factor = sum of the winning pnl_idr / |sum of the losing pnl_idr|, None without losses (0.0
      with losses and no wins).
    - avg_r_multiple is the mean r_multiple of the r_count round trips whose buy recorded 1R.
    """
    with localcontext(_CONTEXT):
        gains = [trip.pnl_idr for trip in closed if trip.pnl_idr > 0]
        losses = [trip.pnl_idr for trip in closed if trip.pnl_idr < 0]
        r_multiples = [trip.r_multiple for trip in closed if trip.r_multiple is not None]
        count = len(closed)
        interval = wilson(len(gains), count)
        gross_win = sum(gains, ZERO)
        gross_loss = sum(losses, ZERO)
        return TradeStats(
            count=count,
            wins=len(gains),
            losses=len(losses),
            win_rate=len(gains) / count if count else None,
            wilson_lo=interval[0] if interval else None,
            wilson_hi=interval[1] if interval else None,
            avg_win_idr=(gross_win / len(gains)).quantize(CENT) if gains else None,
            avg_loss_idr=(gross_loss / len(losses)).quantize(CENT) if losses else None,
            profit_factor=float(gross_win / -gross_loss) if losses else None,
            total_pnl_idr=sum((trip.pnl_idr for trip in closed), ZERO),
            avg_r_multiple=math.fsum(r_multiples) / len(r_multiples) if r_multiples else None,
            r_count=len(r_multiples),
        )


def exit_vs_hold(exit_price: float, later_prices: Mapping[str, float | None]) -> dict[str, float | None]:
    """Price change after an exit per horizon: later_price / exit_price - 1, keyed like ``later_prices``.

    §9 uses the horizons "24h", "72h", "7d" and "end" (the end of the test). Both prices come from the same
    source, before costs (the simulation price of §5). A negative value means the price fell after the
    exit, so the exit avoided that fall; a positive value is the rise it gave up. A horizon without a price
    (not reached yet) stays None. Raises ValueError unless every given price is positive and finite.
    """
    for price in (exit_price, *later_prices.values()):
        if price is not None and not (math.isfinite(price) and price > 0):
            raise ValueError(f"prices must be positive and finite, not {price}")
    return {
        label: None if price is None else price / exit_price - 1.0 for label, price in later_prices.items()
    }


def whipsaws(
    closed: Sequence[RoundTrip], open_legs: Sequence[FillRecord], window: timedelta = WHIPSAW_WINDOW
) -> int:
    """Number of exits followed by a re-entry in the same asset at a higher price within ``window``.

    For each closed round trip the re-entry is the first leg of the same asset, closed or still open, that
    starts after the exit. The exit counts when that leg starts at most ``window`` after the exit (72 hours
    in §9) and its price per unit (cost / quantity, costs included) is above the exit's (proceeds /
    quantity, after costs). Because both prices include costs, a re-entry at an unchanged market price
    counts: the sleeve buys back fewer units than it sold. Raises ValueError unless window is positive.
    """
    if window <= timedelta(0):
        raise ValueError("window must be positive")
    with localcontext(_CONTEXT):
        entries: dict[str, list[tuple[datetime, Decimal]]] = {}
        for trip in closed:
            entries.setdefault(trip.asset, []).append((trip.entry_time, trip.entry_price_idr))
        for leg in open_legs:
            entries.setdefault(leg.asset, []).append((leg.time, leg.cash_idr / leg.quantity))
        for starts in entries.values():
            starts.sort(key=lambda entry: entry[0])
        count = 0
        for trip in closed:
            reentry = next((entry for entry in entries[trip.asset] if entry[0] > trip.exit_time), None)
            if reentry is None:
                continue
            reentry_time, reentry_price = reentry
            if reentry_time - trip.exit_time <= window and reentry_price > trip.exit_price_idr:
                count += 1
        return count

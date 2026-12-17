"""Risk metrics on plain series (SPEC M4-M11 §B.2, docs/paper-trading/BLUEPRINT.md §8, AGENT_DESIGN.md §7).

Pure functions without I/O. Returns are fractions (0.01 is 1%), ratios are floats and money is ``Decimal``.
A function returns None when its input is too short or degenerate; it never fills in a default. A caller
that substitutes one labels it as an assumption (beta None -> 1 labelled ``asumsi`` in app/risk/stress.py).

Definitions of the S7 risk snapshot:

- realised volatility 30 d = stdev of the daily log returns x sqrt(365) (annualised_volatility());
- beta 90 d vs BTC = cov / var of daily log returns, clipped to [0, 3] (beta());
- 30-day Pearson correlation of daily log returns (correlation());
- concentration = largest sleeve market value / account market value (concentration());
- 90-day percentile of ATR% (1d) for the volatility risk and the extreme conditions (percentile_of()).

The SPEC sets no minimum sample for beta and correlation; MIN_PAIRS = 20 aligned returns (the minimum
BLUEPRINT §9 sets for a Sharpe ratio) keeps a beta from three points out of the scenarios.

Comparisons with rule thresholds (at_least() and the other three) treat values within a relative 1e-12 as
equal, so a threshold met exactly in decimal is not lost to binary rounding: -0.03 - (-0.01) is
-0.019999999999999997 in floats, yet "<= -2 pp" holds.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import pairwise

MIN_PAIRS = 20
BETA_CLIP = (0.0, 3.0)
DAYS_PER_YEAR = 365
REL_TOL = 1e-12
_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)


def _tolerance(a: float, b: float) -> float:
    return REL_TOL * max(1.0, abs(a), abs(b))


def at_least(value: float, threshold: float) -> bool:
    """``value >= threshold``, counting a value within a relative 1e-12 of the threshold as equal."""
    return value >= threshold - _tolerance(value, threshold)


def at_most(value: float, threshold: float) -> bool:
    """``value <= threshold``, counting a value within a relative 1e-12 of the threshold as equal."""
    return value <= threshold + _tolerance(value, threshold)


def below(value: float, threshold: float) -> bool:
    """``value < threshold`` by more than a relative 1e-12."""
    return value < threshold - _tolerance(value, threshold)


def above(value: float, threshold: float) -> bool:
    """``value > threshold`` by more than a relative 1e-12."""
    return value > threshold + _tolerance(value, threshold)


def _check_finite(values: Sequence[float], name: str) -> None:
    for index, value in enumerate(values):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite; value {index} is {value}")


def daily_log_returns(closes: Sequence[float]) -> list[float]:
    """ln(c_i / c_(i-1)) of consecutive closes, oldest first: n closes give n - 1 returns.

    ``closes`` are daily closes without gaps (one per UTC day); a missing day would make one return span two
    days. Raises ValueError when a close is not positive and finite.
    """
    for index, close in enumerate(closes):
        if not (math.isfinite(close) and close > 0):
            raise ValueError(f"closes must be positive and finite; close {index} is {close}")
    return [math.log(current / previous) for previous, current in pairwise(closes)]


def _deviations(values: Sequence[float]) -> list[float]:
    mean = math.fsum(values) / len(values)
    return [value - mean for value in values]


def stdev(values: Sequence[float]) -> float | None:
    """Sample standard deviation sqrt(sum((x - mean)^2) / (n - 1)); None with fewer than two values.

    Equal values give exactly 0.0 (their float mean can be off in the last bit). The sum of squares uses
    math.sumprod (extended precision). Raises ValueError for a value that is not finite.
    """
    _check_finite(values, "values")
    if len(values) < 2:
        return None
    if max(values) == min(values):
        return 0.0
    deviations = _deviations(values)
    return math.sqrt(math.sumprod(deviations, deviations) / (len(values) - 1))


def annualised_volatility(returns: Sequence[float], periods_per_year: int = DAYS_PER_YEAR) -> float | None:
    """stdev(returns) x sqrt(periods_per_year): the S7 realised volatility of 30 daily log returns.

    None as stdev(). Raises ValueError for periods_per_year below 1 or a return that is not finite.
    """
    if periods_per_year < 1:
        raise ValueError("periods_per_year must be at least 1")
    deviation = stdev(returns)
    return None if deviation is None else deviation * math.sqrt(periods_per_year)


def _check_pairs(a: Sequence[float], b: Sequence[float], min_n: int) -> None:
    if min_n < 2:
        raise ValueError("min_n must be at least 2")
    if len(a) != len(b):
        raise ValueError(f"the series must be aligned: {len(a)} and {len(b)} values")
    _check_finite(a, "a")
    _check_finite(b, "b")


def beta(
    asset: Sequence[float],
    btc: Sequence[float],
    *,
    clip: tuple[float, float] = BETA_CLIP,
    min_n: int = MIN_PAIRS,
) -> float | None:
    """Beta of an asset to BTC: cov(asset, btc) / var(btc), clipped to ``clip`` ([0, 3] by default).

    ``asset`` and ``btc`` are daily log returns of the same days, aligned by date by the caller (90 days in
    S7). Covariance and variance use the same divisor, which cancels. None with fewer than ``min_n`` pairs or
    when the BTC returns are all equal (variance 0). BTC's own beta is 1 by rule; beta(btc, btc) is exactly
    1.0 as well. Raises ValueError for series of different length, a value that is not finite, min_n below
    2 or a clip whose lower bound exceeds the upper one.
    """
    low, high = clip
    if low > high:
        raise ValueError(f"clip {clip} has its lower bound above the upper one")
    _check_pairs(asset, btc, min_n)
    if len(btc) < min_n or max(btc) == min(btc):
        return None
    da, db = _deviations(asset), _deviations(btc)
    value = math.sumprod(da, db) / math.sumprod(db, db)
    return min(max(value, low), high)


def correlation(a: Sequence[float], b: Sequence[float], *, min_n: int = MIN_PAIRS) -> float | None:
    """Pearson correlation cov(a, b) / (sd(a) x sd(b)) of aligned series (S7: 30 days of daily log returns).

    None with fewer than ``min_n`` pairs or when either series is constant. The result is kept within
    [-1, 1] against rounding. Raises ValueError like beta().
    """
    _check_pairs(a, b, min_n)
    if len(a) < min_n or max(a) == min(a) or max(b) == min(b):
        return None
    da, db = _deviations(a), _deviations(b)
    value = math.sumprod(da, db) / math.sqrt(math.sumprod(da, da) * math.sumprod(db, db))
    return min(max(value, -1.0), 1.0)


def concentration(values: Mapping[str, Decimal]) -> tuple[str, float] | None:
    """The largest value and its share of the total: (name, largest / total) as a ratio (0.42 is 42%).

    S7 passes the market value of every sleeve of the account (sleeves held in cash included), so the total
    is the account market value. Of equal largest values the alphabetically first name is reported. None
    for an empty mapping or a total of 0. Raises ValueError for a negative or non-finite value and
    TypeError for a value that is not a Decimal (money is never a float, SPEC §D.1).
    """
    for name, value in values.items():
        if not isinstance(value, Decimal):
            raise TypeError(f"values must be Decimal; {name} is {type(value).__name__} {value!r}")
        if not value.is_finite() or value < 0:
            raise ValueError(f"values must be non-negative and finite; {name} is {value}")
    with localcontext(_CONTEXT):
        total = sum(values.values(), Decimal(0))
        if total == 0:
            return None
        name = min(values, key=lambda key: (-values[key], key))
        return name, float(values[name] / total)


def percentile_of(history: Sequence[float], value: float) -> float | None:
    """Percentile rank of ``value`` in ``history`` in percent: 100 x (count below + half the count equal) / n.

    The "mean" rank of SciPy's percentileofscore: equal values count half, so a flat history gives 50, a
    value above every element 100 and one below every element 0. S7 uses it for the 90-day percentile of
    ATR% (1d). None for an empty history. Raises ValueError for a value that is not finite.
    """
    _check_finite(history, "history")
    if not math.isfinite(value):
        raise ValueError(f"value must be finite, not {value}")
    if not history:
        return None
    lower = sum(1 for element in history if element < value)
    equal = sum(1 for element in history if element == value)
    return 100.0 * (lower + 0.5 * equal) / len(history)


def quantile(values: Sequence[float], q: float) -> float | None:
    """The q-quantile (0 <= q <= 1), interpolated linearly between order statistics (numpy's default).

    quantile(values, 0.5) is the median. None without values. Raises ValueError for q outside [0, 1] or a
    value that is not finite.
    """
    if not 0 <= q <= 1:
        raise ValueError(f"q must be within [0, 1], not {q}")
    _check_finite(values, "values")
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)

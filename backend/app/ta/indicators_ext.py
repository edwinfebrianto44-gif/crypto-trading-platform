"""Indicators added for the TA engine (M5), on chronological series like app/ta/indicators.py.

Every function returns a list aligned with its input, None before the first value. ``adx``, ``plus_di`` and
``minus_di`` repeat the floating-point operations of TA-Lib 0.8.4's ADX, PLUS_DI and MINUS_DI
(src/ta_func/ta_ADX.c, ta_PLUS_DI.c, ta_MINUS_DI.c) in the same order:

- One-period +DM is today's high minus yesterday's when that is positive and larger than yesterday's low minus
  today's (-DM mirrored); otherwise 0. The first DM and true-range sums add up candles 1 to period - 1, after
  that Wilder's smoothing is ``sum - sum * (1 / period) + today's value``.
- +DI = 100 * (+DM sum / true-range sum); a true-range sum below the smallest normal double gives 0 (TA-Lib
  0.8.4 no longer uses its fixed 1e-8 band there, so tiny prices keep their index).
- DX = 100 * |-DI - +DI| / (-DI + +DI), skipped when that sum is within 1e-14 of 0. The first ADX
  (index 2 * period - 1) is the mean of the first period DX values; after that
  ``adx - (adx - dx) * (1 / period)``.

tests/unit/test_ta_indicators_ext.py compares them with TA-Lib output
(tests/unit/data/talib_reference_adx.json). TA-Lib's unstable period is 0 by default, so the first values
are at index ``period`` (DI) and 2 * period - 1
(ADX); like the other indicators they settle after about 150 candles (docs/upgrade/GITHUB_RESEARCH_REPORT.md
§4.3), which callers check through the warm-up flags of app/ta/context.py.
"""

from __future__ import annotations

import math
import sys
from bisect import bisect_left, insort
from collections.abc import Sequence

_SMALLEST_NORMAL = sys.float_info.min  # TA-Lib's lower limit for the true-range sum
_DI_SUM_EPSILON = 1e-14  # TA_EPSILON: a DI sum this close to 0 leaves ADX unchanged


def adx(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> list[float | None]:
    """TA-Lib ADX: first value at index 2 * period - 1 (27 for 14)."""
    return _directional(highs, lows, closes, period)[2]


def plus_di(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> list[float | None]:
    """TA-Lib PLUS_DI: first value at index ``period``."""
    return _directional(highs, lows, closes, period)[0]


def minus_di(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> list[float | None]:
    """TA-Lib MINUS_DI: first value at index ``period``."""
    return _directional(highs, lows, closes, period)[1]


def _directional(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """(+DI, -DI, ADX) in one pass. TA-Lib computes the DIs inside ADX exactly as PLUS_DI and MINUS_DI do."""
    if period < 2:
        raise ValueError("period must be at least 2")
    if len(highs) != len(closes) or len(lows) != len(closes):
        raise ValueError("highs, lows and closes must have the same length")
    count = len(closes)
    plus: list[float | None] = [None] * count
    minus: list[float | None] = [None] * count
    out: list[float | None] = [None] * count
    if count <= period:
        return plus, minus, out
    inv_period = 1.0 / period
    first_adx = 2 * period - 1
    prev_high, prev_low, prev_close = highs[0], lows[0], closes[0]
    plus_dm = minus_dm = true_range_sum = sum_dx = value = 0.0
    for today in range(1, count):
        high, low = highs[today], lows[today]
        diff_p = high - prev_high
        diff_m = prev_low - low
        prev_high, prev_low = high, low
        plus_dm1 = diff_p if diff_p - diff_m > 0.0 and diff_p > 0.0 else 0.0
        minus_dm1 = diff_m if diff_m - diff_p > 0.0 and diff_m > 0.0 else 0.0
        true_range = high - low
        gap = abs(high - prev_close)
        if gap > true_range:
            true_range = gap
        gap = abs(low - prev_close)
        if gap > true_range:
            true_range = gap
        prev_close = closes[today]
        if today < period:
            plus_dm += plus_dm1
            minus_dm += minus_dm1
            true_range_sum += true_range
            continue
        plus_dm = plus_dm - plus_dm * inv_period + plus_dm1
        minus_dm = minus_dm - minus_dm * inv_period + minus_dm1
        true_range_sum = true_range_sum - true_range_sum * inv_period + true_range
        dx: float | None = None
        if true_range_sum >= _SMALLEST_NORMAL:
            plus_value = 100.0 * (plus_dm / true_range_sum)
            minus_value = 100.0 * (minus_dm / true_range_sum)
            di_sum = minus_value + plus_value
            if not -_DI_SUM_EPSILON < di_sum < _DI_SUM_EPSILON:
                dx = 100.0 * (abs(minus_value - plus_value) / di_sum)
        else:
            plus_value = minus_value = 0.0
        plus[today], minus[today] = plus_value, minus_value
        if today < first_adx:
            if dx is not None:
                sum_dx += dx
        elif today == first_adx:
            if dx is not None:
                sum_dx += dx
            value = sum_dx / period
            out[today] = value
        else:
            if dx is not None:
                value = value - (value - dx) * inv_period
            out[today] = value
    return plus, minus, out


def volume_ratio_series(volumes: Sequence[float], lookback: int = 20) -> list[float | None]:
    """volume / median of the ``lookback`` volumes before it, first at index ``lookback``.

    Equal to app.ta.structure.volume_ratio(volumes[: i + 1], lookback) at every index i (None when that
    median is 0), computed with one sorted window instead of a sort per candle.
    """
    if lookback < 1:
        raise ValueError("lookback must be at least 1")
    out: list[float | None] = [None] * len(volumes)
    if len(volumes) <= lookback:
        return out
    window = sorted(volumes[:lookback])
    middle = lookback // 2
    for i in range(lookback, len(volumes)):
        median = window[middle] if lookback % 2 else (window[middle - 1] + window[middle]) / 2
        out[i] = volumes[i] / median if median > 0 else None
        del window[bisect_left(window, volumes[i - lookback])]
        insort(window, volumes[i])
    return out


def taker_buy_ratio(
    taker_buy_quote: Sequence[float | None], quote_volume: Sequence[float | None]
) -> list[float | None]:
    """taker_buy_quote / quote_volume per candle; None when either is unknown or quote_volume is not > 0."""
    if len(taker_buy_quote) != len(quote_volume):
        raise ValueError("taker_buy_quote and quote_volume must have the same length")
    return [
        None if taker is None or quote is None or not quote > 0 else taker / quote
        for taker, quote in zip(taker_buy_quote, quote_volume, strict=True)
    ]


def realized_vol(closes: Sequence[float], window: int) -> list[float | None]:
    """Sample standard deviation (divisor window - 1) of the last ``window`` log returns, first at index
    ``window``. Not annualised. None where a close in the window is not positive."""
    if window < 2:
        raise ValueError("window must be at least 2")
    out: list[float | None] = [None] * len(closes)
    returns: list[float | None] = [None]  # no return for the first candle
    returns.extend(
        math.log(closes[i] / closes[i - 1]) if closes[i] > 0 and closes[i - 1] > 0 else None
        for i in range(1, len(closes))
    )
    for i in range(window, len(closes)):
        last = returns[i - window + 1 : i + 1]
        if any(value is None for value in last):
            continue
        values = [value for value in last if value is not None]
        mean = math.fsum(values) / window
        out[i] = math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (window - 1))
    return out


def percentile_rank(history: Sequence[float], value: float) -> float | None:
    """Percentile of ``value`` in ``history``, 0-100: the share of values below it plus half the share equal
    to it (so a flat history ranks its own value at 50). None for an empty history."""
    if not history:
        return None
    below = sum(1 for item in history if item < value)
    equal = sum(1 for item in history if item == value)
    return 100.0 * (below + 0.5 * equal) / len(history)


def ema_slope_atr(
    ema20: Sequence[float | None], atr14: Sequence[float | None], index: int, lag: int = 5
) -> float | None:
    """(EMA20[t-1] - EMA20[t-1-lag]) / ATR14[t-1] for t = ``index``: the trend before the candle at ``index``
    in ATRs (SPEC §B.4 "prior trend"). None without those values or with an ATR that is not > 0."""
    if lag < 1:
        raise ValueError("lag must be at least 1")
    if len(ema20) != len(atr14):
        raise ValueError("ema20 and atr14 must have the same length")
    if not lag + 1 <= index < len(ema20):
        return None
    newer, older, atr = ema20[index - 1], ema20[index - 1 - lag], atr14[index - 1]
    if newer is None or older is None or atr is None or not atr > 0:
        return None
    return (newer - older) / atr

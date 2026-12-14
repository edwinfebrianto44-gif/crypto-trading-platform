"""Indicators on chronological series, following TA-Lib's conventions.

tests/unit/test_ta_indicators.py (EMA, RSI) and tests/unit/test_ta_indicators_more.py (SMA, MACD, Bollinger
Bands, true range, ATR) compare them with TA-Lib 0.8.4 output; they agree to a relative 1e-9 from TA-Lib's
first value on, as Phase 2 found for the same formulas (docs/upgrade/GITHUB_RESEARCH_REPORT.md §4.2). Every
function returns lists aligned with its input; entries before the first value are None. Callers load enough
history for the values to settle (§4.3: at least 150 candles for RSI, MACD and ATR, 500 for EMA200).
"""

from __future__ import annotations

import math
from collections.abc import Sequence


def ema(values: Sequence[float], period: int) -> list[float | None]:
    """EMA with k = 2 / (period + 1), seeded with the average of the first ``period`` values (TA-Lib EMA)."""
    if period < 1:
        raise ValueError("period must be at least 1")
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev += k * (values[i] - prev)
        out[i] = prev
    return out


def rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    """Wilder's RSI. The first value, at index ``period``, averages the first ``period`` changes."""
    if period < 1:
        raise ValueError("period must be at least 1")
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gain = loss = 0.0
    for i in range(1, period + 1):
        change = closes[i] - closes[i - 1]
        if change > 0:
            gain += change
        else:
            loss -= change
    avg_gain, avg_loss = gain / period, loss / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    total = avg_gain + avg_loss
    # A series without any movement has no defined RSI; TA-Lib reports 0.
    return 100.0 * avg_gain / total if total > 0 else 0.0


def sma(values: Sequence[float], period: int) -> list[float | None]:
    """Average of the last ``period`` values, first at index period - 1 (TA-Lib SMA)."""
    if period < 1:
        raise ValueError("period must be at least 1")
    out: list[float | None] = [None] * len(values)
    out[period - 1 :] = _running_means(values, period)
    return out


def macd(
    closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """TA-Lib MACD: (line, signal, histogram), all three first at index slow + signal - 2 (33 for 12/26/9).

    line = fast EMA - slow EMA of the closes, signal = EMA of the line over ``signal`` values, histogram =
    line - signal. TA-Lib starts both EMAs on bar slow - 1: it seeds the fast EMA with the average of the
    ``fast`` closes ending there, not of the first ``fast`` closes, so the fast EMA is not ema(closes, fast).
    The signal EMA is seeded with the first ``signal`` line values, and the line is reported only from the
    bar where the signal starts. A signal period of 1 means no smoothing: signal = line, histogram = 0.
    Unlike TA-Lib, which swaps them, a slow period shorter than the fast one is rejected.
    """
    if fast < 1 or signal < 1:
        raise ValueError("periods must be at least 1")
    if slow < fast:
        raise ValueError("the slow period must not be shorter than the fast one")
    count = len(closes)
    line: list[float | None] = [None] * count
    signal_line: list[float | None] = [None] * count
    hist: list[float | None] = [None] * count
    first = slow + signal - 2
    if count <= first:
        return line, signal_line, hist
    lag = slow - fast
    # Both lists start at bar slow - 1.
    fast_ema = _values_from(ema(closes[lag:], fast), fast - 1)
    slow_ema = _values_from(ema(closes, slow), slow - 1)
    raw = [f - s for f, s in zip(fast_ema, slow_ema, strict=True)]
    smoothed = raw if signal == 1 else _values_from(ema(raw, signal), signal - 1)  # starts at bar ``first``
    for i, value in enumerate(smoothed, start=first):
        difference = raw[i - slow + 1]
        line[i], signal_line[i], hist[i] = difference, value, difference - value
    return line, signal_line, hist


def bollinger(
    closes: Sequence[float], period: int = 20, deviations: float = 2.0
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Bollinger Bands, TA-Lib BBANDS with matype SMA: (upper, middle, lower), first at index period - 1.

    middle = sma(closes, period); upper and lower = middle +- deviations x the population standard deviation
    of the same ``period`` closes. Over a window without movement the deviation is exactly 0, as in TA-Lib,
    so the three bands are equal there (zero band width). Like TA-Lib, the period must be at least 2.
    """
    if period < 2:
        raise ValueError("period must be at least 2")
    count = len(closes)
    upper: list[float | None] = [None] * count
    middle: list[float | None] = [None] * count
    lower: list[float | None] = [None] * count
    for i, mean in enumerate(_running_means(closes, period), start=period - 1):
        offset = deviations * _population_deviation(closes[i - period + 1 : i + 1])
        upper[i], middle[i], lower[i] = mean + offset, mean, mean - offset
    return upper, middle, lower


def true_range(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> list[float | None]:
    """The greatest of high - low, |high - previous close| and |low - previous close| (TA-Lib TRANGE).

    The first value is at index 1: candle 0 has no previous close.
    """
    _check_same_length(highs, lows, closes)
    out: list[float | None] = [None] * len(closes)
    for i in range(1, len(closes)):
        out[i] = _true_range(highs[i], lows[i], closes[i - 1])
    return out


def atr(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> list[float | None]:
    """Average true range with Wilder's smoothing (TA-Lib ATR).

    The first value, at index ``period``, averages the true ranges of candles 1 to ``period``; after that
    atr = (previous atr x (period - 1) + true range) / period.
    """
    if period < 1:
        raise ValueError("period must be at least 1")
    _check_same_length(highs, lows, closes)
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    total = 0.0
    for i in range(1, period + 1):
        total += _true_range(highs[i], lows[i], closes[i - 1])
    average = total / period
    out[period] = average
    for i in range(period + 1, len(closes)):
        average = (average * (period - 1) + _true_range(highs[i], lows[i], closes[i - 1])) / period
        out[i] = average
    return out


def _running_means(values: Sequence[float], period: int) -> list[float]:
    """Means of the windows of ``period`` values ending at index period - 1, period, and so on.

    As in TA-Lib, one running total adds the newest value and subtracts the oldest, in input order, which
    gives TA-Lib's values exactly (sum() would round differently).
    """
    means: list[float] = []
    total = 0.0
    for value in values[: period - 1]:
        total += value
    for i in range(period - 1, len(values)):
        total += values[i]
        means.append(total / period)
        total -= values[i - period + 1]
    return means


def _values_from(series: list[float | None], start: int) -> list[float]:
    """``series[start:]`` as floats, for an indicator whose first value is at ``start`` (no None after it)."""
    return [value for value in series[start:] if value is not None]


def _population_deviation(window: Sequence[float]) -> float:
    """Population standard deviation (divisor len(window)) of a non-empty window.

    It works on the distances from the window's first value: they are exact for nearby prices, and all 0 for
    a window without movement, which therefore gets exactly 0.
    """
    distances = [value - window[0] for value in window]
    mean = math.fsum(distances) / len(distances)
    return math.sqrt(math.fsum((d - mean) * (d - mean) for d in distances) / len(distances))


def _true_range(high: float, low: float, previous_close: float) -> float:
    return max(high - low, abs(high - previous_close), abs(low - previous_close))


def _check_same_length(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> None:
    if len(highs) != len(closes) or len(lows) != len(closes):
        raise ValueError("highs, lows and closes must have the same length")

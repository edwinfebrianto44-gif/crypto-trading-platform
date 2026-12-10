"""Indicators on chronological series, following TA-Lib's conventions.

tests/unit/test_ta_indicators.py compares them with TA-Lib output; Phase 2 found the same formulas equal to
TA-Lib from the first value (docs/upgrade/GITHUB_RESEARCH_REPORT.md §4.2). Entries before the first value
are None. Callers load enough history for the values to settle (§4.3: at least 150 candles for RSI).
"""

from __future__ import annotations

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

"""Reference numpy implementations used by the Phase 2 experiments.

Indicators follow TA-Lib's seeding conventions so they can be cross-checked against TA-Lib:
EMA seeded with an SMA, RSI/ATR with Wilder smoothing seeded by a simple average, MACD with
the fast EMA seeded at the slow EMA's first index, Bollinger with population standard deviation.
Pattern definitions are explicit and documented next to each function.
"""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

Array = np.ndarray


def sma(x: Array, n: int) -> Array:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = sliding_window_view(x, n).mean(axis=1)
    return out


def ema(x: Array, n: int, first: int | None = None) -> Array:
    """EMA, k = 2/(n+1), seeded with the SMA of the n values ending at index `first` (default n-1)."""
    x = np.asarray(x, dtype=float)
    first = n - 1 if first is None else first
    out = np.full(len(x), np.nan)
    if len(x) <= first:
        return out
    k = 2.0 / (n + 1)
    prev = float(x[first - n + 1: first + 1].mean())
    out[first] = prev
    for i in range(first + 1, len(x)):
        prev += k * (x[i] - prev)
        out[i] = prev
    return out


def rsi(close: Array, n: int = 14) -> Array:
    """Wilder RSI; first value at index n from the simple average of the first n changes."""
    close = np.asarray(close, dtype=float)
    out = np.full(len(close), np.nan)
    diff = np.diff(close)
    if len(diff) < n:
        return out
    gain, loss = np.clip(diff, 0, None), np.clip(-diff, 0, None)
    avg_gain, avg_loss = float(gain[:n].mean()), float(loss[:n].mean())

    def value(g: float, lo: float) -> float:
        return 100.0 * g / (g + lo) if g + lo > 0 else 0.0

    out[n] = value(avg_gain, avg_loss)
    for i in range(n, len(diff)):
        avg_gain = (avg_gain * (n - 1) + gain[i]) / n
        avg_loss = (avg_loss * (n - 1) + loss[i]) / n
        out[i + 1] = value(avg_gain, avg_loss)
    return out


def macd(close: Array, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[Array, Array, Array]:
    first = slow - 1
    line = ema(close, fast, first) - ema(close, slow, first)
    sig = np.full(len(line), np.nan)
    sig[first:] = ema(line[first:], signal)
    line[: first + signal - 1] = np.nan  # TA-Lib starts all three outputs at the same index
    return line, sig, line - sig


def true_range(high: Array, low: Array, close: Array) -> Array:
    tr = np.full(len(close), np.nan)
    tr[1:] = np.maximum.reduce([high[1:] - low[1:], np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])])
    return tr


def atr(high: Array, low: Array, close: Array, n: int = 14) -> Array:
    tr = true_range(high, low, close)
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    prev = float(tr[1: n + 1].mean())
    out[n] = prev
    for i in range(n + 1, len(close)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def bbands(close: Array, n: int = 20, k: float = 2.0) -> tuple[Array, Array, Array]:
    close = np.asarray(close, dtype=float)
    mid = sma(close, n)
    std = np.full(len(close), np.nan)
    if len(close) >= n:
        std[n - 1:] = sliding_window_view(close, n).std(axis=1)  # population std, like TA-Lib
    return mid + k * std, mid, mid - k * std


# ---------------------------------------------------------------- candlestick patterns (own definitions)
def _shift(x: Array, k: int = 1) -> Array:
    out = np.full(len(x), np.nan)
    out[k:] = x[:-k]
    return out


def bullish_engulfing(o: Array, h: Array, low: Array, c: Array) -> Array:
    """Previous candle bearish, current bullish, current real body covers the previous real body."""
    po, pc = _shift(o), _shift(c)
    return (pc < po) & (c > o) & (o <= pc) & (c >= po) & ((c - o) > (po - pc))


def bearish_engulfing(o: Array, h: Array, low: Array, c: Array) -> Array:
    po, pc = _shift(o), _shift(c)
    return (pc > po) & (c < o) & (o >= pc) & (c <= po) & ((o - c) > (pc - po))


def inside_bar(o: Array, h: Array, low: Array, c: Array) -> Array:
    """Range inside the previous candle's range (strict). Body-based cousin in TA-Lib: CDLHARAMI."""
    return (h < _shift(h)) & (low > _shift(low))


def outside_bar(o: Array, h: Array, low: Array, c: Array) -> Array:
    """Range engulfs the previous candle's range (strict). Body-based cousin in TA-Lib: CDLENGULFING."""
    return (h > _shift(h)) & (low < _shift(low))


def _avg_range(h: Array, low: Array, n: int = 5) -> Array:
    """Mean high-low range of the n candles BEFORE each candle (TA-Lib 'Equal' uses HighLow, 5, 0.05)."""
    return _shift(sma(h - low, n))


def tweezer_bottom(o: Array, h: Array, low: Array, c: Array, tol: float = 0.05) -> Array:
    """Bearish candle then bullish candle whose lows match within tol x average range."""
    return (_shift(c) < _shift(o)) & (c > o) & (np.abs(low - _shift(low)) <= tol * _avg_range(h, low))


def tweezer_top(o: Array, h: Array, low: Array, c: Array, tol: float = 0.05) -> Array:
    return (_shift(c) > _shift(o)) & (c < o) & (np.abs(h - _shift(h)) <= tol * _avg_range(h, low))


def prior_return(c: Array, lookback: int = 10) -> Array:
    """Return of the `lookback` candles BEFORE each candle: c[i-1] / c[i-1-lookback] - 1."""
    out = np.full(len(c), np.nan)
    out[lookback + 1:] = c[lookback:-1] / c[:-lookback - 1] - 1.0
    return out


def wilson(successes: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (centre - half, centre + half)

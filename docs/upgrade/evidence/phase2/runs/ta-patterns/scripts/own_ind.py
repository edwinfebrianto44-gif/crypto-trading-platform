"""Own reference implementations (numpy) of EMA, RSI, MACD, ATR, Bollinger, TA-Lib-compatible seeding.

Conventions (match TA-Lib defaults, TA_COMPATIBILITY_DEFAULT):
- EMA(n): first value at index n-1 = SMA of the first n inputs, then e = e + k*(x-e), k = 2/(n+1).
- RSI(n): Wilder. First avg gain/loss at index n = simple mean of the first n changes, then
  avg = (avg*(n-1) + x)/n. RSI = 100*avg_gain/(avg_gain+avg_loss) (0 when both are 0).
- MACD(f,s,sig): TA-Lib aligns both EMAs to start at index s-1+... : the fast EMA is seeded with the SMA of
  the f values ending at index s-1 (talib_compat=True). talib_compat=False gives the textbook version
  (independent EMAs, each SMA-seeded at its own index).
- ATR(n): TR from index 1 (needs previous close). First ATR at index n = mean(TR[1..n]), then Wilder.
- Bollinger(n,k): SMA +- k * population std (ddof=0), same as TA-Lib BBANDS defaults.
Every output is a float64 array of the input length with NaN during warm-up.
"""
from __future__ import annotations

import math

import numpy as np


def ema(x: np.ndarray, n: int, start: int = 0) -> np.ndarray:
    """EMA seeded with the SMA of x[start:start+n]; first value at start+n-1."""
    out = np.full(len(x), np.nan)
    first = start + n - 1
    if len(x) <= first:
        return out
    k = 2.0 / (n + 1)
    e = float(np.mean(x[start : start + n]))
    out[first] = e
    for i in range(first + 1, len(x)):
        e += k * (x[i] - e)
        out[i] = e
    return out


def rsi(close: np.ndarray, n: int = 14) -> np.ndarray:
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    d = np.diff(close)
    gain = np.where(d > 0, d, 0.0)
    loss = np.where(d < 0, -d, 0.0)
    ag = float(gain[:n].mean())
    al = float(loss[:n].mean())
    out[n] = 0.0 if ag + al == 0 else 100.0 * ag / (ag + al)
    for i in range(n, len(d)):
        ag = (ag * (n - 1) + gain[i]) / n
        al = (al * (n - 1) + loss[i]) / n
        out[i + 1] = 0.0 if ag + al == 0 else 100.0 * ag / (ag + al)
    return out


def macd(close: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9, talib_compat: bool = True):
    slow_e = ema(close, slow)
    if talib_compat:
        fast_e = ema(close, fast, start=slow - fast)  # seeded on the window ending at slow-1
    else:
        fast_e = ema(close, fast)
    line = fast_e - slow_e  # NaN before slow-1
    sig = np.full(len(close), np.nan)
    valid = np.flatnonzero(~np.isnan(line))
    if len(valid) >= signal:
        sig_part = ema(line[valid[0] :], signal)
        sig[valid[0] :] = sig_part
    if talib_compat:  # TA-Lib reports the line only where the signal exists
        line = np.where(np.isnan(sig), np.nan, line)
    return line, sig, line - sig


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    tr = np.full(len(close), np.nan)
    pc = close[:-1]
    tr[1:] = np.maximum(high[1:] - low[1:], np.maximum(np.abs(high[1:] - pc), np.abs(low[1:] - pc)))
    return tr


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14) -> np.ndarray:
    tr = true_range(high, low, close)
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    a = float(np.mean(tr[1 : n + 1]))
    out[n] = a
    for i in range(n + 1, len(close)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def bollinger(close: np.ndarray, n: int = 20, k: float = 2.0):
    mid = np.full(len(close), np.nan)
    sd = np.full(len(close), np.nan)
    if len(close) >= n:
        w = np.lib.stride_tricks.sliding_window_view(close, n)
        mid[n - 1 :] = w.mean(axis=1)
        sd[n - 1 :] = w.std(axis=1)  # ddof=0
    return mid + k * sd, mid, mid - k * sd


def ema_slope(e: np.ndarray, lag: int = 5) -> np.ndarray:
    out = np.full(len(e), np.nan)
    out[lag:] = e[lag:] - e[:-lag]
    return out


# ---------------------------------------------------------------- pure-Python (no numpy) variants
def py_ema(x: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(x)
    if len(x) < n:
        return out
    k = 2.0 / (n + 1)
    e = math.fsum(x[:n]) / n
    out[n - 1] = e
    for i in range(n, len(x)):
        e += k * (x[i] - e)
        out[i] = e
    return out


def py_rsi(c: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(c)
    if len(c) <= n:
        return out
    ag = al = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        ag += max(d, 0.0)
        al += max(-d, 0.0)
    ag /= n
    al /= n
    out[n] = 0.0 if ag + al == 0 else 100.0 * ag / (ag + al)
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        ag = (ag * (n - 1) + max(d, 0.0)) / n
        al = (al * (n - 1) + max(-d, 0.0)) / n
        out[i] = 0.0 if ag + al == 0 else 100.0 * ag / (ag + al)
    return out


def py_atr(h: list[float], l: list[float], c: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(c)
    if len(c) <= n:
        return out
    tr = [0.0] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    a = math.fsum(tr[1 : n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def py_bollinger(c: list[float], n: int = 20, k: float = 2.0):
    up: list[float | None] = [None] * len(c)
    mid: list[float | None] = [None] * len(c)
    lo: list[float | None] = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1 : i + 1]
        m = math.fsum(w) / n
        sd = math.sqrt(math.fsum((v - m) ** 2 for v in w) / n)
        up[i], mid[i], lo[i] = m + k * sd, m, m - k * sd
    return up, mid, lo


def py_macd(c: list[float], fast: int = 12, slow: int = 26, signal: int = 9):
    s = py_ema(c, slow)
    f_part = py_ema(c[slow - fast :], fast)
    f = [None] * (slow - fast) + f_part
    line = [None if (a is None or b is None) else a - b for a, b in zip(f, s)]
    first = slow - 1
    sig_part = py_ema([v for v in line[first:]], signal)  # type: ignore[misc]
    sig = [None] * first + sig_part
    return line, sig

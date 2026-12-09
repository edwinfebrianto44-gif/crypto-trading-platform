"""Prototype: own deterministic candlestick definitions in numpy.

mode "talib": replicates TA-Lib 0.8.4 default candle settings so tests can cross-validate bar by bar:
  BodyShort = avg real body of the 10 previous candles * 1.0, BodyLong same (> avg), BodyDoji = 0.1 * avg high-low (10),
  ShadowLong = real body of the candle itself * 1.0, ShadowVeryShort = 0.1 * avg high-low (10),
  Near = 0.2 * avg high-low of the 5 candles before the reference candle, Equal = 0.05 * avg high-low (5).
Patterns TA-Lib lacks (own definitions, explicit thresholds):
  inside bar  : high < prev high and low > prev low (strict, same as pandas-ta-classic cdl_inside)
  outside bar : high > prev high and low < prev low; sign = candle colour
  tweezer bottom: prev bearish, current bullish, |low - prev low| <= TWEEZER_TOL * ATR14(prev)
  tweezer top   : prev bullish, current bearish, |high - prev high| <= TWEEZER_TOL * ATR14(prev)
Trend context is NOT applied here; it is a separate, explicit filter (see trend_filter) so that the raw shape
can be cross-validated against TA-Lib and the context can be unit-tested on its own.
Outputs follow TA-Lib's convention: +100 bullish, -100 bearish, 0 none (engulfing +-80 when one end is equal).
"""
from __future__ import annotations

import numpy as np

import own_ind as oi

TWEEZER_TOL = 0.05


def avg_prev(x: np.ndarray, n: int) -> np.ndarray:
    """mean(x[i-n:i]) (previous n values, current excluded); NaN where not available."""
    out = np.full(len(x), np.nan)
    if len(x) > n:
        cs = np.concatenate(([0.0], np.cumsum(x)))
        out[n:] = (cs[n:-1] - cs[: len(x) - n]) / n
    return out


def shift(x: np.ndarray, k: int = 1) -> np.ndarray:
    out = np.full(len(x), np.nan)
    out[k:] = x[:-k]
    return out


def bshift(m: np.ndarray, k: int = 1) -> np.ndarray:
    """Shift a boolean mask by k bars, filling with False."""
    out = np.zeros(len(m), dtype=bool)
    out[k:] = m[:-k]
    return out


class Candles:
    def __init__(self, o, h, l, c):
        self.o, self.h, self.l, self.c = o, h, l, c
        self.body = np.abs(c - o)
        self.hl = h - l
        self.top = np.maximum(o, c)
        self.bot = np.minimum(o, c)
        self.upper = h - self.top
        self.lower = self.bot - l
        self.white = c >= o
        self.black = ~self.white
        self.avg_body10 = avg_prev(self.body, 10)
        self.avg_hl10 = avg_prev(self.hl, 10)
        self.avg_hl5 = avg_prev(self.hl, 5)


def _sig(mask: np.ndarray, value) -> np.ndarray:
    out = np.zeros(len(mask), dtype=np.int32)
    v = np.broadcast_to(value, mask.shape)
    out[mask] = v[mask]
    return out


def doji(k: Candles):
    with np.errstate(invalid="ignore"):
        return _sig(k.body <= 0.1 * k.avg_hl10, 100)


def spinning_top(k: Candles):
    with np.errstate(invalid="ignore"):
        m = (k.body < k.avg_body10) & (k.upper > k.body) & (k.lower > k.body)
    return _sig(m, np.where(k.white, 100, -100))


def _hammer_shape(k: Candles):
    with np.errstate(invalid="ignore"):
        return (k.body < k.avg_body10) & (k.lower > k.body) & (k.upper < 0.1 * k.avg_hl10)


def hammer(k: Candles):
    near_prev = shift(0.2 * k.avg_hl5)
    with np.errstate(invalid="ignore"):
        m = _hammer_shape(k) & (k.bot <= shift(k.l) + near_prev)
    return _sig(m, 100)


def hanging_man(k: Candles):
    near_prev = shift(0.2 * k.avg_hl5)
    with np.errstate(invalid="ignore"):
        m = _hammer_shape(k) & (k.bot >= shift(k.h) - near_prev)
    return _sig(m, -100)


def _star_shape(k: Candles):
    with np.errstate(invalid="ignore"):
        return (k.body < k.avg_body10) & (k.upper > k.body) & (k.lower < 0.1 * k.avg_hl10)


def shooting_star(k: Candles):
    with np.errstate(invalid="ignore"):
        m = _star_shape(k) & (k.bot > shift(k.top))  # real-body gap up
    return _sig(m, -100)


def inverted_hammer(k: Candles):
    with np.errstate(invalid="ignore"):
        m = _star_shape(k) & (k.top < shift(k.bot))  # real-body gap down
    return _sig(m, 100)


def engulfing(k: Candles):
    o, c = k.o, k.c
    po, pc = shift(o), shift(c)
    with np.errstate(invalid="ignore"):
        bull = k.white & bshift(k.black) & (((c >= po) & (o < pc)) | ((c > po) & (o <= pc)))
        bear = k.black & bshift(k.white) & (((o >= pc) & (c < po)) | ((o > pc) & (c <= po)))
    strict = (o != pc) & (c != po)
    val = np.where(strict, 100, 80) * np.where(k.white, 1, -1)
    return _sig(bull | bear, val)


def morning_star(k: Candles, pen: float = 0.3):
    b, c = k.body, k.c
    with np.errstate(invalid="ignore"):
        m = ((shift(b, 2) > shift(k.avg_body10, 2)) & bshift(k.black, 2)
             & (shift(b) <= shift(k.avg_body10)) & (shift(k.top) < shift(k.bot, 2))
             & (b > k.avg_body10) & k.white & (c > shift(c, 2) + shift(b, 2) * pen))
    return _sig(m, 100)


def evening_star(k: Candles, pen: float = 0.3):
    b, c = k.body, k.c
    with np.errstate(invalid="ignore"):
        m = ((shift(b, 2) > shift(k.avg_body10, 2)) & bshift(k.white, 2)
             & (shift(b) <= shift(k.avg_body10)) & (shift(k.bot) > shift(k.top, 2))
             & (b > k.avg_body10) & k.black & (c < shift(c, 2) - shift(b, 2) * pen))
    return _sig(m, -100)


def piercing(k: Candles):
    b, o, c = k.body, k.o, k.c
    with np.errstate(invalid="ignore"):
        m = (bshift(k.black) & (shift(b) > shift(k.avg_body10))
             & k.white & (b > k.avg_body10) & (o < shift(k.l)) & (c < shift(o))
             & (c > shift(c) + shift(b) * 0.5))
    return _sig(m, 100)


def dark_cloud_cover(k: Candles, pen: float = 0.5):
    b, o, c = k.body, k.o, k.c
    with np.errstate(invalid="ignore"):
        m = (bshift(k.white) & (shift(b) > shift(k.avg_body10)) & k.black
             & (o > shift(k.h)) & (c > shift(o)) & (c < shift(c) - shift(b) * pen))
    return _sig(m, -100)


def three_black_crows(k: Candles):
    o, c, h = k.o, k.c, k.h
    with np.errstate(invalid="ignore"):
        blk = k.black & (k.lower < 0.1 * k.avg_hl10)
        m = (bshift(k.white, 3) & bshift(blk, 2) & bshift(blk) & blk
             & (shift(o) < shift(o, 2)) & (shift(o) > shift(c, 2)) & (o < shift(o)) & (o > shift(c))
             & (shift(h, 3) > shift(c, 2)) & (shift(c, 2) > shift(c)) & (shift(c) > c))
    return _sig(m, -100)


def three_white_soldiers_simplified(k: Candles):
    """Simplified (NOT TA-Lib exact: no Near/Far body-size checks): 3 white candles, higher closes, each opening
    inside the previous real body, very short upper shadows."""
    o, c = k.o, k.c
    with np.errstate(invalid="ignore"):
        ws = k.white & (k.upper < 0.1 * k.avg_hl10)
        m = (bshift(ws, 2) & bshift(ws) & ws & (c > shift(c)) & (shift(c) > shift(c, 2))
             & (shift(o) > shift(o, 2)) & (shift(o) <= shift(c, 2)) & (o > shift(o)) & (o <= shift(c)))
    return _sig(m, 100)


def rise_fall_three_simplified(k: Candles):
    """Simplified (NOT TA-Lib exact): long candle, three short candles inside its range, final long candle of the
    same colour closing beyond the first close. +100 rising, -100 falling."""
    b, c, h, l = k.body, k.c, k.h, k.l
    with np.errstate(invalid="ignore"):
        long_ = b > k.avg_body10
        short = b < k.avg_body10
        inside = np.ones(len(c), dtype=bool)
        for j in (1, 2, 3):
            inside &= (shift(h, j) < shift(h, 4)) & (shift(l, j) > shift(l, 4)) & bshift(short, j)
        first_long = bshift(long_, 4)
        rising = first_long & bshift(k.white, 4) & inside & long_ & k.white & (c > shift(c, 4))
        falling = first_long & bshift(k.black, 4) & inside & long_ & k.black & (c < shift(c, 4))
    return _sig(rising, 100) + _sig(falling, -100)


def inside_bar(k: Candles):
    with np.errstate(invalid="ignore"):
        m = (k.h < shift(k.h)) & (k.l > shift(k.l))
    return _sig(m, 100)


def outside_bar(k: Candles):
    with np.errstate(invalid="ignore"):
        m = (k.h > shift(k.h)) & (k.l < shift(k.l))
    return _sig(m, np.where(k.white, 100, -100))


def tweezers(k: Candles, atr_prev: np.ndarray):
    with np.errstate(invalid="ignore"):
        bottom = bshift(k.black) & k.white & (np.abs(k.l - shift(k.l)) <= TWEEZER_TOL * atr_prev)
        top = bshift(k.white) & k.black & (np.abs(k.h - shift(k.h)) <= TWEEZER_TOL * atr_prev)
    return _sig(bottom, 100), _sig(top, -100)


def trend_filter(close: np.ndarray, atr: np.ndarray, lag: int = 5, min_slope_atr: float = 0.0):
    """Prior trend at bar i from closed bars only: EMA20 slope between i-1-lag and i-1, in ATR units.
    Returns +1 (up), -1 (down), 0 (flat/unknown)."""
    e = oi.ema(close, 20)
    slope = np.full(len(close), np.nan)
    slope[lag + 1 :] = (e[lag:-1] - e[: -lag - 1]) / atr[lag:-1]
    out = np.zeros(len(close), dtype=np.int8)
    with np.errstate(invalid="ignore"):
        out[slope > min_slope_atr] = 1
        out[slope < -min_slope_atr] = -1
    return out


def all_patterns(o, h, l, c, atr: np.ndarray | None = None) -> dict[str, np.ndarray]:
    k = Candles(o, h, l, c)
    if atr is None:
        atr = oi.atr(h, l, c, 14)
    tb, tt = tweezers(k, shift(atr))
    return {"CDLDOJI": doji(k), "CDLSPINNINGTOP": spinning_top(k), "CDLHAMMER": hammer(k),
            "CDLHANGINGMAN": hanging_man(k), "CDLSHOOTINGSTAR": shooting_star(k),
            "CDLINVERTEDHAMMER": inverted_hammer(k), "CDLENGULFING": engulfing(k),
            "CDLMORNINGSTAR": morning_star(k), "CDLEVENINGSTAR": evening_star(k), "CDLPIERCING": piercing(k),
            "CDLDARKCLOUDCOVER": dark_cloud_cover(k), "CDL3BLACKCROWS": three_black_crows(k),
            "3WS_SIMPLIFIED": three_white_soldiers_simplified(k), "RF3_SIMPLIFIED": rise_fall_three_simplified(k),
            "INSIDE": inside_bar(k), "OUTSIDE": outside_bar(k), "TWEEZERBOTTOM": tb, "TWEEZERTOP": tt}

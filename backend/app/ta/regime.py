"""Market regime of one timeframe at a candle's close (SPEC §B.4 "Regime"), recorded for 1h, 4h and 1d.

- ADX14 >= 25 and EMA20 > EMA50: trend_up; ADX14 >= 25 and EMA20 < EMA50: trend_down;
- ADX14 < 20: range; anything else (20 <= ADX < 25, or equal EMAs): transition.
- volatile: the candle's ATR% (100 x ATR14 / close) ranks at or above the 90th percentile of the ATR% history
  passed in (90 days of the same timeframe); False when that history is empty.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.ta import indicators
from app.ta.frame import CandleFrame
from app.ta.indicators_ext import adx, percentile_rank

ADX_PERIOD = 14
ATR_PERIOD = 14
EMA_FAST, EMA_SLOW = 20, 50
TREND_ADX = 25.0  # at or above: trending
RANGE_ADX = 20.0  # below: range
VOLATILE_PERCENTILE = 90.0  # at or above: volatile


class RegimeState(StrEnum):
    TREND_UP = "trend_up"
    TREND_DOWN = "trend_down"
    RANGE = "range"
    TRANSITION = "transition"


@dataclass(frozen=True, slots=True)
class Regime:
    state: RegimeState
    volatile: bool
    adx: float | None
    ema20: float | None
    ema50: float | None
    atr_pct: float | None  # 100 x ATR14 / close
    atr_pct_percentile: float | None  # 0-100 within the history; None without history


def regime_at(frame: CandleFrame, index: int, *, atr_pct_history: Sequence[float]) -> Regime | None:
    """The regime at the close of ``frame.rows[index]`` from that candle and the ones before it; None until
    ADX14 and EMA50 have values (index 49)."""
    if not 0 <= index < len(frame.rows):
        raise IndexError(f"index {index} is outside the {len(frame.rows)} candles")
    rows = frame.rows[: index + 1]
    highs = [row.high for row in rows]
    lows = [row.low for row in rows]
    closes = [row.close for row in rows]
    adx_value = adx(highs, lows, closes, ADX_PERIOD)[index]
    fast = indicators.ema(closes, EMA_FAST)[index]
    slow = indicators.ema(closes, EMA_SLOW)[index]
    if adx_value is None or fast is None or slow is None:
        return None
    atr = indicators.atr(highs, lows, closes, ATR_PERIOD)[index]
    close = closes[index]
    atr_pct = 100.0 * atr / close if atr is not None and close > 0 else None
    percentile = None if atr_pct is None else percentile_rank(atr_pct_history, atr_pct)
    return Regime(
        state=classify(adx_value, fast, slow),
        volatile=percentile is not None and percentile >= VOLATILE_PERCENTILE,
        adx=adx_value,
        ema20=fast,
        ema50=slow,
        atr_pct=atr_pct,
        atr_pct_percentile=percentile,
    )


def classify(adx_value: float, ema_fast: float, ema_slow: float) -> RegimeState:
    if adx_value >= TREND_ADX and ema_fast > ema_slow:
        return RegimeState.TREND_UP
    if adx_value >= TREND_ADX and ema_fast < ema_slow:
        return RegimeState.TREND_DOWN
    if adx_value < RANGE_ADX:
        return RegimeState.RANGE
    return RegimeState.TRANSITION

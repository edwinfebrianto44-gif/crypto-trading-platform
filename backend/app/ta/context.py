"""The nine context checks of a pattern hit (SPEC §B.4 "Context checks"), each True, False or None (unknown).

Bullish rules are listed; bearish ones are mirrored. ATR is ATR14 of the pattern's timeframe at its candle.

1. near_sr: |low - support| <= 0.5 x ATR (bearish |high - resistance|); neutral patterns: either level.
2. prior_trend: slope = (EMA20[t-1] - EMA20[t-6]) / ATR14[t-1] is "down" at <= -0.5, "up" at >= +0.5, else
   "flat". A bullish reversal needs "down", a bearish one "up", a continuation the trend of its own direction;
   None for neutral patterns.
3. volume: volume >= 1.5 x the median volume of the 20 previous candles.
4. rsi: RSI14 <= 40, or rising with RSI14[t-1] < 35 (bearish: >= 60, or falling from > 65).
5. macd: MACD histogram[t] > histogram[t-1] (bearish: <).
6. ema: reversals close <= EMA50 + 0.5 x ATR (bearish close >= EMA50 - 0.5 x ATR); continuations
   EMA20 > EMA50 (bearish <).
7. size: body >= 0.5 x ATR, for engulfing, piercing line, dark cloud cover and the stars (None otherwise).
8. mtf: None at insert time ("belum close"); ``mtf_check`` resolves it once the confirming higher-timeframe
   candle (app.ta.mtf) has closed: that candle is not opposite, sign x (close - open) >= 0.
9. regime: the ATR% (1h) percentile over 90 days is below 95.

Checks that need a direction (2, 4, 5, 6, 7, 8) are None for neutral patterns, which are context only.
The row is ``stable`` (warmed up, GITHUB_RESEARCH_REPORT §4.3) from 150 candles of the pattern's timeframe;
EMA200 needs 500 and is no input of any check.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.ta import indicators
from app.ta.candles20 import PATTERN_KIND, Hit20, Pattern20
from app.ta.frame import CandleFrame, CandleRow
from app.ta.indicators_ext import adx, ema_slope_atr, taker_buy_ratio, volume_ratio_series
from app.ta.levels import LevelSet

CHECK_NAMES = ("near_sr", "prior_trend", "volume", "rsi", "macd", "ema", "size", "mtf", "regime")
STABLE_CANDLES = 150  # RSI, MACD, ATR and ADX settled
EMA200_STABLE_CANDLES = 500
NEAR_SR_ATR = 0.5
TREND_LAG = 5
TREND_SLOPE_ATR = 0.5
VOLUME_LOOKBACK = 20
VOLUME_RATIO = 1.5
RSI_BULLISH_MAX, RSI_BULLISH_FROM = 40.0, 35.0
RSI_BEARISH_MIN, RSI_BEARISH_FROM = 60.0, 65.0
EMA_REVERSAL_ATR = 0.5
SIZE_ATR = 0.5
SIZE_PATTERNS = frozenset(
    {
        Pattern20.BULLISH_ENGULFING,
        Pattern20.BEARISH_ENGULFING,
        Pattern20.PIERCING_LINE,
        Pattern20.DARK_CLOUD_COVER,
        Pattern20.MORNING_STAR,
        Pattern20.EVENING_STAR,
    }
)
REGIME_PERCENTILE_MAX = 95.0
NOT_CLOSED = "belum close"

PriorTrend = Literal["up", "down", "flat"]


@dataclass(frozen=True, slots=True)
class Check:
    passed: bool | None  # None: unknown, or not applicable to the pattern
    value: float | str | None
    threshold: str


@dataclass(frozen=True, slots=True)
class IndicatorSet:
    """Indicators of one frame, aligned with its candles (None before their first value)."""

    bars: int
    rsi14: list[float | None]
    macd_hist: list[float | None]
    ema20: list[float | None]
    ema50: list[float | None]
    ema200: list[float | None]
    atr14: list[float | None]
    adx14: list[float | None]
    volume_ratio20: list[float | None]
    taker_buy_ratio: list[float | None]


def indicators_for(frame: CandleFrame) -> IndicatorSet:
    highs, lows, closes = frame.highs(), frame.lows(), frame.closes()
    return IndicatorSet(
        bars=len(frame.rows),
        rsi14=indicators.rsi(closes, 14),
        macd_hist=indicators.macd(closes, 12, 26, 9)[2],
        ema20=indicators.ema(closes, 20),
        ema50=indicators.ema(closes, 50),
        ema200=indicators.ema(closes, 200),
        atr14=indicators.atr(highs, lows, closes, 14),
        adx14=adx(highs, lows, closes, 14),
        volume_ratio20=volume_ratio_series(frame.volumes(), VOLUME_LOOKBACK),
        taker_buy_ratio=taker_buy_ratio(
            [row.taker_buy_quote for row in frame.rows], [row.quote_volume for row in frame.rows]
        ),
    )


@dataclass(frozen=True, slots=True)
class ContextResult:
    checks: dict[str, Check]  # in CHECK_NAMES order
    passed: int  # checks that are True
    known: int  # checks that are not None
    prior_trend: PriorTrend | None
    stable: bool


def evaluate_context(
    hit: Hit20,
    frame: CandleFrame,
    index: int,
    *,
    ind: IndicatorSet,
    levels: LevelSet,
    regime_percentile: float | None,
) -> ContextResult:
    """The nine checks of ``hit`` at ``frame.rows[index]``. ``ind`` holds the frame's indicators, ``levels``
    the levels known at the candle's close, ``regime_percentile`` the ATR% (1h) percentile or None."""
    if not 0 <= index < len(frame.rows) or ind.bars != len(frame.rows):
        raise ValueError("index and indicators must belong to the frame")
    row = frame.rows[index]
    direction = hit.direction
    kind = PATTERN_KIND[hit.pattern]
    atr = ind.atr14[index]
    slope = ema_slope_atr(ind.ema20, ind.atr14, index, TREND_LAG)
    trend = _trend(slope)
    checks = {
        "near_sr": _near_sr(direction, row, levels, atr),
        "prior_trend": _prior_trend(direction, kind, slope, trend),
        "volume": _volume(ind.volume_ratio20[index]),
        "rsi": _rsi(direction, ind.rsi14, index),
        "macd": _macd(direction, ind.macd_hist, index),
        "ema": _ema(direction, kind, row.close, ind.ema20[index], ind.ema50[index], atr),
        "size": _size(hit.pattern, row, atr),
        "mtf": mtf_check(direction, None),
        "regime": _regime(regime_percentile),
    }
    return ContextResult(
        checks=checks,
        passed=sum(1 for check in checks.values() if check.passed is True),
        known=sum(1 for check in checks.values() if check.passed is not None),
        prior_trend=trend,
        stable=index + 1 >= STABLE_CANDLES,
    )


def mtf_check(direction: str, higher: CandleRow | None) -> Check:
    """Check 8 from the confirming higher-timeframe candle, or None while it has not closed."""
    if direction == "neutral":
        return Check(None, None, "n/a for neutral patterns")
    if direction not in ("bullish", "bearish"):
        raise ValueError(f"direction must be bullish, bearish or neutral, not {direction!r}")
    threshold = f"higher-timeframe candle {'close >= open' if direction == 'bullish' else 'close <= open'}"
    if higher is None:
        return Check(None, NOT_CLOSED, threshold)
    change = higher.close - higher.open
    sign = 1.0 if direction == "bullish" else -1.0
    return Check(sign * change >= 0, change, threshold)


def _trend(slope: float | None) -> PriorTrend | None:
    if slope is None:
        return None
    if slope <= -TREND_SLOPE_ATR:
        return "down"
    if slope >= TREND_SLOPE_ATR:
        return "up"
    return "flat"


def _per_atr(distance: float, atr: float) -> float | None:
    return distance / atr if atr > 0 else None


def _either(first: bool | None, second: bool | None) -> bool | None:
    """OR where None means unknown: True if either is True, False only if both are False."""
    if first or second:
        return True
    if first is None or second is None:
        return None
    return False


def _near_sr(direction: str, row: CandleRow, levels: LevelSet, atr: float | None) -> Check:
    support = None if levels.support is None else levels.support.price
    resistance = None if levels.resistance is None else levels.resistance.price
    low_side = f"|low - support| <= {NEAR_SR_ATR} ATR"
    high_side = f"|high - resistance| <= {NEAR_SR_ATR} ATR"
    threshold = {"bullish": low_side, "bearish": high_side}.get(direction, f"{low_side} or {high_side}")
    if atr is None:
        return Check(None, None, threshold)
    band = NEAR_SR_ATR * atr
    below = None if support is None else abs(row.low - support)
    above = None if resistance is None else abs(row.high - resistance)
    if direction == "bullish":
        return Check(None if below is None else below <= band, _distance(below, atr), threshold)
    if direction == "bearish":
        return Check(None if above is None else above <= band, _distance(above, atr), threshold)
    passed = _either(None if below is None else below <= band, None if above is None else above <= band)
    known = [distance for distance in (below, above) if distance is not None]
    return Check(passed, _distance(min(known), atr) if known else None, threshold)


def _distance(distance: float | None, atr: float) -> float | None:
    return None if distance is None else _per_atr(distance, atr)


def _prior_trend(direction: str, kind: str, slope: float | None, trend: PriorTrend | None) -> Check:
    if direction == "neutral":
        return Check(None, slope, "n/a for neutral patterns")
    wanted = "down" if (direction == "bullish") == (kind == "reversal") else "up"
    threshold = (
        f"EMA20 slope over {TREND_LAG} candles / ATR "
        f"{'<= -' if wanted == 'down' else '>= +'}{TREND_SLOPE_ATR} ({wanted})"
    )
    return Check(None if trend is None else trend == wanted, slope, threshold)


def _volume(ratio: float | None) -> Check:
    threshold = f">= {VOLUME_RATIO} x median volume of the {VOLUME_LOOKBACK} previous candles"
    return Check(None if ratio is None else ratio >= VOLUME_RATIO, ratio, threshold)


def _rsi(direction: str, rsi: list[float | None], index: int) -> Check:
    if direction == "neutral":
        return Check(None, None, "n/a for neutral patterns")
    value = rsi[index]
    previous = rsi[index - 1] if index > 0 else None
    if direction == "bullish":
        threshold = f"<= {RSI_BULLISH_MAX:g}, or rising from < {RSI_BULLISH_FROM:g}"
        level = None if value is None else value <= RSI_BULLISH_MAX
        turn = None if value is None or previous is None else previous < RSI_BULLISH_FROM and value > previous
    else:
        threshold = f">= {RSI_BEARISH_MIN:g}, or falling from > {RSI_BEARISH_FROM:g}"
        level = None if value is None else value >= RSI_BEARISH_MIN
        turn = None if value is None or previous is None else previous > RSI_BEARISH_FROM and value < previous
    return Check(_either(level, turn), value, threshold)


def _macd(direction: str, hist: list[float | None], index: int) -> Check:
    if direction == "neutral":
        return Check(None, None, "n/a for neutral patterns")
    value = hist[index]
    previous = hist[index - 1] if index > 0 else None
    rising = direction == "bullish"
    threshold = f"histogram {'rising' if rising else 'falling'}"
    if value is None or previous is None:
        return Check(None, None, threshold)
    change = value - previous
    return Check(change > 0 if rising else change < 0, change, threshold)


def _ema(
    direction: str, kind: str, close: float, ema20: float | None, ema50: float | None, atr: float | None
) -> Check:
    if direction == "neutral":
        return Check(None, None, "n/a for neutral patterns")
    bullish = direction == "bullish"
    if kind == "continuation":
        threshold = "EMA20 > EMA50" if bullish else "EMA20 < EMA50"
        if ema20 is None or ema50 is None:
            return Check(None, None, threshold)
        gap = ema20 - ema50
        return Check(gap > 0 if bullish else gap < 0, None if atr is None else _per_atr(gap, atr), threshold)
    threshold = f"close {'<= EMA50 +' if bullish else '>= EMA50 -'} {EMA_REVERSAL_ATR} ATR"
    if ema50 is None or atr is None:
        return Check(None, None, threshold)
    band = EMA_REVERSAL_ATR * atr
    passed = close <= ema50 + band if bullish else close >= ema50 - band
    return Check(passed, _per_atr(close - ema50, atr), threshold)


def _size(pattern: Pattern20, row: CandleRow, atr: float | None) -> Check:
    if pattern not in SIZE_PATTERNS:
        return Check(None, None, "n/a for this pattern")
    threshold = f"body >= {SIZE_ATR} ATR"
    if atr is None:
        return Check(None, None, threshold)
    body = abs(row.close - row.open)
    return Check(body >= SIZE_ATR * atr, _per_atr(body, atr), threshold)


def _regime(percentile: float | None) -> Check:
    threshold = f"ATR% (1h) percentile over 90 days < {REGIME_PERCENTILE_MAX:g}"
    return Check(None if percentile is None else percentile < REGIME_PERCENTILE_MAX, percentile, threshold)

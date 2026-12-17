"""The 20 candlestick patterns of the TA engine (M5, SPEC §B.4), judged on closed candles.

Sixteen forms come from 14 TA-Lib 0.8.4 functions with their default candle settings. Six functions are the
frozen ones of app/ta/patterns.py (``detect_series(bars, atrs=None)``: CDLDOJI, CDLHAMMER, CDLSHOOTINGSTAR,
CDLENGULFING, CDLMORNINGSTAR, CDLEVENINGSTAR); the other eight are ported here from TA-Lib 0.8.4's
src/ta_func/ta_CDL*.c: CDLSPINNINGTOP, CDLHANGINGMAN, CDLINVERTEDHAMMER, CDLPIERCING, CDLDARKCLOUDCOVER
(penetration 0.5), CDL3WHITESOLDIERS, CDL3BLACKCROWS and CDLRISEFALL3METHODS. The ports repeat TA-Lib's
floating-point operations in the same order, so their results equal TA-Lib's on the same candles, ties
included (tests/unit/test_ta_candles20.py compares all 14 functions with TA-Lib output):

- Averages are TA-Lib's running totals: they start at the series' first candle the function can use and are
  updated by adding the newest value and subtracting the oldest, after the candle is judged (an average never
  includes the candle it judges). ``detect20`` therefore judges ``bars[: index + 1]`` from ``bars[0]``.
- A candle is white when close >= open (TA_CANDLECOLOR); real body, shadows and ranges are TA-Lib's macros.
- TA-Lib 0.8.4 compiles without automatic fused multiply-adds; of the eight functions only CDLPIERCING calls
  fma(), on body * 0.5, which is exact, so a separate multiply and add gives the same result there.

Four patterns are our own (TA-Lib has none): inside bar (high < previous high and low > previous low),
outside bar (high > previous high and low < previous low), tweezer bottom (previous candle bearish, close <
open; this one bullish, close > open; lows at most 0.05 x the mean high-low range of the five candles before
it apart) and tweezer top (mirrored on the highs). A candle with close == open is neither bullish nor bearish
there.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from app.ta import patterns
from app.ta.bars import Bar

Direction = Literal["bullish", "bearish", "neutral"]
Kind = Literal["reversal", "continuation", "neutral"]


class Pattern20(StrEnum):
    DOJI = "doji"
    SPINNING_TOP = "spinning_top"
    HAMMER = "hammer"
    HANGING_MAN = "hanging_man"
    INVERTED_HAMMER = "inverted_hammer"
    SHOOTING_STAR = "shooting_star"
    BULLISH_ENGULFING = "bullish_engulfing"
    BEARISH_ENGULFING = "bearish_engulfing"
    PIERCING_LINE = "piercing_line"
    DARK_CLOUD_COVER = "dark_cloud_cover"
    MORNING_STAR = "morning_star"
    EVENING_STAR = "evening_star"
    THREE_WHITE_SOLDIERS = "three_white_soldiers"
    THREE_BLACK_CROWS = "three_black_crows"
    RISING_THREE_METHODS = "rising_three_methods"
    FALLING_THREE_METHODS = "falling_three_methods"
    INSIDE_BAR = "inside_bar"
    OUTSIDE_BAR = "outside_bar"
    TWEEZER_BOTTOM = "tweezer_bottom"
    TWEEZER_TOP = "tweezer_top"


_P = Pattern20
# (kind, direction, TA-Lib function) per pattern, SPEC §B.4.
_TABLE: dict[Pattern20, tuple[Kind, Direction, str | None]] = {
    _P.DOJI: ("neutral", "neutral", "CDLDOJI"),
    _P.SPINNING_TOP: ("neutral", "neutral", "CDLSPINNINGTOP"),
    _P.HAMMER: ("reversal", "bullish", "CDLHAMMER"),
    _P.HANGING_MAN: ("reversal", "bearish", "CDLHANGINGMAN"),
    _P.INVERTED_HAMMER: ("reversal", "bullish", "CDLINVERTEDHAMMER"),
    _P.SHOOTING_STAR: ("reversal", "bearish", "CDLSHOOTINGSTAR"),
    _P.BULLISH_ENGULFING: ("reversal", "bullish", "CDLENGULFING"),
    _P.BEARISH_ENGULFING: ("reversal", "bearish", "CDLENGULFING"),
    _P.PIERCING_LINE: ("reversal", "bullish", "CDLPIERCING"),
    _P.DARK_CLOUD_COVER: ("reversal", "bearish", "CDLDARKCLOUDCOVER"),
    _P.MORNING_STAR: ("reversal", "bullish", "CDLMORNINGSTAR"),
    _P.EVENING_STAR: ("reversal", "bearish", "CDLEVENINGSTAR"),
    _P.THREE_WHITE_SOLDIERS: ("reversal", "bullish", "CDL3WHITESOLDIERS"),
    _P.THREE_BLACK_CROWS: ("reversal", "bearish", "CDL3BLACKCROWS"),
    _P.RISING_THREE_METHODS: ("continuation", "bullish", "CDLRISEFALL3METHODS"),
    _P.FALLING_THREE_METHODS: ("continuation", "bearish", "CDLRISEFALL3METHODS"),
    _P.INSIDE_BAR: ("neutral", "neutral", None),
    _P.OUTSIDE_BAR: ("neutral", "neutral", None),
    _P.TWEEZER_BOTTOM: ("reversal", "bullish", None),
    _P.TWEEZER_TOP: ("reversal", "bearish", None),
}
PATTERN_KIND: Mapping[Pattern20, Kind] = MappingProxyType({p: row[0] for p, row in _TABLE.items()})
PATTERN_DIRECTION: Mapping[Pattern20, Direction] = MappingProxyType({p: row[1] for p, row in _TABLE.items()})
TALIB_FUNCTION: Mapping[Pattern20, str | None] = MappingProxyType({p: row[2] for p, row in _TABLE.items()})
# The 14 functions in pattern order: the keys of talib_outputs().
TALIB_FUNCTIONS: tuple[str, ...] = tuple(dict.fromkeys(f for f in TALIB_FUNCTION.values() if f is not None))

# TA-Lib's default candle settings (src/ta_common/ta_global.c) used by the eight ports: (average period,
# factor). The average covers the period's candles before the one judged; ShadowLong (period 0, factor 1) is
# the candle's own real body.
_BODY_LONG = (10, 1.0)  # of real bodies
_BODY_SHORT = (10, 1.0)  # of real bodies
_SHADOW_VERY_SHORT = (10, 0.1)  # of high-low ranges
_NEAR = (5, 0.2)  # of high-low ranges
_FAR = (5, 0.6)  # of high-low ranges
DARK_CLOUD_PENETRATION = 0.5  # CDLDARKCLOUDCOVER's default; CDLPIERCING has 0.5 built in

# TA-Lib's lookback per function: the first index with an output.
TALIB_LOOKBACK: Mapping[str, int] = MappingProxyType(
    {
        "CDLDOJI": patterns.MIN_PRIOR_CANDLES[patterns.Pattern.DOJI],
        "CDLSPINNINGTOP": _BODY_SHORT[0],
        "CDLHAMMER": patterns.MIN_PRIOR_CANDLES[patterns.Pattern.HAMMER],
        "CDLHANGINGMAN": max(_BODY_SHORT[0], _SHADOW_VERY_SHORT[0], _NEAR[0]) + 1,
        "CDLINVERTEDHAMMER": max(_BODY_SHORT[0], _SHADOW_VERY_SHORT[0]) + 1,
        "CDLSHOOTINGSTAR": patterns.MIN_PRIOR_CANDLES[patterns.Pattern.SHOOTING_STAR],
        "CDLENGULFING": patterns.MIN_PRIOR_CANDLES[patterns.Pattern.ENGULFING],
        "CDLPIERCING": _BODY_LONG[0] + 1,
        "CDLDARKCLOUDCOVER": _BODY_LONG[0] + 1,
        "CDLMORNINGSTAR": patterns.MIN_PRIOR_CANDLES[patterns.Pattern.MORNING_STAR],
        "CDLEVENINGSTAR": patterns.MIN_PRIOR_CANDLES[patterns.Pattern.EVENING_STAR],
        "CDL3WHITESOLDIERS": max(_SHADOW_VERY_SHORT[0], _BODY_SHORT[0], _FAR[0], _NEAR[0]) + 2,
        "CDL3BLACKCROWS": _SHADOW_VERY_SHORT[0] + 3,
        "CDLRISEFALL3METHODS": max(_BODY_SHORT[0], _BODY_LONG[0]) + 4,
    }
)

# Own patterns.
TWEEZER_TOLERANCE = 0.05  # share of the mean high-low range of the candles before
TWEEZER_RANGE_CANDLES = 5  # candles t-5 ... t-1
OWN_MIN_INDEX: Mapping[Pattern20, int] = MappingProxyType(
    {
        _P.INSIDE_BAR: 1,
        _P.OUTSIDE_BAR: 1,
        _P.TWEEZER_BOTTOM: TWEEZER_RANGE_CANDLES,
        _P.TWEEZER_TOP: TWEEZER_RANGE_CANDLES,
    }
)

_FROZEN = {
    patterns.Pattern.DOJI: "CDLDOJI",
    patterns.Pattern.HAMMER: "CDLHAMMER",
    patterns.Pattern.SHOOTING_STAR: "CDLSHOOTINGSTAR",
    patterns.Pattern.ENGULFING: "CDLENGULFING",
    patterns.Pattern.MORNING_STAR: "CDLMORNINGSTAR",
    patterns.Pattern.EVENING_STAR: "CDLEVENINGSTAR",
}
# Forms that share a function and are told apart by the sign of its output.
_SIGNED = {
    _P.BULLISH_ENGULFING: 1,
    _P.BEARISH_ENGULFING: -1,
    _P.RISING_THREE_METHODS: 1,
    _P.FALLING_THREE_METHODS: -1,
}


@dataclass(frozen=True, slots=True)
class Hit20:
    pattern: Pattern20
    direction: Direction
    index: int  # the candle that completes the pattern
    talib_value: int | None  # TA-Lib's output there (100, -100, engulfing also 80/-80); None for own patterns


def talib_outputs(bars: Sequence[Bar]) -> dict[str, list[int]]:
    """TA-Lib's output of the 14 functions for every candle (0 where it reports nothing), keyed by name."""
    out = {name: [0] * len(bars) for name in TALIB_FUNCTIONS}
    for i, hits in enumerate(patterns.detect_series(bars, atrs=None)):
        for hit in hits:
            out[_FROZEN[hit.name]][i] = _frozen_value(hit, bars)
    k = _Measures.of(bars)
    out["CDLSPINNINGTOP"] = _cdl_spinning_top(k)
    out["CDLHANGINGMAN"] = _cdl_hanging_man(k)
    out["CDLINVERTEDHAMMER"] = _cdl_inverted_hammer(k)
    out["CDLPIERCING"] = _cdl_piercing(k)
    out["CDLDARKCLOUDCOVER"] = _cdl_dark_cloud_cover(k)
    out["CDL3WHITESOLDIERS"] = _cdl_three_white_soldiers(k)
    out["CDL3BLACKCROWS"] = _cdl_three_black_crows(k)
    out["CDLRISEFALL3METHODS"] = _cdl_rise_fall_three_methods(k)
    return out


def detect20_series(bars: Sequence[Bar]) -> list[list[Hit20]]:
    """The hits of every candle, each list in ``Pattern20`` order; element i equals ``detect20(bars, i)``."""
    outputs = talib_outputs(bars)
    series: list[list[Hit20]] = [[] for _ in bars]
    ranges = [bar.high - bar.low for bar in bars]
    for pattern in Pattern20:
        function = TALIB_FUNCTION[pattern]
        if function is None:
            for i in range(OWN_MIN_INDEX[pattern], len(bars)):
                if _own(pattern, bars, ranges, i):
                    series[i].append(Hit20(pattern, PATTERN_DIRECTION[pattern], i, None))
            continue
        sign = _SIGNED.get(pattern)
        for i, value in enumerate(outputs[function]):
            if value and (sign is None or value * sign > 0):
                series[i].append(Hit20(pattern, PATTERN_DIRECTION[pattern], i, value))
    return series


def detect20(bars: Sequence[Bar], index: int) -> list[Hit20]:
    """The hits completed by the candle at ``index``, judged from ``bars[: index + 1]`` only."""
    if not 0 <= index < len(bars):
        raise IndexError(f"index {index} is outside the {len(bars)} candles")
    prefix = bars[: index + 1]
    outputs = talib_outputs(prefix)
    ranges = [bar.high - bar.low for bar in prefix[-TWEEZER_RANGE_CANDLES - 1 :]]
    offset = len(prefix) - len(ranges)
    hits: list[Hit20] = []
    for pattern in Pattern20:
        function = TALIB_FUNCTION[pattern]
        if function is None:
            if index >= OWN_MIN_INDEX[pattern] and _own(pattern, prefix, ranges, index, offset):
                hits.append(Hit20(pattern, PATTERN_DIRECTION[pattern], index, None))
            continue
        value = outputs[function][index]
        sign = _SIGNED.get(pattern)
        if value and (sign is None or value * sign > 0):
            hits.append(Hit20(pattern, PATTERN_DIRECTION[pattern], index, value))
    return hits


def _frozen_value(hit: patterns.PatternHit, bars: Sequence[Bar]) -> int:
    """TA-Lib's output for a hit of the frozen detector, which reports only the direction."""
    if hit.name is patterns.Pattern.DOJI:
        return 100
    sign = 1 if hit.direction == "bullish" else -1
    if hit.name is patterns.Pattern.ENGULFING:
        bar, prev = bars[hit.index], bars[hit.index - 1]
        # TA-Lib's 80: one end of the bodies is equal.
        return sign * (80 if bar.open == prev.close or bar.close == prev.open else 100)
    return sign * 100


def _own(pattern: Pattern20, bars: Sequence[Bar], ranges: Sequence[float], i: int, offset: int = 0) -> bool:
    """Whether own ``pattern`` completes at ``i``; ``ranges[j - offset]`` is the high-low range of candle
    j."""
    bar, prev = bars[i], bars[i - 1]
    if pattern is _P.INSIDE_BAR:
        return bar.high < prev.high and bar.low > prev.low
    if pattern is _P.OUTSIDE_BAR:
        return bar.high > prev.high and bar.low < prev.low
    start = i - TWEEZER_RANGE_CANDLES - offset
    tolerance = TWEEZER_TOLERANCE * (
        sum(ranges[start : start + TWEEZER_RANGE_CANDLES]) / TWEEZER_RANGE_CANDLES
    )
    if pattern is _P.TWEEZER_BOTTOM:
        return prev.close < prev.open and bar.close > bar.open and abs(bar.low - prev.low) <= tolerance
    return prev.close > prev.open and bar.close < bar.open and abs(bar.high - prev.high) <= tolerance


# TA-Lib's functions follow, each returning TA-Lib's output for every candle (computed as in src/ta_func/
# ta_CDL*.c of TA-Lib 0.8.4 for the default candle settings).


@dataclass(frozen=True, slots=True)
class _Measures:
    """Candle measures, computed as TA-Lib's macros do (src/ta_func/ta_utility.h)."""

    opens: list[float]
    highs: list[float]
    lows: list[float]
    closes: list[float]
    bodies: list[float]  # TA_REALBODY: |close - open|
    ranges: list[float]  # TA_HIGHLOWRANGE: high - low
    uppers: list[float]  # TA_UPPERSHADOW: high - max(close, open)
    lowers: list[float]  # TA_LOWERSHADOW: min(close, open) - low
    whites: list[bool]  # TA_CANDLECOLOR == 1: close >= open

    @classmethod
    def of(cls, bars: Sequence[Bar]) -> _Measures:
        return cls(
            opens=[bar.open for bar in bars],
            highs=[bar.high for bar in bars],
            lows=[bar.low for bar in bars],
            closes=[bar.close for bar in bars],
            bodies=[abs(bar.close - bar.open) for bar in bars],
            ranges=[bar.high - bar.low for bar in bars],
            uppers=[bar.high - max(bar.close, bar.open) for bar in bars],
            lowers=[min(bar.close, bar.open) - bar.low for bar in bars],
            whites=[bar.close >= bar.open for bar in bars],
        )


def _total(values: Sequence[float], start: int, stop: int) -> float:
    """TA-Lib's set-up of a running total: values[start:stop] added one by one (sum() rounds differently)."""
    total = 0.0
    for value in values[start:stop]:
        total += value
    return total


def _average(setting: tuple[int, float], total: float) -> float:
    """TA_CANDLEAVERAGE for a setting with a period: factor * (total / period)."""
    period, factor = setting
    return factor * (total / period)


def _plus(price: float, setting: tuple[int, float], total: float) -> float:
    """price + TA_CANDLEAVERAGE, multiplied and added separately as TA-Lib does (no fused multiply-add)."""
    return price + _average(setting, total)


def _minus(price: float, setting: tuple[int, float], total: float) -> float:
    """price - TA_CANDLEAVERAGE, multiplied and subtracted separately as TA-Lib does."""
    return price - _average(setting, total)


def _cdl_spinning_top(k: _Measures) -> list[int]:
    """TA_CDLSPINNINGTOP: a body shorter than the average body, both shadows longer than the body; the sign
    is the candle's colour."""
    b = k.bodies
    out = [0] * len(b)
    start, period = TALIB_LOOKBACK["CDLSPINNINGTOP"], _BODY_SHORT[0]
    if len(out) <= start:
        return out
    total = _total(b, start - period, start)
    for i in range(start, len(out)):
        if k.uppers[i] > b[i] and k.lowers[i] > b[i] and b[i] < _average(_BODY_SHORT, total):
            out[i] = 100 if k.whites[i] else -100
        total += b[i] - b[i - period]
    return out


def _cdl_hanging_man(k: _Measures) -> list[int]:
    """TA_CDLHANGINGMAN: small body, lower shadow longer than the body, very short upper shadow, and the
    whole body at or above the previous high minus 0.2 x the average range of the 5 candles before that."""
    b = k.bodies
    out = [0] * len(b)
    start = TALIB_LOOKBACK["CDLHANGINGMAN"]
    if len(out) <= start:
        return out
    body_period, shadow_period, near_period = _BODY_SHORT[0], _SHADOW_VERY_SHORT[0], _NEAR[0]
    body_total = _total(b, start - body_period, start)
    shadow_total = _total(k.ranges, start - shadow_period, start)
    near_total = _total(k.ranges, start - 1 - near_period, start - 1)  # ends at the previous candle
    for i in range(start, len(out)):
        if (
            b[i] < _average(_BODY_SHORT, body_total)
            and k.lowers[i] > b[i]
            and k.uppers[i] < _average(_SHADOW_VERY_SHORT, shadow_total)
        ):
            near = _minus(k.highs[i - 1], _NEAR, near_total)
            if k.closes[i] >= near and k.opens[i] >= near:
                out[i] = -100
        body_total += b[i] - b[i - body_period]
        shadow_total += k.ranges[i] - k.ranges[i - shadow_period]
        near_total += k.ranges[i - 1] - k.ranges[i - 1 - near_period]
    return out


def _cdl_inverted_hammer(k: _Measures) -> list[int]:
    """TA_CDLINVERTEDHAMMER: small body below the previous body (a gap), upper shadow longer than the body,
    very short lower shadow."""
    b, o, c = k.bodies, k.opens, k.closes
    out = [0] * len(b)
    start = TALIB_LOOKBACK["CDLINVERTEDHAMMER"]
    if len(out) <= start:
        return out
    body_period, shadow_period = _BODY_SHORT[0], _SHADOW_VERY_SHORT[0]
    body_total = _total(b, start - body_period, start)
    shadow_total = _total(k.ranges, start - shadow_period, start)
    for i in range(start, len(out)):
        if (
            o[i] < o[i - 1]
            and o[i] < c[i - 1]
            and c[i] < o[i - 1]
            and c[i] < c[i - 1]
            and b[i] < _average(_BODY_SHORT, body_total)
            and k.uppers[i] > b[i]
            and k.lowers[i] < _average(_SHADOW_VERY_SHORT, shadow_total)
        ):
            out[i] = 100
        body_total += b[i] - b[i - body_period]
        shadow_total += k.ranges[i] - k.ranges[i - shadow_period]
    return out


def _cdl_piercing(k: _Measures) -> list[int]:
    """TA_CDLPIERCING: a long black candle, then a long white one that opens below its low and closes inside
    its body, above the midpoint."""
    b, o, c, white = k.bodies, k.opens, k.closes, k.whites
    out = [0] * len(b)
    start, period = TALIB_LOOKBACK["CDLPIERCING"], _BODY_LONG[0]
    if len(out) <= start:
        return out
    first_total = _total(b, start - 1 - period, start - 1)  # ends before the first candle
    second_total = _total(b, start - period, start)  # ends before the second
    for i in range(start, len(out)):
        if (
            not white[i - 1]
            and white[i]
            and o[i] < k.lows[i - 1]
            and b[i - 1] > _average(_BODY_LONG, first_total)
            and b[i] > _average(_BODY_LONG, second_total)
            and c[i] < o[i - 1]
            and c[i] > c[i - 1] + b[i - 1] * 0.5  # TA-Lib: fma(body, 0.5, close), the same value
        ):
            out[i] = 100
        first_total += b[i - 1] - b[i - 1 - period]
        second_total += b[i] - b[i - period]
    return out


def _cdl_dark_cloud_cover(k: _Measures) -> list[int]:
    """TA_CDLDARKCLOUDCOVER: a long white candle, then a black one that opens above its high and closes
    inside its body, below the midpoint (penetration 0.5)."""
    b, o, c, white = k.bodies, k.opens, k.closes, k.whites
    out = [0] * len(b)
    start, period = TALIB_LOOKBACK["CDLDARKCLOUDCOVER"], _BODY_LONG[0]
    if len(out) <= start:
        return out
    total = _total(b, start - 1 - period, start - 1)  # ends before the first candle
    for i in range(start, len(out)):
        if (
            white[i - 1]
            and not white[i]
            and o[i] > k.highs[i - 1]
            and b[i - 1] > _average(_BODY_LONG, total)
            and c[i] > o[i - 1]
            and c[i] < c[i - 1] - b[i - 1] * DARK_CLOUD_PENETRATION
        ):
            out[i] = -100
        total += b[i - 1] - b[i - 1 - period]
    return out


def _cdl_three_white_soldiers(k: _Measures) -> list[int]:
    """TA_CDL3WHITESOLDIERS: three white candles with higher closes and very short upper shadows, each opening
    above the previous open and at most "near" above the previous close, none "far" shorter than the one
    before, the last not short."""
    b, o, c, r, up = k.bodies, k.opens, k.closes, k.ranges, k.uppers
    out = [0] * len(b)
    start = TALIB_LOOKBACK["CDL3WHITESOLDIERS"]
    if len(out) <= start:
        return out
    shadow_period, near_period, far_period, body_period = (
        _SHADOW_VERY_SHORT[0],
        _NEAR[0],
        _FAR[0],
        _BODY_SHORT[0],
    )
    # Index 2, 1, 0: the totals that judge candle i - 2, i - 1 and i.
    shadow2 = _total(r, start - shadow_period - 2, start - 2)
    shadow1 = _total(r, start - shadow_period - 1, start - 1)
    shadow0 = _total(r, start - shadow_period, start)
    near2 = _total(r, start - near_period - 2, start - 2)
    near1 = _total(r, start - near_period - 1, start - 1)
    far2 = _total(r, start - far_period - 2, start - 2)
    far1 = _total(r, start - far_period - 1, start - 1)
    body_total = _total(b, start - body_period, start)
    white = k.whites
    for i in range(start, len(out)):
        if (
            white[i - 2]
            and white[i - 1]
            and white[i]
            and up[i - 2] < _average(_SHADOW_VERY_SHORT, shadow2)
            and up[i - 1] < _average(_SHADOW_VERY_SHORT, shadow1)
            and up[i] < _average(_SHADOW_VERY_SHORT, shadow0)
            and c[i] > c[i - 1]
            and c[i - 1] > c[i - 2]
            and o[i - 1] > o[i - 2]
            and o[i - 1] <= _plus(c[i - 2], _NEAR, near2)
            and o[i] > o[i - 1]
            and o[i] <= _plus(c[i - 1], _NEAR, near1)
            and b[i - 1] > _minus(b[i - 2], _FAR, far2)
            and b[i] > _minus(b[i - 1], _FAR, far1)
            and b[i] > _average(_BODY_SHORT, body_total)
        ):
            out[i] = 100
        shadow2 += r[i - 2] - r[i - 2 - shadow_period]
        shadow1 += r[i - 1] - r[i - 1 - shadow_period]
        shadow0 += r[i] - r[i - shadow_period]
        far2 += r[i - 2] - r[i - 2 - far_period]
        far1 += r[i - 1] - r[i - 1 - far_period]
        near2 += r[i - 2] - r[i - 2 - near_period]
        near1 += r[i - 1] - r[i - 1 - near_period]
        body_total += b[i] - b[i - body_period]
    return out


def _cdl_three_black_crows(k: _Measures) -> list[int]:
    """TA_CDL3BLACKCROWS: a white candle, then three black candles with lower closes and very short lower
    shadows, each opening inside the previous body, the first closing below the white candle's high."""
    o, c, r, low = k.opens, k.closes, k.ranges, k.lowers
    out = [0] * len(o)
    start, period = TALIB_LOOKBACK["CDL3BLACKCROWS"], _SHADOW_VERY_SHORT[0]
    if len(out) <= start:
        return out
    total2 = _total(r, start - period - 2, start - 2)
    total1 = _total(r, start - period - 1, start - 1)
    total0 = _total(r, start - period, start)
    white = k.whites
    for i in range(start, len(out)):
        if (
            white[i - 3]
            and not white[i - 2]
            and not white[i - 1]
            and not white[i]
            and o[i - 1] < o[i - 2]
            and o[i - 1] > c[i - 2]
            and o[i] < o[i - 1]
            and o[i] > c[i - 1]
            and k.highs[i - 3] > c[i - 2]
            and c[i - 2] > c[i - 1]
            and c[i - 1] > c[i]
            and low[i - 2] < _average(_SHADOW_VERY_SHORT, total2)
            and low[i - 1] < _average(_SHADOW_VERY_SHORT, total1)
            and low[i] < _average(_SHADOW_VERY_SHORT, total0)
        ):
            out[i] = -100
        total2 += r[i - 2] - r[i - 2 - period]
        total1 += r[i - 1] - r[i - 1 - period]
        total0 += r[i] - r[i - period]
    return out


def _cdl_rise_fall_three_methods(k: _Measures) -> list[int]:
    """TA_CDLRISEFALL3METHODS: a long candle, three short ones of the other colour that move against it
    within its range, then a long candle of the first colour that opens beyond the last short close and
    closes beyond the first close. +100 rising (white first), -100 falling."""
    b, o, c, h, low, white = k.bodies, k.opens, k.closes, k.highs, k.lows, k.whites
    out = [0] * len(b)
    start = TALIB_LOOKBACK["CDLRISEFALL3METHODS"]
    if len(out) <= start:
        return out
    short_period, long_period = _BODY_SHORT[0], _BODY_LONG[0]
    short3 = _total(b, start - short_period - 3, start - 3)
    short2 = _total(b, start - short_period - 2, start - 2)
    short1 = _total(b, start - short_period - 1, start - 1)
    long4 = _total(b, start - long_period - 4, start - 4)
    long0 = _total(b, start - long_period, start)
    for i in range(start, len(out)):
        up = white[i - 4]
        if (
            up != white[i - 3]
            and white[i - 3] == white[i - 2] == white[i - 1]
            and white[i - 1] != white[i]
            and all(
                min(o[j], c[j]) < h[i - 4] and max(o[j], c[j]) > low[i - 4] for j in (i - 3, i - 2, i - 1)
            )
            and (
                c[i - 2] < c[i - 3] and c[i - 1] < c[i - 2] and o[i] > c[i - 1] and c[i] > c[i - 4]
                if up
                else c[i - 3] < c[i - 2] and c[i - 2] < c[i - 1] and c[i - 1] > o[i] and c[i - 4] > c[i]
            )
            and b[i - 4] > _average(_BODY_LONG, long4)
            and b[i - 3] < _average(_BODY_SHORT, short3)
            and b[i - 2] < _average(_BODY_SHORT, short2)
            and b[i - 1] < _average(_BODY_SHORT, short1)
            and b[i] > _average(_BODY_LONG, long0)
        ):
            out[i] = 100 if up else -100
        long4 += b[i - 4] - b[i - 4 - long_period]
        short3 += b[i - 3] - b[i - 3 - short_period]
        short2 += b[i - 2] - b[i - 2 - short_period]
        short1 += b[i - 1] - b[i - 1 - short_period]
        long0 += b[i] - b[i - long_period]
    return out

"""Candlestick patterns on closed candles, with the context checks of docs/paper-trading/BLUEPRINT.md §7.

Six patterns use TA-Lib 0.8.4's definitions with its default candle settings: doji (CDLDOJI), hammer
(CDLHAMMER), shooting star (CDLSHOOTINGSTAR), engulfing (CDLENGULFING), morning star and evening star
(CDLMORNINGSTAR, CDLEVENINGSTAR, penetration 0.3). The code repeats TA-Lib's floating-point operations in
the same order, so the results are identical to TA-Lib's on the same candles, ties included
(tests/unit/test_ta_patterns.py compares them with TA-Lib output). Two details matter for that:

- TA-Lib averages candle sizes with running totals that start at the beginning of the series and are
  updated by adding the newest value and subtracting the oldest. With ordinary candles (ranges small next to
  the price) the totals are exact. With ranges near the price, as in a crash, their rounding can decide a
  result, which then depends on where the series starts. ``detect`` starts at ``bars[0]``, as TA-Lib does,
  so the same candles always give the same result.
- CDLMORNINGSTAR compares with a fused multiply-add, CDLEVENINGSTAR with a separate multiply and add; at an
  exact 30% close the two can round to different sides.

TA-Lib's own conventions apply: a candle is white when close >= open, averages leave out the candle being
judged, and engulfing with one equal end of the bodies (TA-Lib's +-80) is reported like a full one.

Pin bar is our own definition, as TA-Lib has none: range = high - low > 0, body <= 1/3 of the range, one wick
>= 2/3 of the range (lower wick: bullish, upper wick: bearish) and range >= the ATR passed in. A wick of 2/3
leaves at most 1/3 for the body, so the body rule only restates BLUEPRINT §7.

Patterns are observations: risk_overlay_v1 does not use them (BLUEPRINT §7).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Literal, TypedDict

from app.market.timeframes import Timeframe
from app.ta.bars import Bar

Direction = Literal["bullish", "bearish", "neutral"]


class Pattern(StrEnum):
    DOJI = "doji"
    HAMMER = "hammer"
    SHOOTING_STAR = "shooting_star"
    ENGULFING = "engulfing"
    MORNING_STAR = "morning_star"
    EVENING_STAR = "evening_star"
    PIN_BAR = "pin_bar"


@dataclass(frozen=True, slots=True)
class PatternHit:
    name: Pattern
    direction: Direction
    index: int  # position of the candle that completes the pattern


# TA-Lib's default candle settings (src/ta_common/ta_global.c) used here: (average period, factor). The
# average covers the period's candles before the one judged. ShadowLong has period 0 and factor 1: the
# candle's own real body.
_BODY_LONG = (10, 1.0)  # of real bodies
_BODY_SHORT = (10, 1.0)  # of real bodies
_BODY_DOJI = (10, 0.1)  # of high-low ranges
_SHADOW_VERY_SHORT = (10, 0.1)  # of high-low ranges
_NEAR = (5, 0.2)  # of high-low ranges

STAR_PENETRATION = 0.3  # the third candle closes more than 30% into the first candle's body

# Earlier candles each pattern needs: TA-Lib's lookback, the first index at which TA-Lib can report it (the
# averaging period plus the other candles of the pattern). detect() reports nothing before it. A pin bar
# needs none: the ATR passed in carries the history.
MIN_PRIOR_CANDLES: dict[Pattern, int] = {
    Pattern.DOJI: _BODY_DOJI[0],
    Pattern.HAMMER: max(_BODY_SHORT[0], _SHADOW_VERY_SHORT[0], _NEAR[0]) + 1,
    Pattern.SHOOTING_STAR: max(_BODY_SHORT[0], _SHADOW_VERY_SHORT[0]) + 1,
    Pattern.ENGULFING: 2,
    Pattern.MORNING_STAR: max(_BODY_SHORT[0], _BODY_LONG[0]) + 2,
    Pattern.EVENING_STAR: max(_BODY_SHORT[0], _BODY_LONG[0]) + 2,
    Pattern.PIN_BAR: 0,
}

PIN_BAR_MAX_BODY = 1 / 3  # share of the range
PIN_BAR_MIN_WICK = 2 / 3  # share of the range
PIN_BAR_MIN_RANGE_ATR = 1.0  # range in ATRs

# Context checks (BLUEPRINT §7).
TREND_POSITION_ATR = 0.5  # in_trend_position: within 0.5 x ATR above support or below resistance
VOLUME_CONFIRMATION_RATIO = 1.2  # volume_confirmed: volume / median volume of the 20 previous candles
NEAR_LEVEL_ATR = 0.5  # near_level: within 0.5 x ATR of the level
WEAK_TIMEFRAMES = frozenset({Timeframe.M5, Timeframe.M15})  # timeframe_ok is False on these
MIN_RANGE_ATR = 0.5  # volatility_ok: high - low at least 0.5 x ATR
TRENDS = ("up", "down", "neutral")  # trend status of BLUEPRINT §6


def detect(bars: Sequence[Bar], index: int, *, atr: float | None) -> list[PatternHit]:
    """Patterns completed by the candle at ``index``, judged from ``bars[: index + 1]`` only.

    ``atr`` is the ATR of the same timeframe known at that candle's close; without it there is no pin bar.
    Hits follow the order of ``Pattern``.
    """
    if not 0 <= index < len(bars):
        raise IndexError(f"index {index} is outside the {len(bars)} candles")
    signals = _talib_signals(bars[: index + 1])
    return _hits(signals, bars[index], atr, index)


def detect_series(bars: Sequence[Bar], *, atrs: Sequence[float | None] | None) -> list[list[PatternHit]]:
    """``detect`` for every candle in one pass: element i equals ``detect(bars, i, atr=atrs[i])``.

    ``atrs`` has one value per candle, or is None for no pin bars.
    """
    if atrs is not None and len(atrs) != len(bars):
        raise ValueError(f"{len(atrs)} ATR values for {len(bars)} candles")
    signals = _talib_signals(bars)
    return [_hits(signals, bar, None if atrs is None else atrs[i], i) for i, bar in enumerate(bars)]


class ContextChecks(TypedDict):
    in_trend_position: bool | None
    volume_confirmed: bool | None
    near_level: bool | None
    timeframe_ok: bool | None
    volatility_ok: bool | None


def context_checks(
    hit: PatternHit,
    *,
    bar: Bar,
    trend: str | None,
    volume_ratio: float | None,
    support: float | None,
    resistance: float | None,
    atr: float | None,
    timeframe: str,
) -> ContextChecks:
    """The five context checks for a pattern completed by ``bar``: True, False or None (input missing).

    - in_trend_position: a bullish pattern after a "down" trend, or within 0.5 x ATR above support: the
      candle closed at or above support with its low at most 0.5 x ATR above it (a wick through support
      counts). Bearish: after an "up" trend, or closed at or below resistance with its high at most
      0.5 x ATR below it. Neutral (doji): None. One branch being True is enough; False needs both known.
    - volume_confirmed: volume_ratio >= 1.2.
    - near_level: the candle's high-low range comes within 0.5 x ATR of support (bullish), resistance
      (bearish) or either (neutral).
    - timeframe_ok: False on 5m and 15m, True on other timeframes.
    - volatility_ok: high - low >= 0.5 x ATR.

    ``trend`` is the trend status of the pattern's timeframe ("up", "down" or "neutral"); ``volume_ratio``,
    ``support``, ``resistance`` and ``atr`` are for the same timeframe, known at the candle's close.
    """
    if trend is not None and trend not in TRENDS:
        raise ValueError(f"trend must be one of {TRENDS} or None, not {trend!r}")
    frame = Timeframe(timeframe)
    return ContextChecks(
        in_trend_position=_in_trend_position(hit.direction, bar, trend, support, resistance, atr),
        volume_confirmed=None if volume_ratio is None else volume_ratio >= VOLUME_CONFIRMATION_RATIO,
        near_level=_near_level(hit.direction, bar, support, resistance, atr),
        timeframe_ok=frame not in WEAK_TIMEFRAMES,
        volatility_ok=None if atr is None else bar.high - bar.low >= MIN_RANGE_ATR * atr,
    )


def passed_count(checks: ContextChecks) -> int:
    """How many checks are True; False and None do not count."""
    return sum(1 for value in checks.values() if value is True)


def _in_trend_position(
    direction: Direction,
    bar: Bar,
    trend: str | None,
    support: float | None,
    resistance: float | None,
    atr: float | None,
) -> bool | None:
    if direction == "neutral":
        return None
    at_level: bool | None = None
    if direction == "bullish":
        if support is not None and atr is not None:
            at_level = bar.close >= support and bar.low <= support + TREND_POSITION_ATR * atr
        return _either(None if trend is None else trend == "down", at_level)
    if resistance is not None and atr is not None:
        at_level = bar.close <= resistance and bar.high >= resistance - TREND_POSITION_ATR * atr
    return _either(None if trend is None else trend == "up", at_level)


def _near_level(
    direction: Direction, bar: Bar, support: float | None, resistance: float | None, atr: float | None
) -> bool | None:
    if direction == "bullish":
        return _reaches(bar, support, atr)
    if direction == "bearish":
        return _reaches(bar, resistance, atr)
    return _either(_reaches(bar, support, atr), _reaches(bar, resistance, atr))


def _reaches(bar: Bar, level: float | None, atr: float | None) -> bool | None:
    """Whether the candle's high-low range overlaps level +- NEAR_LEVEL_ATR x ATR."""
    if level is None or atr is None:
        return None
    band = NEAR_LEVEL_ATR * atr
    return bar.low <= level + band and bar.high >= level - band


def _either(first: bool | None, second: bool | None) -> bool | None:
    """OR where None means unknown: True if either is True, False only if both are False."""
    if first or second:
        return True
    if first is None or second is None:
        return None
    return False


def _pin_bar(bar: Bar, atr: float | None) -> Direction | None:
    if atr is None:
        return None
    size = bar.high - bar.low
    if not size > 0 or size < PIN_BAR_MIN_RANGE_ATR * atr:
        return None
    if abs(bar.close - bar.open) > PIN_BAR_MAX_BODY * size:
        return None
    if min(bar.open, bar.close) - bar.low >= PIN_BAR_MIN_WICK * size:
        return "bullish"
    if bar.high - max(bar.open, bar.close) >= PIN_BAR_MIN_WICK * size:
        return "bearish"
    return None


def _hits(signals: dict[Pattern, list[int]], bar: Bar, atr: float | None, index: int) -> list[PatternHit]:
    hits: list[PatternHit] = []
    for pattern, values in signals.items():
        value = values[index]
        if value:
            direction: Direction = "bullish" if value > 0 else "bearish"
            hits.append(PatternHit(pattern, "neutral" if pattern is Pattern.DOJI else direction, index))
    pin = _pin_bar(bar, atr)
    if pin is not None:
        hits.append(PatternHit(Pattern.PIN_BAR, pin, index))
    return hits


# TA-Lib's functions follow. Each returns TA-Lib's output for every candle (100 / -100, engulfing also 80 /
# -80, 0 for none), computed as in src/ta_func/ta_CDL*.c of TA-Lib 0.8.4 for the default settings.


@dataclass(frozen=True, slots=True)
class _Candles:
    """Candle measures, computed as TA-Lib's macros do (src/ta_func/ta_utility.h)."""

    opens: list[float]
    closes: list[float]
    lows: list[float]
    bodies: list[float]  # TA_REALBODY: |close - open|
    ranges: list[float]  # TA_HIGHLOWRANGE: high - low
    uppers: list[float]  # TA_UPPERSHADOW: high - max(close, open)
    lowers: list[float]  # TA_LOWERSHADOW: min(close, open) - low
    whites: list[bool]  # TA_CANDLECOLOR == 1: close >= open

    @classmethod
    def of(cls, bars: Sequence[Bar]) -> _Candles:
        return cls(
            opens=[bar.open for bar in bars],
            closes=[bar.close for bar in bars],
            lows=[bar.low for bar in bars],
            bodies=[abs(bar.close - bar.open) for bar in bars],
            ranges=[bar.high - bar.low for bar in bars],
            uppers=[bar.high - max(bar.close, bar.open) for bar in bars],
            lowers=[min(bar.close, bar.open) - bar.low for bar in bars],
            whites=[bar.close >= bar.open for bar in bars],
        )


def _talib_signals(bars: Sequence[Bar]) -> dict[Pattern, list[int]]:
    candles = _Candles.of(bars)
    return {
        Pattern.DOJI: _cdl_doji(candles),
        Pattern.HAMMER: _cdl_hammer(candles),
        Pattern.SHOOTING_STAR: _cdl_shooting_star(candles),
        Pattern.ENGULFING: _cdl_engulfing(candles),
        Pattern.MORNING_STAR: _cdl_star(candles, bullish=True),
        Pattern.EVENING_STAR: _cdl_star(candles, bullish=False),
    }


def _total(values: list[float], start: int, stop: int) -> float:
    """TA-Lib's set-up of a running total: values[start:stop] added one by one. sum() rounds differently."""
    total = 0.0
    for value in values[start:stop]:
        total += value
    return total


def _average(setting: tuple[int, float], total: float) -> float:
    """TA_CANDLEAVERAGE for a setting with a period: factor * (total / period)."""
    period, factor = setting
    return factor * (total / period)


def _fma(a: float, b: float, c: float) -> float:
    """a * b + c with one rounding, as C's fma() (math.fma needs Python 3.13)."""
    return float(Fraction(a) * Fraction(b) + Fraction(c))


def _cdl_doji(k: _Candles) -> list[int]:
    """TA_CDLDOJI: real body <= 0.1 x the average high-low range."""
    out = [0] * len(k.bodies)
    start, period = MIN_PRIOR_CANDLES[Pattern.DOJI], _BODY_DOJI[0]
    if len(out) <= start:
        return out
    total = _total(k.ranges, start - period, start)
    for i in range(start, len(out)):
        if k.bodies[i] <= _average(_BODY_DOJI, total):
            out[i] = 100
        total += k.ranges[i] - k.ranges[i - period]
    return out


def _cdl_hammer(k: _Candles) -> list[int]:
    """TA_CDLHAMMER: small body, lower shadow longer than the body, very short upper shadow, and the body
    (its close or its open) at most 0.2 x the average range above the previous candle's low."""
    out = [0] * len(k.bodies)
    start = MIN_PRIOR_CANDLES[Pattern.HAMMER]
    if len(out) <= start:
        return out
    body_period, shadow_period, near_period = _BODY_SHORT[0], _SHADOW_VERY_SHORT[0], _NEAR[0]
    body_total = _total(k.bodies, start - body_period, start)
    shadow_total = _total(k.ranges, start - shadow_period, start)
    near_total = _total(k.ranges, start - 1 - near_period, start - 1)  # ends at the previous candle
    for i in range(start, len(out)):
        near = k.lows[i - 1] + _average(_NEAR, near_total)
        if (
            k.bodies[i] < _average(_BODY_SHORT, body_total)
            and k.lowers[i] > k.bodies[i]
            and k.uppers[i] < _average(_SHADOW_VERY_SHORT, shadow_total)
            and (k.closes[i] <= near or k.opens[i] <= near)
        ):
            out[i] = 100
        body_total += k.bodies[i] - k.bodies[i - body_period]
        shadow_total += k.ranges[i] - k.ranges[i - shadow_period]
        near_total += k.ranges[i - 1] - k.ranges[i - 1 - near_period]
    return out


def _cdl_shooting_star(k: _Candles) -> list[int]:
    """TA_CDLSHOOTINGSTAR: small body above the previous body, upper shadow longer than the body, very short
    lower shadow."""
    out = [0] * len(k.bodies)
    start = MIN_PRIOR_CANDLES[Pattern.SHOOTING_STAR]
    if len(out) <= start:
        return out
    body_period, shadow_period = _BODY_SHORT[0], _SHADOW_VERY_SHORT[0]
    body_total = _total(k.bodies, start - body_period, start)
    shadow_total = _total(k.ranges, start - shadow_period, start)
    o, c = k.opens, k.closes
    for i in range(start, len(out)):
        if (
            o[i] > o[i - 1]
            and o[i] > c[i - 1]
            and c[i] > o[i - 1]
            and c[i] > c[i - 1]
            and k.bodies[i] < _average(_BODY_SHORT, body_total)
            and k.uppers[i] > k.bodies[i]
            and k.lowers[i] < _average(_SHADOW_VERY_SHORT, shadow_total)
        ):
            out[i] = -100
        body_total += k.bodies[i] - k.bodies[i - body_period]
        shadow_total += k.ranges[i] - k.ranges[i - shadow_period]
    return out


def _cdl_engulfing(k: _Candles) -> list[int]:
    """TA_CDLENGULFING: a body of the other colour that covers the previous body; 80 when one end is equal."""
    out = [0] * len(k.bodies)
    o, c, white = k.opens, k.closes, k.whites
    for i in range(MIN_PRIOR_CANDLES[Pattern.ENGULFING], len(out)):
        if white[i] and not white[i - 1]:
            hit = (c[i] >= o[i - 1] and o[i] < c[i - 1]) or (c[i] > o[i - 1] and o[i] <= c[i - 1])
        elif not white[i] and white[i - 1]:
            hit = (o[i] >= c[i - 1] and c[i] < o[i - 1]) or (o[i] > c[i - 1] and c[i] <= o[i - 1])
        else:
            hit = False
        if hit:
            strength = 100 if o[i] != c[i - 1] and c[i] != o[i - 1] else 80
            out[i] = strength if white[i] else -strength
    return out


def _cdl_star(k: _Candles, *, bullish: bool) -> list[int]:
    """TA_CDLMORNINGSTAR (bullish) and TA_CDLEVENINGSTAR: a long body, a short body gapping away from it, and
    a body of the other colour, longer than short, closing more than 30% into the first body."""
    out = [0] * len(k.bodies)
    start = MIN_PRIOR_CANDLES[Pattern.MORNING_STAR if bullish else Pattern.EVENING_STAR]
    if len(out) <= start:
        return out
    long_period, short_period = _BODY_LONG[0], _BODY_SHORT[0]
    b, o, c, white = k.bodies, k.opens, k.closes, k.whites
    long_total = _total(b, start - 2 - long_period, start - 2)  # ends before the first candle
    short_total = _total(b, start - 1 - short_period, start - 1)  # ends before the star
    third_total = _total(b, start - short_period, start)  # ends before the third candle
    for i in range(start, len(out)):
        if bullish:
            shape = (
                not white[i - 2]
                and white[i]
                and o[i - 1] < o[i - 2]
                and o[i - 1] < c[i - 2]
                and c[i - 1] < o[i - 2]
                and c[i - 1] < c[i - 2]
            )
        else:
            shape = (
                white[i - 2]
                and not white[i]
                and o[i - 1] > o[i - 2]
                and o[i - 1] > c[i - 2]
                and c[i - 1] > o[i - 2]
                and c[i - 1] > c[i - 2]
            )
        if (
            shape
            and b[i - 2] > _average(_BODY_LONG, long_total)
            and b[i - 1] <= _average(_BODY_SHORT, short_total)
            and b[i] > _average(_BODY_SHORT, third_total)
            and (
                c[i] > _fma(b[i - 2], STAR_PENETRATION, c[i - 2])
                if bullish
                else c[i] < c[i - 2] - b[i - 2] * STAR_PENETRATION
            )
        ):
            out[i] = 100 if bullish else -100
        long_total += b[i - 2] - b[i - 2 - long_period]
        short_total += b[i - 1] - b[i - 1 - short_period]
        third_total += b[i] - b[i - short_period]
    return out

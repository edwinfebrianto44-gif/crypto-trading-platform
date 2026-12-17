"""Multi-timeframe support and resistance as known at a given time (SPEC §B.4 "Support/resistance").

Points come from two places:

- swing highs and lows (5-candle fractals, app.ta.structure.swings with 2 candles on each side) of the 15m, 1h
  and 4h candles closed at ``as_of_ms``, so every swing is confirmed: its two right-hand candles have closed;
- the classic pivots of the previous UTC day from its 1d candle (P, R1, S1, R2, S2), one touch each.

Points closer than 0.25 x ATR14(1h) merge into one level. Sorted by price, a point joins the level being
built when it is closer than that to the level's mean so far, otherwise it starts a new level. A level's
price is the mean of its points, ``touches`` the number of points, ``strength`` the sum of
0.5^(age_days / 30) over them (half-life 30 days, SPEC E2-12; age up to ``as_of_ms`` from a swing candle's
open time or the pivots' day end), ``sources`` where its points came from. Levels below the price are
support, above it resistance, whatever kind of swing they came from; a level exactly at the price is
neither (as in app.ta.structure.nearest_levels). Without an ATR14(1h) nothing merges.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from app.market.timeframes import DAY_MS, Timeframe, floor_open_time
from app.ta import indicators, structure
from app.ta.frame import CandleFrame, CandleRow

LEVEL_TIMEFRAMES = (Timeframe.M15, Timeframe.H1, Timeframe.H4)
SWING_SIDE = 2  # candles on each side of a fractal
MERGE_ATR = 0.25  # points closer than this x ATR14(1h) merge
HALF_LIFE_DAYS = 30.0
ATR_PERIOD = 14

LevelKind = Literal["support", "resistance"]


@dataclass(frozen=True, slots=True)
class Level:
    price: float
    kind: LevelKind
    touches: int
    strength: float
    sources: tuple[str, ...]  # "swing_15m", "swing_1h", "swing_4h", "pivot_p", "pivot_r1", ...; sorted
    last_touch_ms: int


@dataclass(frozen=True, slots=True)
class LevelSet:
    price: float
    atr_1h: float | None
    support: Level | None  # the nearest below the price
    support2: Level | None
    resistance: Level | None  # the nearest above the price
    resistance2: Level | None
    support_atr: float | None  # (price - support) / ATR14(1h)
    resistance_atr: float | None  # (resistance - price) / ATR14(1h)
    levels: tuple[Level, ...]  # every level with at least min_touches touches, by price


def classic_pivots(high: float, low: float, close: float) -> dict[str, float]:
    """Classic floor pivots of one candle: P = (H + L + C) / 3, R1 = 2P - L, S1 = 2P - H, R2 = P + (H - L),
    S2 = P - (H - L)."""
    pivot = (high + low + close) / 3
    return {
        "P": pivot,
        "R1": 2 * pivot - low,
        "S1": 2 * pivot - high,
        "R2": pivot + (high - low),
        "S2": pivot - (high - low),
    }


@dataclass(frozen=True, slots=True)
class _Point:
    price: float
    time_ms: int
    source: str


def level_set(
    frames: Mapping[Timeframe, CandleFrame], *, as_of_ms: int, price: float, min_touches: int = 1
) -> LevelSet:
    """Levels from the candles in ``frames`` closed at ``as_of_ms``; timeframes missing from ``frames`` give
    no points (no 1d frame: no pivots; no 1h frame: no ATR, so no merging and no distances)."""
    if min_touches < 1:
        raise ValueError("min_touches must be at least 1")
    points = _swing_points(frames, as_of_ms) + _pivot_points(frames.get(Timeframe.D1), as_of_ms)
    atr_1h = _last_atr(frames.get(Timeframe.H1), as_of_ms)
    merge = MERGE_ATR * atr_1h if atr_1h is not None else 0.0
    levels = tuple(level for level in _merge(points, merge, as_of_ms, price) if level.touches >= min_touches)
    below = [level for level in levels if level.kind == "support"][::-1]  # nearest first
    above = [level for level in levels if level.kind == "resistance"]
    support = below[0] if below else None
    resistance = above[0] if above else None
    usable_atr = atr_1h if atr_1h is not None and atr_1h > 0 else None
    return LevelSet(
        price=price,
        atr_1h=atr_1h,
        support=support,
        support2=below[1] if len(below) > 1 else None,
        resistance=resistance,
        resistance2=above[1] if len(above) > 1 else None,
        support_atr=None if support is None or usable_atr is None else (price - support.price) / usable_atr,
        resistance_atr=(
            None if resistance is None or usable_atr is None else (resistance.price - price) / usable_atr
        ),
        levels=levels,
    )


def _swing_points(frames: Mapping[Timeframe, CandleFrame], as_of_ms: int) -> list[_Point]:
    points: list[_Point] = []
    for timeframe in LEVEL_TIMEFRAMES:
        frame = frames.get(timeframe)
        if frame is None:
            continue
        known = frame.closed_by(as_of_ms)
        source = f"swing_{timeframe.value}"
        for swing in structure.swings(known.highs(), known.lows(), SWING_SIDE, SWING_SIDE):
            points.append(_Point(swing.price, known.rows[swing.index].open_time, source))
    return points


def _pivot_points(frame: CandleFrame | None, as_of_ms: int) -> list[_Point]:
    day = previous_day(frame, as_of_ms)
    if day is None:
        return []
    day_end = day.open_time + DAY_MS
    return [
        _Point(value, day_end, f"pivot_{name.lower()}")
        for name, value in classic_pivots(day.high, day.low, day.close).items()
    ]


def previous_day(frame: CandleFrame | None, as_of_ms: int) -> CandleRow | None:
    """The 1d candle of the UTC day before the one containing ``as_of_ms`` (closed by then), if present."""
    if frame is None:
        return None
    if frame.timeframe is not Timeframe.D1:
        raise ValueError(f"pivots need a 1d frame, not {frame.timeframe.value}")
    index = frame.index_of(floor_open_time(as_of_ms, Timeframe.D1) - DAY_MS)
    return None if index is None else frame.rows[index]


def _last_atr(frame: CandleFrame | None, as_of_ms: int) -> float | None:
    """ATR14 of the newest candle of ``frame`` closed at ``as_of_ms``."""
    if frame is None:
        return None
    known = frame.closed_by(as_of_ms)
    if not known.rows:
        return None
    return indicators.atr(known.highs(), known.lows(), known.closes(), ATR_PERIOD)[-1]


def _merge(points: list[_Point], merge: float, as_of_ms: int, price: float) -> list[Level]:
    levels: list[Level] = []
    cluster: list[_Point] = []
    for point in sorted(points, key=lambda p: (p.price, p.time_ms, p.source)):
        if cluster and abs(point.price - _mean(cluster)) < merge:
            cluster.append(point)
            continue
        if cluster:
            levels.extend(_level(cluster, as_of_ms, price))
        cluster = [point]
    if cluster:
        levels.extend(_level(cluster, as_of_ms, price))
    return levels


def _mean(points: list[_Point]) -> float:
    return math.fsum(point.price for point in points) / len(points)


def _level(points: list[_Point], as_of_ms: int, price: float) -> list[Level]:
    """The level of one cluster, or nothing when it lies exactly at the price."""
    level_price = _mean(points)
    if level_price == price:
        return []
    strength = math.fsum(0.5 ** ((as_of_ms - p.time_ms) / DAY_MS / HALF_LIFE_DAYS) for p in points)
    return [
        Level(
            price=level_price,
            kind="support" if level_price < price else "resistance",
            touches=len(points),
            strength=strength,
            sources=tuple(sorted({point.source for point in points})),
            last_touch_ms=max(point.time_ms for point in points),
        )
    ]

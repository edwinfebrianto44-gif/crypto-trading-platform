"""Market structure on closed candles, as defined in docs/paper-trading/BLUEPRINT.md §6 and §7.

Pure functions on chronological series (index 0 is the oldest candle), like app/ta/indicators.py:

- ``trend_state``: trend status of one timeframe from its close and two EMAs (EMA20 and EMA50 in §6).
- ``swings``: swing highs and lows (fractals with 2 candles on each side in §6), each with the candle that
  confirms it.
- ``last_swing``, ``market_structure`` and ``nearest_levels``: what the swings show at a given candle.
- ``volume_ratio``: the last volume against the median of the volumes before it.

No look-ahead: a swing at candle i needs the ``right`` candles after it, so it is known only from the close
of candle ``confirmed_index = i + right``. The functions that take ``as_of_index`` use only swings confirmed
at or before that candle, so their answer there stays the same when later candles arrive
(tests/unit/test_ta_structure.py checks this on truncated series).
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

Trend = Literal["up", "down", "neutral"]
SwingKind = Literal["high", "low"]
Structure = Literal["HH_HL", "LH_LL", "mixed", "insufficient"]


def trend_state(close: float | None, ema_fast: float | None, ema_slow: float | None) -> Trend | None:
    """Trend status (BLUEPRINT §6); None when an input is missing, for example before the EMAs have values.

    up: close > ema_slow and ema_fast > ema_slow. down: close < ema_slow and ema_fast < ema_slow. Anything
    else is neutral, including a close or a fast EMA equal to the slow EMA.
    """
    if close is None or ema_fast is None or ema_slow is None:
        return None
    if close > ema_slow and ema_fast > ema_slow:
        return "up"
    if close < ema_slow and ema_fast < ema_slow:
        return "down"
    return "neutral"


@dataclass(frozen=True, slots=True)
class Swing:
    index: int  # the swing candle
    kind: SwingKind
    price: float  # the candle's high for a swing high, its low for a swing low
    confirmed_index: int  # index + right: the swing is known from the close of this candle on


def swings(highs: Sequence[float], lows: Sequence[float], left: int = 2, right: int = 2) -> list[Swing]:
    """Swing highs and lows, ordered by index; a candle that is both gives its swing high first.

    Candle i is a swing high when its high is strictly greater than the highs of the ``left`` candles before
    it and of the ``right`` candles after it, and a swing low when its low is strictly lower than their lows.
    A tie with any of them is no swing: of two equal highs side by side, neither is a swing high. A candle
    with fewer than ``left`` candles before it or ``right`` candles after it has an incomplete window and is
    no swing (yet).
    """
    if left < 1 or right < 1:
        raise ValueError("left and right must be at least 1")
    if len(highs) != len(lows):
        raise ValueError("highs and lows must have the same length")
    found: list[Swing] = []
    for i in range(left, len(highs) - right):
        neighbours = [*range(i - left, i), *range(i + 1, i + right + 1)]
        if all(highs[i] > highs[j] for j in neighbours):
            found.append(Swing(i, "high", highs[i], i + right))
        if all(lows[i] < lows[j] for j in neighbours):
            found.append(Swing(i, "low", lows[i], i + right))
    return found


def last_swing(swings: Sequence[Swing], kind: SwingKind, as_of_index: int) -> Swing | None:
    """The latest swing of ``kind`` (highest index) confirmed at or before ``as_of_index``, or None."""
    known = _confirmed(swings, kind, as_of_index)
    return known[-1] if known else None


def market_structure(swings: Sequence[Swing], as_of_index: int) -> Structure:
    """The pattern of the last two swing highs and last two swing lows confirmed at or before ``as_of_index``.

    HH_HL: the newer high is above the older one and the newer low above the older one. LH_LL: both are
    below. mixed: anything else, including two equal highs or lows. insufficient: fewer than two confirmed
    swing highs or fewer than two confirmed swing lows.
    """
    highs = _confirmed(swings, "high", as_of_index)
    lows = _confirmed(swings, "low", as_of_index)
    if len(highs) < 2 or len(lows) < 2:
        return "insufficient"
    older_high, newer_high = highs[-2].price, highs[-1].price
    older_low, newer_low = lows[-2].price, lows[-1].price
    if newer_high > older_high and newer_low > older_low:
        return "HH_HL"
    if newer_high < older_high and newer_low < older_low:
        return "LH_LL"
    return "mixed"


def nearest_levels(
    swings: Sequence[Swing], price: float, as_of_index: int
) -> tuple[float | None, float | None]:
    """(support, resistance) for ``price`` from the swings confirmed at or before ``as_of_index``.

    support is the highest swing-low price below ``price``, resistance the lowest swing-high price above it,
    each None when there is no such swing. A swing exactly at ``price`` is neither.
    """
    below = [s.price for s in _confirmed(swings, "low", as_of_index) if s.price < price]
    above = [s.price for s in _confirmed(swings, "high", as_of_index) if s.price > price]
    return max(below, default=None), min(above, default=None)


def volume_ratio(volumes: Sequence[float], lookback: int = 20) -> float | None:
    """The last volume divided by the median of the ``lookback`` volumes before it (BLUEPRINT §6, §7).

    None when there are fewer than lookback + 1 volumes or when that median is 0.
    """
    if lookback < 1:
        raise ValueError("lookback must be at least 1")
    if len(volumes) < lookback + 1:
        return None
    median = statistics.median(volumes[-lookback - 1 : -1])
    return volumes[-1] / median if median > 0 else None


def _confirmed(swings: Sequence[Swing], kind: SwingKind, as_of_index: int) -> list[Swing]:
    """The swings of ``kind`` confirmed at or before ``as_of_index``, oldest first."""
    known = [swing for swing in swings if swing.kind == kind and swing.confirmed_index <= as_of_index]
    return sorted(known, key=lambda swing: swing.index)

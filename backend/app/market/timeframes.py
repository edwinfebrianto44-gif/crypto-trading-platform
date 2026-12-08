"""Candle timeframes and time alignment (UTC, milliseconds since epoch, as used by Binance)."""

from __future__ import annotations

from enum import StrEnum

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS
WEEK_MS = 7 * DAY_MS
# Binance weekly candles open on Monday 00:00 UTC. 1970-01-01 was a Thursday; the first Monday is Jan 5.
_FIRST_MONDAY_MS = 4 * DAY_MS


class Timeframe(StrEnum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"
    W1 = "1w"

    @property
    def duration_ms(self) -> int:
        return _DURATION_MS[self]


_DURATION_MS = {
    Timeframe.M1: MINUTE_MS,
    Timeframe.M5: 5 * MINUTE_MS,
    Timeframe.M15: 15 * MINUTE_MS,
    Timeframe.H1: HOUR_MS,
    Timeframe.H4: 4 * HOUR_MS,
    Timeframe.D1: DAY_MS,
    Timeframe.W1: WEEK_MS,
}

ALL_TIMEFRAMES: tuple[Timeframe, ...] = tuple(Timeframe)


def floor_open_time(ms: int, timeframe: Timeframe) -> int:
    """Open time of the candle that contains ``ms``."""
    duration = timeframe.duration_ms
    offset = _FIRST_MONDAY_MS if timeframe is Timeframe.W1 else 0
    return (ms - offset) // duration * duration + offset


def is_aligned(open_time_ms: int, timeframe: Timeframe) -> bool:
    return floor_open_time(open_time_ms, timeframe) == open_time_ms


def last_closed_open_time(now_ms: int, timeframe: Timeframe) -> int:
    """Open time of the most recent candle that has fully closed at ``now_ms``."""
    return floor_open_time(now_ms, timeframe) - timeframe.duration_ms


def close_time_for(open_time_ms: int, timeframe: Timeframe) -> int:
    """Binance reports close time as the last millisecond of the candle."""
    return open_time_ms + timeframe.duration_ms - 1

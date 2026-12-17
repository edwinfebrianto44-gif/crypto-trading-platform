"""Closed candles of one market and timeframe for the TA engine (M5), and an in-memory cache of them.

A ``CandleFrame`` holds closed candles oldest first, with strictly increasing open times (gaps are allowed: a
missing candle is simply absent). ``FrameCache`` keeps the newest ``maxlen`` candles per (market, timeframe)
for the runner, so a candle close needs no database read when the cached frame is contiguous with it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import pairwise

from app.market.timeframes import Timeframe
from app.ta.bars import Bar


@dataclass(frozen=True, slots=True)
class CandleRow:
    open_time: int  # milliseconds since the epoch, UTC
    open: float
    high: float
    low: float
    close: float
    volume: float  # base asset
    quote_volume: float | None
    taker_buy_quote: float | None


@dataclass(frozen=True, slots=True)
class CandleFrame:
    timeframe: Timeframe
    rows: tuple[CandleRow, ...]  # closed candles, oldest first

    def __post_init__(self) -> None:
        for a, b in pairwise(self.rows):
            if b.open_time <= a.open_time:
                raise ValueError(f"open times must increase: {a.open_time} then {b.open_time}")

    def __len__(self) -> int:
        return len(self.rows)

    def bars(self) -> list[Bar]:
        """The candles as app.ta.bars.Bar, the input of the frozen indicator and pattern functions."""
        return [Bar(row.open_time, row.open, row.high, row.low, row.close) for row in self.rows]

    def open_times(self) -> list[int]:
        return [row.open_time for row in self.rows]

    def opens(self) -> list[float]:
        return [row.open for row in self.rows]

    def closes(self) -> list[float]:
        return [row.close for row in self.rows]

    def highs(self) -> list[float]:
        return [row.high for row in self.rows]

    def lows(self) -> list[float]:
        return [row.low for row in self.rows]

    def volumes(self) -> list[float]:
        return [row.volume for row in self.rows]

    def upto(self, open_time_ms: int) -> CandleFrame:
        """The candles that open at or before ``open_time_ms``."""
        end = bisect_right(self.rows, open_time_ms, key=_open_time)
        return self if end == len(self.rows) else CandleFrame(self.timeframe, self.rows[:end])

    def closed_by(self, at_ms: int) -> CandleFrame:
        """The candles closed at ``at_ms``: open time + duration <= at_ms."""
        return self.upto(at_ms - self.timeframe.duration_ms)

    def index_of(self, open_time_ms: int) -> int | None:
        """Position of the candle that opens at ``open_time_ms``, or None."""
        index = bisect_left(self.rows, open_time_ms, key=_open_time)
        if index < len(self.rows) and self.rows[index].open_time == open_time_ms:
            return index
        return None


def _open_time(row: CandleRow) -> int:
    return row.open_time


class FrameCache:
    """The newest ``maxlen`` candles per (market, timeframe), for one process (not thread-safe)."""

    def __init__(self, maxlen: int = 600) -> None:
        if maxlen < 1:
            raise ValueError("maxlen must be at least 1")
        self._maxlen = maxlen
        self._frames: dict[tuple[int, Timeframe], CandleFrame] = {}

    @property
    def maxlen(self) -> int:
        return self._maxlen

    def get(self, market_id: int, timeframe: Timeframe) -> CandleFrame | None:
        return self._frames.get((market_id, timeframe))

    def put(self, market_id: int, frame: CandleFrame) -> None:
        """Store ``frame``, keeping its newest ``maxlen`` candles."""
        if len(frame.rows) > self._maxlen:
            frame = CandleFrame(frame.timeframe, frame.rows[-self._maxlen :])
        self._frames[(market_id, frame.timeframe)] = frame

    def append(self, market_id: int, row: CandleRow, timeframe: Timeframe) -> CandleFrame | None:
        """Add a closed candle to the cached frame and return the frame, or None when that is not possible.

        The candle right after the newest one is appended (the oldest drops out past ``maxlen``); a candle
        with the open time of a cached one replaces it (a repaired candle). Anything else, a gap or a candle
        older than the cache, drops the cached frame and returns None: the caller reloads it from the
        database.
        """
        key = (market_id, timeframe)
        frame = self._frames.get(key)
        if frame is None or not frame.rows:
            return None
        last = frame.rows[-1].open_time
        if row.open_time == last + timeframe.duration_ms:
            rows = (*frame.rows, row)[-self._maxlen :]
        else:
            index = frame.index_of(row.open_time)
            if index is None:
                del self._frames[key]
                return None
            rows = (*frame.rows[:index], row, *frame.rows[index + 1 :])
        updated = CandleFrame(timeframe, rows)
        self._frames[key] = updated
        return updated

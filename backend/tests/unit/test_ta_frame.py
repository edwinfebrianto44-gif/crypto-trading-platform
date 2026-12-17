"""CandleFrame and FrameCache (app/ta/frame.py): accessors, cutting by time, and cache contiguity."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.market.timeframes import Timeframe
from app.ta.bars import Bar
from app.ta.frame import CandleFrame, CandleRow, FrameCache

H1 = Timeframe.H1
T0 = int(datetime(2026, 11, 2, tzinfo=UTC).timestamp() * 1000)
STEP = H1.duration_ms


def row(i: int, close: float = 100.0) -> CandleRow:
    return CandleRow(T0 + i * STEP, close - 1, close + 2, close - 2, close, 10.0 + i, 1000.0 + i, 400.0)


def frame(indices: range | list[int], timeframe: Timeframe = H1) -> CandleFrame:
    return CandleFrame(timeframe, tuple(row(i, 100.0 + i) for i in indices))


def test_accessors() -> None:
    f = frame(range(3))
    assert len(f) == 3
    assert f.bars() == [Bar(T0 + i * STEP, 99.0 + i, 102.0 + i, 98.0 + i, 100.0 + i) for i in range(3)]
    assert f.open_times() == [T0, T0 + STEP, T0 + 2 * STEP]
    assert f.opens() == [99.0, 100.0, 101.0]
    assert f.highs() == [102.0, 103.0, 104.0]
    assert f.lows() == [98.0, 99.0, 100.0]
    assert f.closes() == [100.0, 101.0, 102.0]
    assert f.volumes() == [10.0, 11.0, 12.0]


def test_open_times_must_increase() -> None:
    with pytest.raises(ValueError, match="increase"):
        CandleFrame(H1, (row(1), row(1)))
    with pytest.raises(ValueError, match="increase"):
        CandleFrame(H1, (row(2), row(1)))
    assert len(CandleFrame(H1, (row(0), row(5)))) == 2  # gaps are allowed


def test_upto_closed_by_and_index_of() -> None:
    f = frame([0, 1, 2, 4, 5])  # candle 3 is missing
    assert f.upto(T0 + 2 * STEP).open_times() == [T0, T0 + STEP, T0 + 2 * STEP]
    assert f.upto(T0 + 3 * STEP).open_times() == f.upto(T0 + 2 * STEP).open_times()
    assert f.upto(T0 + 5 * STEP) is f
    assert f.upto(T0 - 1).rows == ()
    assert f.closed_by(T0 + 3 * STEP).open_times() == [T0, T0 + STEP, T0 + 2 * STEP]  # 2 closes at 3
    assert f.closed_by(T0 + 3 * STEP - 1).open_times() == [T0, T0 + STEP]
    assert f.index_of(T0 + 4 * STEP) == 3
    assert f.index_of(T0 + 3 * STEP) is None
    assert f.index_of(T0 + 1) is None
    assert f.index_of(T0 + 9 * STEP) is None


def test_cache_put_and_get() -> None:
    cache = FrameCache(maxlen=3)
    assert cache.maxlen == 3
    assert FrameCache().maxlen == 600
    assert cache.get(1, H1) is None
    cache.put(1, frame(range(5)))
    cached = cache.get(1, H1)
    assert cached is not None
    assert cached.open_times() == [T0 + 2 * STEP, T0 + 3 * STEP, T0 + 4 * STEP]  # the newest 3
    assert cache.get(1, Timeframe.H4) is None
    assert cache.get(2, H1) is None
    with pytest.raises(ValueError, match="maxlen"):
        FrameCache(maxlen=0)


def test_cache_appends_only_the_next_candle() -> None:
    cache = FrameCache(maxlen=3)
    cache.put(1, frame(range(3)))
    appended = cache.append(1, row(3), H1)
    assert appended is not None
    assert appended.open_times() == [T0 + STEP, T0 + 2 * STEP, T0 + 3 * STEP]  # the oldest dropped out
    assert cache.get(1, H1) == appended
    # A repaired candle replaces the cached one with its open time.
    repaired = row(2, close=150.0)
    replaced = cache.append(1, repaired, H1)
    assert replaced is not None
    assert replaced.open_times() == appended.open_times()
    assert replaced.rows[1] == repaired
    # A gap drops the cached frame: the caller reloads it.
    assert cache.append(1, row(5), H1) is None
    assert cache.get(1, H1) is None
    assert cache.append(1, row(6), H1) is None  # nothing cached


def test_cache_drops_a_candle_older_than_the_cache() -> None:
    cache = FrameCache(maxlen=10)
    cache.put(1, frame(range(5, 8)))
    assert cache.append(1, row(3), H1) is None
    assert cache.get(1, H1) is None


def test_cache_keeps_series_apart() -> None:
    cache = FrameCache()
    cache.put(1, frame(range(3)))
    cache.put(2, frame(range(10, 12)))
    h4 = CandleFrame(
        Timeframe.H4, tuple(CandleRow(T0 + i * 4 * STEP, 1, 2, 0.5, 1.5, 1, None, None) for i in range(2))
    )
    cache.put(1, h4)
    assert cache.append(1, row(3), H1) is not None
    assert cache.append(2, row(3), H1) is None  # a gap for market 2 only
    assert cache.get(1, Timeframe.H4) == h4
    cached = cache.get(1, H1)
    assert cached is not None
    assert len(cached) == 4
    assert cache.get(2, H1) is None

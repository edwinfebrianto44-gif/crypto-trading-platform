"""The higher-timeframe candle that confirms a pattern (app/ta/mtf.py, SPEC §B.4 check 8, R3)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.market.timeframes import Timeframe, floor_open_time
from app.ta.mtf import HIGHER, confirming_open_time

M5, M15, H1, H4, D1 = Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1


def ms(day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 11, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


def test_higher_timeframes() -> None:
    assert dict(HIGHER) == {M5: M15, M15: H1, H1: H4, H4: D1}
    with pytest.raises(TypeError):
        HIGHER[D1] = Timeframe.W1  # type: ignore[index]


@pytest.mark.parametrize(
    ("timeframe", "pattern_open", "higher", "confirming_open"),
    [
        # The containing higher candle closes strictly after the pattern candle.
        (M5, ms(2, 10, 0), M15, ms(2, 10, 0)),
        (M5, ms(2, 10, 5), M15, ms(2, 10, 0)),
        # The pattern candle is the last part of the containing one: the next higher candle.
        (M5, ms(2, 10, 10), M15, ms(2, 10, 15)),
        (M15, ms(2, 10, 0), H1, ms(2, 10, 0)),
        (M15, ms(2, 10, 30), H1, ms(2, 10, 0)),
        (M15, ms(2, 10, 45), H1, ms(2, 11, 0)),
        (H1, ms(2, 8), H4, ms(2, 8)),
        (H1, ms(2, 10), H4, ms(2, 8)),
        (H1, ms(2, 11), H4, ms(2, 12)),
        (H1, ms(2, 23), H4, ms(3, 0)),
        (H4, ms(2, 0), D1, ms(2, 0)),
        (H4, ms(2, 16), D1, ms(2, 0)),
        (H4, ms(2, 20), D1, ms(3, 0)),
    ],
)
def test_confirming_candle_table(
    timeframe: Timeframe, pattern_open: int, higher: Timeframe, confirming_open: int
) -> None:
    assert confirming_open_time(timeframe, pattern_open) == (higher, confirming_open)


@pytest.mark.parametrize("timeframe", list(HIGHER))
def test_the_first_higher_candle_closing_strictly_after(timeframe: Timeframe) -> None:
    higher = HIGHER[timeframe]
    start = ms(2, 0)
    for step in range(2 * higher.duration_ms // timeframe.duration_ms):
        pattern_open = start + step * timeframe.duration_ms
        pattern_close = pattern_open + timeframe.duration_ms
        found, open_ms = confirming_open_time(timeframe, pattern_open)
        assert found is higher
        assert floor_open_time(open_ms, higher) == open_ms
        assert open_ms + higher.duration_ms > pattern_close  # closes strictly after
        assert open_ms <= pattern_close  # the higher candle before it closes at or before the pattern


@pytest.mark.parametrize("timeframe", [Timeframe.M1, D1, Timeframe.W1])
def test_no_higher_timeframe(timeframe: Timeframe) -> None:
    with pytest.raises(ValueError, match="no higher timeframe"):
        confirming_open_time(timeframe, ms(2, 0))

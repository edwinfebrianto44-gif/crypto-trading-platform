"""Live outcomes: when an outcome is due, computing it from stored candles, and the degradation rule."""

from __future__ import annotations

import pytest

from app.market.timeframes import Timeframe
from app.research.events import outcome_at
from app.research.outcomes import degraded, live_outcome, outcome_due
from app.ta.bars import Bar
from app.ta.paper import AJAIB_ASSUMED

M15 = Timeframe.M15.duration_ms
T0 = 1_796_688_000_000  # 2026-12-08 00:00 UTC


def candles(count: int, *, skip: int | None = None) -> list[Bar]:
    bars = [Bar(T0 + i * M15, 100.0 + i, 101.5 + i, 99.5 + i, 101.0 + i) for i in range(count)]
    return [bar for i, bar in enumerate(bars) if i != skip]


def test_an_outcome_is_due_once_the_exit_candle_has_closed() -> None:
    # Signal candle at T0, horizon 4: the exit candle opens at T0 + 4 x 15m and closes at T0 + 5 x 15m.
    assert not outcome_due(T0, Timeframe.M15, 4, T0 + 5 * M15 - 1)
    assert outcome_due(T0, Timeframe.M15, 4, T0 + 5 * M15)
    assert outcome_due(T0, Timeframe.H4, 6, T0 + 7 * Timeframe.H4.duration_ms)
    with pytest.raises(ValueError, match="horizon"):
        outcome_due(T0, Timeframe.M15, 0, T0)


def test_live_outcome_is_the_event_study_outcome_of_the_stored_candles() -> None:
    bars = candles(10)
    result = live_outcome(bars, T0 + 2 * M15, Timeframe.M15, 4, AJAIB_ASSUMED)
    assert result is not None
    assert result == outcome_at(bars, 2, 4, AJAIB_ASSUMED)
    assert (result.entry_price, result.exit_price) == (bars[3].open, bars[6].close)


@pytest.mark.parametrize(
    ("bars", "signal_time"),
    [
        (candles(6), T0 + 2 * M15),  # the exit candle (index 6) is not stored yet
        (candles(10, skip=4), T0 + 2 * M15),  # a candle inside the window is missing
        (candles(10), T0 + 2 * M15 + 1),  # no candle opens at the signal time
        ([], T0),
    ],
)
def test_live_outcome_waits_for_every_candle_of_the_window(bars: list[Bar], signal_time: int) -> None:
    assert live_outcome(bars, signal_time, Timeframe.M15, 4, AJAIB_ASSUMED) is None


def test_a_gap_after_the_window_does_not_matter() -> None:
    bars = candles(10, skip=8)
    assert live_outcome(bars, T0 + 2 * M15, Timeframe.M15, 4, AJAIB_ASSUMED) == outcome_at(
        bars, 2, 4, AJAIB_ASSUMED
    )


def test_grade_degrades_only_with_100_outcomes_and_a_negative_mean() -> None:
    assert degraded([-0.01] * 100)
    assert not degraded([-0.01] * 99)
    assert not degraded([0.02, -0.02] * 60)  # mean exactly 0
    assert not degraded([0.03] * 40 + [-0.01] * 80)  # mean > 0
    assert degraded([0.01] * 40 + [-0.01] * 80)
    assert not degraded([])
    assert degraded([-0.01] * 3, min_n=3)

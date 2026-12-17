"""Support and resistance (app/ta/levels.py): classic pivots, swing points, merging, touches, half-life."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.market.timeframes import DAY_MS, HOUR_MS, MINUTE_MS, Timeframe
from app.ta.frame import CandleFrame, CandleRow
from app.ta.levels import Level, classic_pivots, level_set, previous_day

M15, H1, D1 = Timeframe.M15, Timeframe.H1, Timeframe.D1


def ms(day: int, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(2026, 11, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


AS_OF = ms(20, 12)


def candle(open_time: int, high: float, low: float, close: float = 100.0) -> CandleRow:
    return CandleRow(open_time, close, high, low, close, 1.0, None, None)


def spikes(timeframe: Timeframe, points: list[tuple[int, str, float]]) -> CandleFrame:
    """Flat candles (high 100.5, low 99.5) with one spike per point and two flat candles on each side, so
    every spike is a 5-candle fractal and nothing else is (equal neighbours are no swing)."""
    rows: list[CandleRow] = []
    for time, kind, price in points:
        for k in (-2, -1, 0, 1, 2):
            high = price if k == 0 and kind == "high" else 100.5
            low = price if k == 0 and kind == "low" else 99.5
            rows.append(candle(time + k * timeframe.duration_ms, high, low))
    return CandleFrame(timeframe, tuple(rows))


def flat_1h(last_open: int, count: int = 30) -> CandleFrame:
    """Candles with high 101, low 99, close 100: every true range is 2, so ATR14(1h) = 2 and the merge
    distance is 0.25 x 2 = 0.5; equal highs and lows give no swings."""
    first = last_open - (count - 1) * HOUR_MS
    return CandleFrame(H1, tuple(candle(first + i * HOUR_MS, 101.0, 99.0) for i in range(count)))


def daily(*days: tuple[int, float, float, float]) -> CandleFrame:
    return CandleFrame(D1, tuple(candle(ms(day), high, low, close) for day, high, low, close in days))


def decay(time_ms: int) -> float:
    return float(0.5 ** ((AS_OF - time_ms) / DAY_MS / 30))


def test_classic_pivots_by_hand() -> None:
    assert classic_pivots(12.0, 6.0, 9.0) == {"P": 9.0, "R1": 12.0, "S1": 6.0, "R2": 15.0, "S2": 3.0}
    pivots = classic_pivots(110.0, 90.0, 105.0)  # P = 305 / 3
    assert pivots == pytest.approx(
        {"P": 305 / 3, "R1": 610 / 3 - 90, "S1": 610 / 3 - 110, "R2": 305 / 3 + 20, "S2": 305 / 3 - 20}
    )


def test_hand_computed_level_set() -> None:
    t = [ms(20, 1 + 2 * k) for k in range(5)]  # 01:00, 03:00, ..., 09:00 on 20 Nov
    frames = {
        M15: spikes(
            M15,
            [
                (t[0], "high", 104.0),
                (t[1], "high", 104.3),
                (t[2], "high", 106.0),
                (t[3], "low", 96.0),
                (t[4], "low", 95.8),
            ],
        ),
        H1: flat_1h(ms(20, 11)),  # closes at 12:00
        D1: daily((18, 120.0, 80.0, 90.0), (19, 103.0, 97.0, 100.0), (20, 200.0, 1.0, 150.0)),
    }
    # Pivots of 19 Nov (the 20 Nov candle has not closed): P 100, R1 103, S1 97, R2 106, S2 94.
    found = level_set(frames, as_of_ms=AS_OF, price=100.2)
    assert found.atr_1h == 2.0
    by_price = [(level.price, level.kind, level.touches, level.sources) for level in found.levels]
    assert by_price == [
        (94.0, "support", 1, ("pivot_s2",)),
        (pytest.approx(95.9), "support", 2, ("swing_15m",)),  # 95.8 and 96.0 are 0.2 apart
        (97.0, "support", 1, ("pivot_s1",)),
        (100.0, "support", 1, ("pivot_p",)),
        (103.0, "resistance", 1, ("pivot_r1",)),
        (pytest.approx(104.15), "resistance", 2, ("swing_15m",)),  # 104.0 and 104.3
        (106.0, "resistance", 2, ("pivot_r2", "swing_15m")),  # the 106.0 swing and R2
    ]
    pivot_time = ms(20)  # the end of 19 Nov
    assert found.levels[0].strength == pytest.approx(decay(pivot_time))
    assert found.levels[5].strength == pytest.approx(decay(t[0]) + decay(t[1]))
    assert found.levels[5].last_touch_ms == t[1]
    assert found.levels[6].strength == pytest.approx(decay(pivot_time) + decay(t[2]))
    assert found.levels[6].last_touch_ms == t[2]
    assert found.support == found.levels[3]
    assert found.support2 == found.levels[2]
    assert found.resistance == found.levels[4]
    assert found.resistance2 == found.levels[5]
    assert found.support_atr == pytest.approx(0.1)
    assert found.resistance_atr == pytest.approx(1.4)
    assert found.price == 100.2

    strong = level_set(frames, as_of_ms=AS_OF, price=100.2, min_touches=2)
    assert [level.price for level in strong.levels] == pytest.approx([95.9, 104.15, 106.0])
    assert strong.support == strong.levels[0]
    assert strong.support2 is None
    assert strong.resistance == strong.levels[1]
    assert strong.resistance2 == strong.levels[2]
    assert strong.support_atr == pytest.approx((100.2 - 95.9) / 2)


@pytest.mark.parametrize(("second", "merged"), [(104.49, True), (104.5, False)])
def test_points_merge_only_when_closer_than_a_quarter_atr(second: float, merged: bool) -> None:
    frames = {
        M15: spikes(M15, [(ms(20, 2), "high", 104.0), (ms(20, 4), "high", second)]),
        H1: flat_1h(ms(20, 11)),
    }
    found = level_set(frames, as_of_ms=AS_OF, price=100.0)
    if merged:
        assert [(level.price, level.touches) for level in found.levels] == [
            (pytest.approx((104.0 + second) / 2), 2)
        ]
    else:
        assert [(level.price, level.touches) for level in found.levels] == [(104.0, 1), (second, 1)]


def test_strength_halves_every_30_days_and_no_merging_without_1h() -> None:
    frames = {M15: spikes(M15, [(AS_OF - 60 * DAY_MS, "low", 95.0), (AS_OF - 30 * DAY_MS, "low", 95.1)])}
    found = level_set(frames, as_of_ms=AS_OF, price=100.0)
    assert found.atr_1h is None
    assert [(level.price, level.strength) for level in found.levels] == [(95.0, 0.25), (95.1, 0.5)]
    assert found.support is not None
    assert found.support.price == 95.1
    assert found.support_atr is None
    assert found.resistance is None
    assert found.resistance_atr is None


def test_swings_count_once_confirmed() -> None:
    spike = ms(20, 10)
    frame = spikes(M15, [(spike, "low", 95.0)])
    # The fractal needs the two candles after the spike closed: the second closes at spike + 45 minutes.
    assert level_set({M15: frame}, as_of_ms=spike + 45 * MINUTE_MS - 1, price=100.0).levels == ()
    found = level_set({M15: frame}, as_of_ms=spike + 45 * MINUTE_MS, price=100.0)
    assert [level.price for level in found.levels] == [95.0]
    # Later candles, even ones that would make other swings, change nothing at that time.
    later = CandleFrame(
        M15,
        (
            *frame.rows,
            candle(spike + 3 * M15.duration_ms, 130.0, 1.0),
            candle(spike + 4 * M15.duration_ms, 100.5, 99.5),
        ),
    )
    assert level_set({M15: later}, as_of_ms=spike + 45 * MINUTE_MS, price=100.0) == found


def test_level_exactly_at_the_price_is_neither() -> None:
    frames = {D1: daily((19, 103.0, 97.0, 100.0))}
    found = level_set(frames, as_of_ms=AS_OF, price=100.0)  # P = 100
    assert [level.price for level in found.levels] == [94.0, 97.0, 103.0, 106.0]
    assert found.support is not None
    assert found.support.price == 97.0
    assert found.resistance is not None
    assert found.resistance.price == 103.0


def test_previous_day() -> None:
    frame = daily((18, 1.0, 1.0, 1.0), (19, 2.0, 2.0, 2.0), (20, 3.0, 3.0, 3.0))
    day = previous_day(frame, AS_OF)
    assert day is not None
    assert day.open_time == ms(19)
    midnight = previous_day(frame, ms(21))  # 20 Nov closed exactly then
    assert midnight is not None
    assert midnight.open_time == ms(20)
    assert previous_day(frame, ms(23)) is None  # 22 Nov is missing
    assert previous_day(None, AS_OF) is None
    with pytest.raises(ValueError, match="1d frame"):
        previous_day(flat_1h(ms(20, 11)), AS_OF)
    with pytest.raises(ValueError, match="min_touches"):
        level_set({}, as_of_ms=AS_OF, price=1.0, min_touches=0)


def test_level_is_frozen() -> None:
    level = Level(1.0, "support", 1, 1.0, ("pivot_p",), 0)
    with pytest.raises(AttributeError):
        level.price = 2.0  # type: ignore[misc]

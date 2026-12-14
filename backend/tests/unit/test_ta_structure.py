"""Market structure (app/ta/structure.py): small hand-made series, and no look-ahead on truncated series."""

from __future__ import annotations

import random
from itertools import pairwise

import pytest

from app.ta.structure import (
    Swing,
    SwingKind,
    last_swing,
    market_structure,
    nearest_levels,
    swings,
    trend_state,
    volume_ratio,
)

KINDS: tuple[SwingKind, ...] = ("high", "low")

# Swing high at 2 (confirmed at 4), swing low at 4 (confirmed at 6), swing high at 8 (confirmed at 10).
HIGHS = [10.0, 11.0, 15.0, 12.0, 11.0, 13.0, 14.0, 12.0, 16.0, 13.0, 12.0]
LOWS = [8.0, 9.0, 12.0, 10.0, 7.0, 9.0, 11.0, 10.0, 13.0, 11.0, 10.0]

# A rising zigzag: swing lows at 2 and 8, swing highs at 5 and 11 (with highs and lows one unit away).
RISING = [10.0, 9.0, 8.0, 9.0, 10.0, 12.0, 11.0, 10.0, 9.5, 11.0, 13.0, 14.0, 13.0, 12.0, 11.0]


def around(path: list[float]) -> tuple[list[float], list[float]]:
    """Highs and lows one unit above and below a price path."""
    return [price + 1 for price in path], [price - 1 for price in path]


def swing(index: int, kind: SwingKind, price: float) -> Swing:
    return Swing(index, kind, price, index + 2)


def random_candles(seed: int, count: int) -> tuple[list[float], list[float], list[float]]:
    """Seeded candles on a coarse price grid, so that equal highs and equal lows (ties) are common."""
    rng = random.Random(seed)
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    price = 100
    for _ in range(count):
        price += rng.randint(-2, 2)
        highs.append(float(price + rng.randint(0, 2)))
        lows.append(float(price - rng.randint(0, 2)))
        closes.append(float(price))
    return highs, lows, closes


@pytest.mark.parametrize(
    ("close", "ema_fast", "ema_slow", "expected"),
    [
        (11.0, 10.5, 10.0, "up"),
        (9.0, 9.5, 10.0, "down"),
        (11.0, 9.5, 10.0, "neutral"),  # close above the slow EMA, fast EMA below it
        (9.0, 10.5, 10.0, "neutral"),  # close below, fast EMA above
        (10.0, 10.5, 10.0, "neutral"),  # close equal to the slow EMA
        (11.0, 10.0, 10.0, "neutral"),  # fast EMA equal to the slow EMA
        (9.0, 10.0, 10.0, "neutral"),
        (None, 10.5, 10.0, None),
        (11.0, None, 10.0, None),
        (11.0, 10.5, None, None),
    ],
)
def test_trend_state(
    close: float | None, ema_fast: float | None, ema_slow: float | None, expected: str | None
) -> None:
    assert trend_state(close, ema_fast, ema_slow) == expected


def test_swings_with_two_candles_on_each_side() -> None:
    assert swings(HIGHS, LOWS) == [
        Swing(2, "high", 15.0, 4),
        Swing(4, "low", 7.0, 6),
        Swing(8, "high", 16.0, 10),
    ]


def test_a_tie_with_a_neighbour_is_no_swing() -> None:
    # Equal highs side by side (2 and 3) and two candles apart (6 and 8). Flat lows have no swing low.
    peaks = [1.0, 2.0, 5.0, 5.0, 2.0, 1.0, 3.0, 1.0, 3.0, 1.0, 0.0]
    flat = [0.0] * len(peaks)
    assert swings(peaks, flat) == []
    assert swings([10.0] * len(peaks), [-price for price in peaks]) == []  # the same ties for lows
    peaks[3] = 4.0
    assert swings(peaks, flat) == [Swing(2, "high", 5.0, 4)]


def test_candles_without_a_full_window_are_no_swings() -> None:
    # Candle 1 has the highest high but one candle before it; candle 5 the lowest low but one candle after it.
    highs = [5.0, 9.0, 6.0, 5.0, 4.0, 3.0, 4.0]
    lows = [4.0, 5.0, 5.0, 4.0, 3.0, 1.0, 2.0]
    assert swings(highs, lows) == []
    assert swings(highs, lows, left=1, right=1) == [Swing(1, "high", 9.0, 2), Swing(5, "low", 1.0, 6)]
    assert swings([], []) == []


def test_left_and_right_can_differ() -> None:
    highs = [1.0, 5.0, 4.0, 3.0, 2.0, 6.0]
    lows = [0.0] * len(highs)
    assert swings(highs, lows, left=1, right=3) == [Swing(1, "high", 5.0, 4)]
    assert swings(highs, lows, left=2, right=2) == []


def test_an_outside_candle_can_be_both_swings() -> None:
    assert swings([5.0, 6.0, 9.0, 6.0, 5.0], [4.0, 3.0, 1.0, 3.0, 4.0]) == [
        Swing(2, "high", 9.0, 4),
        Swing(2, "low", 1.0, 4),
    ]


def test_a_swing_is_known_only_from_its_confirming_candle() -> None:
    highs = [1.0, 2.0, 3.0, 9.0, 4.0]
    lows = [0.5, 1.5, 2.5, 8.0, 3.5]
    assert swings(highs, lows) == []  # candle 3 has the highest high, but only one candle has followed it
    assert swings([*highs, 10.0], [*lows, 9.0]) == []  # a higher high on the next candle: no swing
    found = swings([*highs, 5.0], [*lows, 4.5])
    assert found == [Swing(3, "high", 9.0, 5)]
    assert last_swing(found, "high", 4) is None
    assert last_swing(found, "high", 5) == found[0]


def test_last_swing_uses_only_confirmed_swings() -> None:
    found = swings(HIGHS, LOWS)
    first_high, low, second_high = found
    assert last_swing(found, "high", 3) is None
    assert last_swing(found, "high", 4) == first_high
    assert last_swing(found, "high", 9) == first_high  # the swing high at 8 is confirmed at 10
    assert last_swing(found, "high", 10) == second_high
    assert last_swing(found, "low", 5) is None
    assert last_swing(found, "low", 6) == low
    assert last_swing(found, "low", 100) == low
    assert last_swing([], "low", 100) is None


def test_market_structure_of_a_rising_and_a_falling_zigzag() -> None:
    rising = swings(*around(RISING))
    assert [(s.index, s.kind) for s in rising] == [(2, "low"), (5, "high"), (8, "low"), (11, "high")]
    assert market_structure(rising, 12) == "insufficient"  # the second swing high is confirmed at 13
    assert market_structure(rising, 13) == "HH_HL"
    falling = swings(*around([20.0 - price for price in RISING]))
    assert market_structure(falling, 12) == "insufficient"  # the second swing low is confirmed at 13
    assert market_structure(falling, 13) == "LH_LL"


@pytest.mark.parametrize(
    ("older_high", "newer_high", "older_low", "newer_low", "expected"),
    [
        (20.0, 22.0, 10.0, 12.0, "HH_HL"),
        (22.0, 20.0, 12.0, 10.0, "LH_LL"),
        (20.0, 22.0, 12.0, 10.0, "mixed"),  # higher high, lower low
        (22.0, 20.0, 10.0, 12.0, "mixed"),  # lower high, higher low
        (20.0, 20.0, 10.0, 12.0, "mixed"),  # equal highs
        (22.0, 20.0, 12.0, 12.0, "mixed"),  # equal lows
    ],
)
def test_market_structure_compares_the_last_two_highs_and_lows(
    older_high: float, newer_high: float, older_low: float, newer_low: float, expected: str
) -> None:
    found = [
        swing(1, "low", older_low),
        swing(3, "high", older_high),
        swing(5, "low", newer_low),
        swing(7, "high", newer_high),
    ]
    assert market_structure(found, 9) == expected


def test_market_structure_uses_the_last_two_confirmed_swings_of_each_kind() -> None:
    found = [
        swing(1, "high", 30.0),  # older than the last two highs: no longer counts
        swing(2, "low", 5.0),
        swing(4, "high", 20.0),
        swing(6, "low", 10.0),
        swing(8, "high", 22.0),
        swing(10, "low", 12.0),
        swing(12, "high", 18.0),  # confirmed at 14
    ]
    assert market_structure(found, 3) == "insufficient"
    assert market_structure(found, 13) == "HH_HL"
    assert market_structure(found, 14) == "mixed"  # lower high, higher low


def test_nearest_levels_below_and_above_the_price() -> None:
    found = [
        swing(1, "high", 120.0),
        swing(2, "low", 90.0),
        swing(4, "high", 110.0),
        swing(6, "low", 95.0),
        swing(8, "high", 105.0),
        swing(10, "low", 99.0),  # confirmed at 12
    ]
    assert nearest_levels(found, 100.0, 11) == (95.0, 105.0)
    assert nearest_levels(found, 100.0, 12) == (99.0, 105.0)
    assert nearest_levels(found, 107.0, 11) == (95.0, 110.0)
    assert nearest_levels(found, 95.0, 11) == (90.0, 105.0)  # a level at the price is not below it
    assert nearest_levels(found, 105.0, 11) == (95.0, 110.0)  # nor above it
    assert nearest_levels(found, 130.0, 11) == (95.0, None)
    assert nearest_levels(found, 80.0, 11) == (None, 105.0)
    assert nearest_levels(found, 100.0, 3) == (None, 120.0)
    assert nearest_levels(found, 100.0, 2) == (None, None)


def test_volume_ratio_against_the_median_of_the_previous_volumes() -> None:
    assert volume_ratio([float(v) for v in range(1, 22)]) == 2.0  # 21 / 10.5, the median of 1 to 20
    assert volume_ratio([100.0, 1.0, 3.0, 2.0, 4.0], 3) == 2.0  # median of 1, 3, 2; the 100 is too old
    assert volume_ratio([1.0, 1.0, 1.0, 50.0], 3) == 50.0  # the last volume is not part of the median


def test_volume_ratio_without_enough_history_or_volume() -> None:
    assert volume_ratio([5.0] * 20) is None
    assert volume_ratio([5.0] * 21) == 1.0
    assert volume_ratio([0.0, 0.0, 7.0, 3.0], 3) is None  # the median of 0, 0, 7 is 0
    assert volume_ratio([], 1) is None
    with pytest.raises(ValueError, match="lookback"):
        volume_ratio([1.0, 2.0], 0)


def test_invalid_swing_parameters_are_rejected() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        swings(HIGHS, LOWS, left=0)
    with pytest.raises(ValueError, match="at least 1"):
        swings(HIGHS, LOWS, right=0)
    with pytest.raises(ValueError, match="same length"):
        swings(HIGHS, LOWS[:-1])


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_no_look_ahead_on_truncated_series(seed: int) -> None:
    highs, lows, closes = random_candles(seed, 300)
    full = swings(highs, lows)
    assert len(full) > 30
    assert sum(1 for a, b in pairwise(highs) if a == b) > 30  # many ties
    for s in full:
        assert s.confirmed_index == s.index + 2
        assert last_swing(full, s.kind, s.confirmed_index - 1) != s
        assert last_swing(full, s.kind, s.confirmed_index) == s
    structures: set[str] = set()
    for t in range(len(highs)):
        seen = swings(highs[: t + 1], lows[: t + 1])
        assert seen == [s for s in full if s.confirmed_index <= t]
        for kind in KINDS:
            assert last_swing(seen, kind, t) == last_swing(full, kind, t)
        assert market_structure(seen, t) == market_structure(full, t)
        assert nearest_levels(seen, closes[t], t) == nearest_levels(full, closes[t], t)
        structures.add(market_structure(full, t))
    assert structures == {"HH_HL", "LH_LL", "mixed", "insufficient"}

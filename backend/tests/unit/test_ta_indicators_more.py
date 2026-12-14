"""SMA, MACD, Bollinger Bands, true range, ATR and EMA200 against TA-Lib 0.8.4 output.

The reference is tests/unit/data/talib_reference_ohlc.json, written by make_talib_reference_ohlc.py from 400
synthetic candles (no third-party market data).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.ta.indicators import atr, bollinger, ema, macd, sma, true_range

REFERENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "data" / "talib_reference_ohlc.json").read_text(encoding="utf-8")
)
OPENS: list[float] = REFERENCE["open"]
HIGHS: list[float] = REFERENCE["high"]
LOWS: list[float] = REFERENCE["low"]
CLOSES: list[float] = REFERENCE["close"]
GAPS = (57, 131, 214, 342)  # candles opening well away from the previous close
FLAT = range(280, 304)  # candles with open = high = low = close = the previous close


def assert_matches_talib(ours: list[float | None], talib: list[float | None]) -> None:
    assert len(ours) == len(talib)
    for index, (mine, theirs) in enumerate(zip(ours, talib, strict=True)):
        if theirs is None:
            assert mine is None, f"value at {index} before TA-Lib's first value"
            continue
        assert mine is not None, f"missing value at {index}"
        assert abs(mine - theirs) <= 1e-9 * abs(theirs), f"index {index}: {mine} != {theirs}"


def test_reference_fixture_is_the_documented_one() -> None:
    assert REFERENCE["talib"] == "0.8.4"
    assert len(CLOSES) == len(OPENS) == len(HIGHS) == len(LOWS) == 400
    for open_, high, low, close in zip(OPENS, HIGHS, LOWS, CLOSES, strict=True):
        assert high >= max(open_, close)
        assert low <= min(open_, close)
    ranges = REFERENCE["trange"]
    # Opening gaps, where the true range comes from the previous close, and a stretch without movement.
    assert all(ranges[i] > HIGHS[i] - LOWS[i] for i in GAPS)
    assert all(ranges[i] == 0.0 for i in FLAT)


@pytest.mark.parametrize(("period", "key"), [(20, "sma20"), (50, "sma50"), (200, "sma200")])
def test_sma_matches_talib_from_the_first_value(period: int, key: str) -> None:
    assert_matches_talib(sma(CLOSES, period), REFERENCE[key])


def test_ema200_matches_talib_from_the_first_value() -> None:
    assert_matches_talib(ema(CLOSES, 200), REFERENCE["ema200"])


def test_macd_matches_talib_from_the_first_value() -> None:
    line, signal, hist = macd(CLOSES, 12, 26, 9)
    assert_matches_talib(line, REFERENCE["macd"])
    assert_matches_talib(signal, REFERENCE["macd_signal"])
    assert_matches_talib(hist, REFERENCE["macd_hist"])


def test_macd_fast_ema_starts_on_the_bar_of_the_slow_one() -> None:
    # The textbook MACD seeds the fast EMA on the first 12 closes; at bar 33 it is still visibly different.
    line = macd(CLOSES)[0][33]
    textbook_fast, slow = ema(CLOSES, 12)[33], ema(CLOSES, 26)[33]
    assert line is not None
    assert textbook_fast is not None
    assert slow is not None
    assert abs(textbook_fast - slow - line) > 1e-3 * abs(line)


def test_macd_signal_period_1_is_the_line() -> None:
    line, signal, hist = macd(CLOSES, 12, 26, 1)
    assert line[24] is None
    assert line[25] is not None
    assert signal == line
    assert hist[25:] == [0.0] * (len(CLOSES) - 25)


def test_bollinger_matches_talib_from_the_first_value() -> None:
    upper, middle, lower = bollinger(CLOSES, 20, 2.0)
    assert_matches_talib(upper, REFERENCE["bb_upper"])
    assert_matches_talib(middle, REFERENCE["bb_middle"])
    assert_matches_talib(lower, REFERENCE["bb_lower"])


def test_bollinger_width_is_zero_exactly_where_talib_has_zero_width() -> None:
    def zero_width(upper: list[float | None], lower: list[float | None]) -> list[int]:
        pairs = enumerate(zip(upper, lower, strict=True))
        return [i for i, (top, bottom) in pairs if top is not None and top == bottom]

    upper, middle, lower = bollinger(CLOSES)
    # The windows of 20 equal closes: candle 279 and the flat candles after it.
    assert zero_width(REFERENCE["bb_upper"], REFERENCE["bb_lower"]) == list(range(298, 304))
    assert zero_width(upper, lower) == list(range(298, 304))
    assert all(upper[i] == middle[i] == lower[i] for i in range(298, 304))


def test_true_range_and_atr_match_talib_from_the_first_value() -> None:
    assert_matches_talib(true_range(HIGHS, LOWS, CLOSES), REFERENCE["trange"])
    assert_matches_talib(atr(HIGHS, LOWS, CLOSES, 14), REFERENCE["atr14"])


def test_sma_by_hand() -> None:
    assert sma([1.0, 2.0, 3.0, 4.0, 5.0], 3) == [None, None, 2.0, 3.0, 4.0]
    assert sma([1.5, 2.5], 1) == [1.5, 2.5]


def test_true_range_and_atr_by_hand() -> None:
    # Candle 1 gaps up from 9.5, candle 3 gaps down from 19, candle 4 stays within its own range.
    highs = [10.0, 12.0, 20.0, 15.0, 12.0]
    lows = [9.0, 11.0, 18.0, 8.0, 6.0]
    closes = [9.5, 11.5, 19.0, 9.0, 10.0]
    assert true_range(highs, lows, closes) == [None, 2.5, 8.5, 11.0, 6.0]
    assert atr(highs, lows, closes, 2) == [None, None, 5.5, 8.25, 7.125]
    assert atr(highs, lows, closes, 1) == true_range(highs, lows, closes)


def test_bollinger_by_hand() -> None:
    upper, middle, lower = bollinger([1.0, 3.0, 2.0, 2.0], 2, 1.5)
    assert middle == [None, 2.0, 2.5, 2.0]
    assert upper == [None, 3.5, 3.25, 2.0]
    assert lower == [None, 0.5, 1.75, 2.0]


def test_first_values_need_exactly_the_lookback() -> None:
    assert sma([1.0, 2.0], 3) == [None, None]
    assert macd([1.0] * 33) == ([None] * 33, [None] * 33, [None] * 33)
    line, signal, hist = macd([float(i % 7) for i in range(34)])
    assert line[33] is not None
    assert signal[33] is not None
    assert hist[33] is not None
    assert bollinger([1.0] * 19) == ([None] * 19, [None] * 19, [None] * 19)
    assert bollinger([1.0] * 20)[1][19] == 1.0
    assert true_range([], [], []) == []
    assert true_range([2.0], [1.0], [1.5]) == [None]
    assert atr([2.0] * 14, [1.0] * 14, [1.5] * 14, 14) == [None] * 14
    assert atr([2.0] * 15, [1.0] * 15, [1.5] * 15, 14)[14] == 1.0


def test_invalid_parameters_are_rejected() -> None:
    with pytest.raises(ValueError, match="period"):
        sma([1.0], 0)
    with pytest.raises(ValueError, match="periods"):
        macd([1.0], 0, 26, 9)
    with pytest.raises(ValueError, match="periods"):
        macd([1.0], 12, 26, 0)
    with pytest.raises(ValueError, match="slow period"):
        macd([1.0], 26, 12, 9)
    with pytest.raises(ValueError, match="period"):
        bollinger([1.0, 2.0], 1)
    with pytest.raises(ValueError, match="period"):
        atr([1.0], [1.0], [1.0], 0)
    with pytest.raises(ValueError, match="same length"):
        true_range([1.0, 2.0], [1.0], [1.0, 2.0])
    with pytest.raises(ValueError, match="same length"):
        atr([1.0], [1.0], [1.0, 2.0], 1)

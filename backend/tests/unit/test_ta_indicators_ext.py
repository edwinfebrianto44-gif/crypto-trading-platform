"""ADX, +DI and -DI against TA-Lib 0.8.4 (tests/unit/data/talib_reference_adx.json, written by
make_talib_reference_adx.py), and the other indicators of app/ta/indicators_ext.py on hand-made series."""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
from pathlib import Path
from typing import Any

import pytest

from app.ta import structure
from app.ta.indicators_ext import (
    adx,
    ema_slope_atr,
    minus_di,
    percentile_rank,
    plus_di,
    realized_vol,
    taker_buy_ratio,
    volume_ratio_series,
)

DATA = Path(__file__).parent / "data"
REFERENCE: dict[str, Any] = json.loads((DATA / "talib_reference_adx.json").read_text(encoding="utf-8"))
PATTERN_SETS: dict[str, dict[str, Any]] = {
    dataset["name"]: dataset
    for dataset in json.loads((DATA / "talib_patterns_reference.json").read_text(encoding="utf-8"))[
        "datasets"
    ]
}
DATASETS: dict[str, dict[str, Any]] = {dataset["name"]: dataset for dataset in REFERENCE["datasets"]}
FUNCTIONS = {"adx": adx, "plus_di": plus_di, "minus_di": minus_di}


def inputs(name: str) -> dict[str, list[float]]:
    """The candles of a dataset; the Binance sets live in talib_patterns_reference.json."""
    dataset = DATASETS[name]
    if "inputs" not in dataset:
        return {key: dataset[key] for key in ("open", "high", "low", "close")}
    source = PATTERN_SETS[name]
    series = {key: source[key] for key in ("open", "high", "low", "close")}
    digest = hashlib.sha256(json.dumps(list(series.values()), separators=(",", ":")).encode()).hexdigest()
    assert digest == dataset["inputs_sha256"], f"{name}: the candles in {dataset['inputs']} changed"
    return series


def ours(name: str, function: str) -> list[float | None]:
    series = inputs(name)
    return FUNCTIONS[function](series["high"], series["low"], series["close"], 14)


def test_reference_fixture_is_the_documented_one() -> None:
    assert REFERENCE["talib"] == "0.8.4"
    assert REFERENCE["talib_c"].startswith("0.8.4 ")
    assert REFERENCE["period"] == 14
    assert REFERENCE["lookback"] == {"ADX": 27, "PLUS_DI": 14, "MINUS_DI": 14}
    sizes = {name: len(dataset["adx"]) for name, dataset in DATASETS.items()}
    assert sizes == {"synthetic": 624, "tiny": 300, "subnormal": 300, "ETHUSDT 1h": 720, "XRPUSDT 1h": 720}
    for name in DATASETS:
        series = inputs(name)
        for open_, high, low, close in zip(*series.values(), strict=True):
            assert low <= min(open_, close) <= max(open_, close) <= high


@pytest.mark.parametrize("name", list(DATASETS))
@pytest.mark.parametrize("function", list(FUNCTIONS))
def test_matches_talib_within_1e9_from_the_first_value(name: str, function: str) -> None:
    mine, theirs = ours(name, function), DATASETS[name][function]
    assert len(mine) == len(theirs)
    for index, (value, expected) in enumerate(zip(mine, theirs, strict=True)):
        if expected is None:
            assert value is None, f"value at {index} before TA-Lib's first value"
            continue
        assert value is not None, f"missing value at {index}"
        assert abs(value - expected) <= 1e-9 * abs(expected), f"index {index}: {value} != {expected}"


def test_the_port_is_bit_identical_to_talib() -> None:
    # Stronger than the 1e-9 above: the same operations in the same order give the same doubles.
    for name in DATASETS:
        for function in FUNCTIONS:
            assert ours(name, function) == DATASETS[name][function], (name, function)


def test_the_fixture_covers_talibs_edge_cases() -> None:
    synthetic = DATASETS["synthetic"]
    # 35 flat candles from the start: the true-range sum is exactly 0, so the DIs are 0 and the first DX
    # values are skipped; the first ADX is then 0.
    assert synthetic["plus_di"][14:35] == [0.0] * 21
    assert synthetic["minus_di"][14:35] == [0.0] * 21
    assert synthetic["adx"][27] == 0.0
    assert max(value for value in synthetic["adx"] if value is not None) > 25
    series = inputs("synthetic")
    equal = [
        i
        for i in range(1, len(series["high"]))
        if series["high"][i] - series["high"][i - 1] == series["low"][i - 1] - series["low"][i] > 0
    ]
    assert len(equal) >= 20  # both directional movements 0
    # Prices near 3e-8: TA-Lib 0.8.4 keeps the index although the true-range sum is below 1e-8.
    tiny = DATASETS["tiny"]
    assert max(inputs("tiny")["high"]) < 1e-7
    assert all(value is not None and value > 0 for value in tiny["plus_di"][14:] + tiny["minus_di"][14:])
    # Prices near 1e-300 and then flat: the true-range sum decays below the smallest normal double, so the
    # DIs become exactly 0 and ADX holds its value.
    subnormal = DATASETS["subnormal"]
    assert subnormal["plus_di"][-20:] == [0.0] * 20
    assert subnormal["minus_di"][-20:] == [0.0] * 20
    assert len(set(subnormal["adx"][-30:])) == 1
    assert subnormal["plus_di"][100] != 0.0


def test_first_values_need_the_lookback() -> None:
    rng = random.Random(1)
    closes = [100 + rng.uniform(-2, 2) for _ in range(40)]
    highs = [c + rng.uniform(0, 1) for c in closes]
    lows = [c - rng.uniform(0, 1) for c in closes]
    values = adx(highs, lows, closes)
    assert values[:27] == [None] * 27
    assert all(value is not None for value in values[27:])
    di = plus_di(highs, lows, closes)
    assert di[:14] == [None] * 14
    assert all(value is not None for value in di[14:])
    assert adx(highs[:27], lows[:27], closes[:27]) == [None] * 27
    assert minus_di(highs[:14], lows[:14], closes[:14]) == [None] * 14
    assert adx([], [], []) == []


def test_adx_by_hand() -> None:
    # Period 2: candle 1 is summed, candle 2 starts the smoothing, candle 3 gives the first ADX.
    highs = [10.0, 11.0, 12.0, 11.0, 13.0]
    lows = [9.0, 10.0, 10.0, 9.0, 11.0]
    closes = [9.5, 10.5, 11.5, 9.5, 12.5]
    # Smoothed +DM 1.5, 0.75, 2.375; -DM 0, 1, 0.5; true range 2.75, 3.875, 5.4375.
    assert plus_di(highs, lows, closes, 2) == pytest.approx(
        [None, None, 100 * 1.5 / 2.75, 100 * 0.75 / 3.875, 100 * 2.375 / 5.4375]
    )
    assert minus_di(highs, lows, closes, 2) == pytest.approx(
        [None, None, 0.0, 100 / 3.875, 100 * 0.5 / 5.4375]
    )
    dx = [100.0, 100 * 0.25 / 1.75, 100 * 1.875 / 2.875]
    first = (dx[0] + dx[1]) / 2
    assert adx(highs, lows, closes, 2) == pytest.approx(
        [None, None, None, first, first - (first - dx[2]) / 2]
    )


def test_invalid_input_is_rejected() -> None:
    with pytest.raises(ValueError, match="period"):
        adx([1.0], [1.0], [1.0], 1)
    with pytest.raises(ValueError, match="same length"):
        plus_di([1.0, 2.0], [1.0], [1.0, 2.0])
    with pytest.raises(ValueError, match="lookback"):
        volume_ratio_series([1.0], 0)
    with pytest.raises(ValueError, match="window"):
        realized_vol([1.0, 2.0], 1)
    with pytest.raises(ValueError, match="same length"):
        taker_buy_ratio([1.0], [])
    with pytest.raises(ValueError, match="lag"):
        ema_slope_atr([1.0], [1.0], 0, lag=0)
    with pytest.raises(ValueError, match="same length"):
        ema_slope_atr([1.0], [], 0)


def test_volume_ratio_series_equals_the_frozen_volume_ratio() -> None:
    rng = random.Random(7)
    volumes = [float(rng.choice((0, 1, 2, 2, 3, 5, 8, 13))) for _ in range(300)]  # ties
    volumes[150:171] = [0.0] * 21  # a zero median for every lookback below
    for lookback in (1, 4, 5, 20):
        series = volume_ratio_series(volumes, lookback)
        assert series == [
            None if i < lookback else structure.volume_ratio(volumes[: i + 1], lookback)
            for i in range(len(volumes))
        ]
        assert any(value is None for value in series[lookback:])  # median 0
        assert any(value is not None for value in series[lookback:])


def test_volume_ratio_series_by_hand() -> None:
    volumes = [1.0, 3.0, 2.0, 4.0, 6.0]
    assert volume_ratio_series(volumes, 3) == [None, None, None, 2.0, 2.0]  # 4 / median(1, 3, 2); 6 / 3
    assert volume_ratio_series(volumes, 2) == [None, None, 1.0, 1.6, 2.0]  # 2 / 2; 4 / 2.5; 6 / 3
    assert volume_ratio_series(volumes[:3], 3) == [None, None, None]


def test_taker_buy_ratio() -> None:
    assert taker_buy_ratio([30.0, None, 5.0, 1.0], [100.0, 50.0, 0.0, None]) == [0.3, None, None, None]


def test_realized_vol() -> None:
    closes = [100.0, 110.0, 99.0, 99.0]
    returns = [math.log(1.1), math.log(0.9), 0.0]
    values = realized_vol(closes, 2)
    assert values[:2] == [None, None]
    assert values[2] == pytest.approx(statistics.stdev(returns[:2]))
    assert values[3] == pytest.approx(statistics.stdev(returns[1:]))
    assert realized_vol([100.0, 0.0, 100.0, 101.0], 2) == [None, None, None, None]
    assert realized_vol([1.0, 2.0, 4.0, 8.0], 3)[3] == pytest.approx(0.0, abs=1e-15)


@pytest.mark.parametrize(
    ("history", "value", "expected"),
    [
        ([1.0, 2.0, 3.0, 4.0], 3.0, 62.5),  # two below, one equal
        ([1.0, 2.0, 3.0, 4.0], 5.0, 100.0),
        ([1.0, 2.0, 3.0, 4.0], 0.5, 0.0),
        ([2.0, 2.0, 2.0], 2.0, 50.0),  # a flat history ranks its own value in the middle
        ([], 1.0, None),
    ],
)
def test_percentile_rank(history: list[float], value: float, expected: float | None) -> None:
    assert percentile_rank(history, value) == expected


def test_ema_slope_atr() -> None:
    ema20: list[float | None] = [None, 1.0, 2.0, 3.0, 4.0, 5.0, 8.0, 7.0]
    atr14: list[float | None] = [None, 1.0, 1.0, 1.0, 1.0, 1.0, 2.0, 1.0]
    assert ema_slope_atr(ema20, atr14, 7) == (8.0 - 1.0) / 2.0  # candles 6 and 1, ATR of candle 6
    assert ema_slope_atr(ema20, atr14, 7, lag=2) == (8.0 - 4.0) / 2.0
    assert ema_slope_atr(ema20, atr14, 6) is None  # needs EMA20 of candle 0
    assert ema_slope_atr(ema20, atr14, 8) is None  # outside the series
    assert ema_slope_atr(ema20, [*atr14[:6], 0.0, 1.0], 7) is None

"""Indicators against TA-Lib 0.8.4 output (tests/unit/data/talib_reference.json, make_talib_reference.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.ta.bars import Bar, dataset_hash, gaps
from app.ta.indicators import ema, rsi

REFERENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "data" / "talib_reference.json").read_text(encoding="utf-8")
)
CLOSES: list[float] = REFERENCE["close"]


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
    assert len(CLOSES) == 400
    assert CLOSES[199] == CLOSES[200] == CLOSES[201]  # a run of unchanged closes is covered


def test_rsi_matches_talib_from_the_first_value() -> None:
    assert_matches_talib(rsi(CLOSES, 14), REFERENCE["rsi14"])


@pytest.mark.parametrize(("period", "key"), [(20, "ema20"), (50, "ema50")])
def test_ema_matches_talib_from_the_first_value(period: int, key: str) -> None:
    assert_matches_talib(ema(CLOSES, period), REFERENCE[key])


def test_short_series_have_no_values() -> None:
    assert rsi([1.0, 2.0, 3.0], 14) == [None, None, None]
    assert ema([1.0, 2.0], 3) == [None, None]


def test_rsi_bounds_and_flat_series() -> None:
    rising = [float(i) for i in range(1, 30)]
    falling = [float(100 - i) for i in range(1, 30)]
    assert rsi(rising, 14)[-1] == 100.0
    assert rsi(falling, 14)[-1] == 0.0
    assert rsi([5.0] * 20, 14)[-1] == 0.0  # TA-Lib's value for a series without movement


def test_invalid_period_is_rejected() -> None:
    with pytest.raises(ValueError, match="period"):
        ema([1.0], 0)
    with pytest.raises(ValueError, match="period"):
        rsi([1.0], 0)


def test_gaps_and_dataset_hash() -> None:
    hour = 3_600_000
    bars = [Bar(0, 1, 2, 0.5, 1.5), Bar(hour, 1.5, 2, 1, 1.8), Bar(3 * hour, 1.8, 2, 1.7, 1.9)]
    assert gaps(bars, hour) == [(hour, 3 * hour)]
    first = dataset_hash([("BTC", bars), ("ETH", bars[:1])])
    assert first == dataset_hash([("ETH", bars[:1]), ("BTC", bars)])  # order of the series does not matter
    changed = [*bars[:2], Bar(3 * hour, 1.8, 2, 1.7, 1.91)]
    assert first != dataset_hash([("BTC", changed), ("ETH", bars[:1])])

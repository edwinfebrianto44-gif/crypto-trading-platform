"""Features from closed candles only, required data, the multi-timeframe note, hashes and JSON safety."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta

import pytest

from app.market.timeframes import Timeframe
from app.paper.config import RunConfig, StrategyParams, code_hash, config_hash
from app.paper.features import (
    Series,
    compute_features,
    max_close_since,
    mtf_summary,
)
from app.repositories.market import dt_to_ms
from app.ta.bars import Bar

T = datetime(2026, 12, 21, 4, tzinfo=UTC)
P = StrategyParams()


def series(timeframe: Timeframe, count: int, *, end: datetime = T, start_price: float = 100.0) -> Series:
    """``count`` closed candles ending at ``end``, rising 0.1% per candle."""
    duration = timedelta(milliseconds=timeframe.duration_ms)
    last_open = end - duration
    bars, volumes = [], []
    for i in range(count):
        opened = last_open - (count - 1 - i) * duration
        price = start_price * 1.001**i
        bars.append(Bar(dt_to_ms(opened), price, price * 1.002, price * 0.998, price * 1.001))
        volumes.append(10.0 + i % 3)
    return Series(timeframe, bars, volumes)


def full(at: datetime = T) -> dict[Timeframe, Series]:
    day_end = at.replace(hour=0)
    return {
        Timeframe.H4: series(Timeframe.H4, 120, end=at),
        Timeframe.D1: series(Timeframe.D1, 90, end=day_end),
        Timeframe.H1: series(Timeframe.H1, 50, end=at),
    }


def test_features_of_closed_candles() -> None:
    found = compute_features("BTC", T, full(), P, entry_time=None)
    assert found.required_ok
    assert found.timeframes["4h"]["trend"] == "up"
    assert found.strategy["close_4h"] == found.timeframes["4h"]["close"]
    assert found.data_cutoff is not None
    assert found.data_cutoff <= T
    assert found.timeframes["5m"] == {"bars": 0}  # optional timeframe missing: no values, no failure


def test_a_candle_that_had_not_closed_is_refused() -> None:
    data = full()
    data[Timeframe.H4] = series(Timeframe.H4, 120, end=T + timedelta(hours=4))
    with pytest.raises(ValueError, match="had not closed"):
        compute_features("BTC", T, data, P, entry_time=None)


def test_missing_or_short_required_data_is_reported() -> None:
    data = full()
    data[Timeframe.H4] = series(Timeframe.H4, 120, end=T - timedelta(hours=4))  # last 4h candle missing
    assert compute_features("BTC", T, data, P, entry_time=None).missing == ["latest_candle:4h"]
    data = full()
    data[Timeframe.D1] = series(Timeframe.D1, 30, end=T.replace(hour=0))
    assert compute_features("BTC", T, data, P, entry_time=None).missing == ["history:1d"]


def test_the_decision_hash_covers_4h_and_1d_only() -> None:
    first = compute_features("BTC", T, full(), P, entry_time=None)
    lower = full()
    lower[Timeframe.H1] = series(Timeframe.H1, 50, end=T, start_price=101.0)
    second = compute_features("BTC", T, lower, P, entry_time=None)
    assert first.inputs_sha256 == second.inputs_sha256
    assert first.all_inputs_sha256 != second.all_inputs_sha256
    higher = full()
    higher[Timeframe.H4] = series(Timeframe.H4, 120, end=T, start_price=100.5)
    assert compute_features("BTC", T, higher, P, entry_time=None).inputs_sha256 != first.inputs_sha256


def test_highest_close_since_entry_counts_candles_closed_after_the_fill() -> None:
    data = series(Timeframe.H4, 10)
    entry = T - timedelta(hours=8) + timedelta(minutes=1)  # filled one minute into the candle before last
    assert max_close_since(data, entry) == data.bars[-1].close
    assert max_close_since(data, None) is None
    assert max_close_since(data, T) is None


@pytest.mark.parametrize(
    ("trends", "note"),
    [
        ({"1d": "up", "4h": "up", "1h": "up", "15m": "up", "5m": "up"}, "aligned_up"),
        ({"1d": "down", "4h": "down", "1h": "up", "15m": "up", "5m": None}, "bounce_in_downtrend"),
        ({"1d": "up", "4h": "up", "1h": "down", "15m": "down", "5m": "neutral"}, "pullback_in_uptrend"),
        ({"1d": "up", "4h": "down", "1h": "neutral", "15m": None, "5m": None}, "higher_timeframes_disagree"),
        ({"1d": "neutral", "4h": "up", "1h": "down", "15m": None, "5m": None}, "unclear"),
    ],
)
def test_multi_timeframe_note(trends: dict[str, str | None], note: str) -> None:
    assert mtf_summary(trends)["note"] == note


def test_features_are_json_safe() -> None:
    found = compute_features("BTC", T, full(), P, entry_time=T - timedelta(hours=20))
    text = json.dumps(found.as_json(), allow_nan=False)
    assert "NaN" not in text
    for value in found.timeframes["4h"].values():
        assert not (isinstance(value, float) and not math.isfinite(value))


def test_config_hash_is_stable_and_follows_every_parameter() -> None:
    config = RunConfig(assets=("BTC", "ETH", "SOL", "BNB", "XRP"))
    again = RunConfig.from_dict(config.as_dict() | {"universe": {"ignored": True}})
    assert config_hash(again) == config_hash(config)
    changed = RunConfig(assets=config.assets, strategy=StrategyParams(stop_atr_multiple=2.5))
    assert config_hash(changed) != config_hash(config)
    assert code_hash() == code_hash()
    assert len(code_hash()) == 64

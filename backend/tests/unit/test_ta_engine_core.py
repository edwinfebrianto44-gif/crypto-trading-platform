"""The TA engine's rows (app/ta/engine_core.py): documented fields, a stable params_hash and no look-ahead."""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.market.timeframes import Timeframe
from app.ta.candles20 import PATTERN_DIRECTION, PATTERN_KIND, TALIB_FUNCTION, detect20, detect20_series
from app.ta.context import CHECK_NAMES, NOT_CLOSED
from app.ta.engine_core import (
    DETECTOR,
    DETECTOR_VERSION,
    TaSignal,
    evaluate_patterns,
    evaluate_regime,
    params_hash,
)
from app.ta.frame import CandleFrame, CandleRow
from app.ta.mtf import confirming_open_time

M5, M15, H1, H4, D1 = Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1
END = int(datetime(2026, 11, 20, tzinfo=UTC).timestamp() * 1000)  # every frame's last candle closes here
COUNTS = {M5: 600, M15: 600, H1: 600, H4: 300, D1: 60}
HISTORY = [0.4 + 0.01 * i for i in range(100)]  # ATR% (1h) history for check 9
PATTERN_KEYS = {
    "pattern", "kind", "talib", "talib_value", "checks", "checks_known", "prior_trend", "warmup", "detector",
    "candle", "indicators", "levels", "regime", "mtf_candle", "repaired",
}  # fmt: skip
REGIME_KEYS = {
    "detector", "state", "adx14", "ema20", "ema50", "atr_pct", "atr_pct_percentile", "volatile", "history",
    "warmup",
}  # fmt: skip


def walk(timeframe: Timeframe, count: int, seed: int) -> CandleFrame:
    rng = random.Random(seed)
    start = END - count * timeframe.duration_ms
    rows: list[CandleRow] = []
    close = 100.0
    for i in range(count):
        open_ = close
        close = open_ * math.exp(rng.gauss(0.0, 0.006))
        high = max(open_, close) * math.exp(abs(rng.gauss(0.0, 0.003)))
        low = min(open_, close) * math.exp(-abs(rng.gauss(0.0, 0.003)))
        volume = rng.uniform(5.0, 50.0)
        quote = volume * close
        rows.append(
            CandleRow(start + i * timeframe.duration_ms, open_, high, low, close, volume, quote, quote / 2)
        )
    return CandleFrame(timeframe, tuple(rows))


FRAMES: dict[Timeframe, CandleFrame] = {
    tf: walk(tf, count, seed) for seed, (tf, count) in enumerate(COUNTS.items())
}


def hit_times(timeframe: Timeframe, first: int, limit: int) -> list[int]:
    """Open times of candles from index ``first`` on that complete at least one pattern."""
    frame = FRAMES[timeframe]
    series = detect20_series(frame.bars())
    found = [frame.rows[i].open_time for i in range(first, len(series)) if series[i]]
    assert len(found) >= limit
    return found[:limit]


def garbage_after(frames: Mapping[Timeframe, CandleFrame], as_of_ms: int) -> dict[Timeframe, CandleFrame]:
    """The frames with every candle that has not closed at ``as_of_ms`` replaced by a wild one."""
    rng = random.Random(as_of_ms)
    out: dict[Timeframe, CandleFrame] = {}
    for timeframe, frame in frames.items():
        rows = []
        for row in frame.rows:
            if row.open_time + timeframe.duration_ms > as_of_ms:
                low = rng.uniform(1.0, 50.0)
                row = replace(
                    row, open=low * 2, high=low * 4, low=low, close=low * 3, volume=rng.uniform(0, 1e6)
                )
            rows.append(row)
        out[timeframe] = CandleFrame(timeframe, tuple(rows))
    return out


def cut_at(frames: Mapping[Timeframe, CandleFrame], as_of_ms: int) -> dict[Timeframe, CandleFrame]:
    return {timeframe: frame.closed_by(as_of_ms) for timeframe, frame in frames.items()}


def patterns_at(timeframe: Timeframe, open_time: int, *, repaired: bool = False) -> list[TaSignal]:
    return evaluate_patterns(1, timeframe, open_time, FRAMES, atr_pct_history_1h=HISTORY, repaired=repaired)


def test_params_hash_is_stable() -> None:
    value = params_hash()
    assert value == params_hash()
    assert re.fullmatch(r"[0-9a-f]{12}", value)
    # Pinned: a change of any detector parameter changes it (and should come with a new DETECTOR_VERSION).
    assert value == "3404978e974a"
    assert (DETECTOR, DETECTOR_VERSION) == ("ta20", 1)


@pytest.mark.parametrize("timeframe", [M5, H1, H4])
def test_pattern_rows_have_the_documented_fields(timeframe: Timeframe) -> None:
    frame = FRAMES[timeframe]
    first = len(frame.rows) - 40
    for open_time in hit_times(timeframe, first, 5):
        index = frame.index_of(open_time)
        assert index is not None
        signals = patterns_at(timeframe, open_time)
        hits = detect20(frame.bars(), index)
        assert [signal.name for signal in signals] == [f"pattern.{hit.pattern.value}" for hit in hits]
        higher, higher_open = confirming_open_time(timeframe, open_time)
        for signal, hit in zip(signals, hits, strict=True):
            assert (signal.market_id, signal.timeframe, signal.open_time_ms) == (
                1,
                timeframe.value,
                open_time,
            )
            assert (signal.detector_version, signal.shadow, signal.params_hash) == (1, True, params_hash())
            assert signal.direction == PATTERN_DIRECTION[hit.pattern]
            context = signal.context
            assert set(context) == PATTERN_KEYS
            json.dumps(context, allow_nan=False)  # stored as jsonb
            assert context["pattern"] == hit.pattern.value
            assert context["kind"] == PATTERN_KIND[hit.pattern]
            assert context["talib"] == TALIB_FUNCTION[hit.pattern]
            assert context["talib_value"] == hit.talib_value
            assert context["detector"] == DETECTOR
            assert list(context["checks"]) == list(CHECK_NAMES)
            states = [check["passed"] for check in context["checks"].values()]
            assert all(set(check) == {"passed", "value", "threshold"} for check in context["checks"].values())
            assert signal.checks_passed == states.count(True)
            assert context["checks_known"] == sum(state is not None for state in states)
            mtf = context["checks"]["mtf"]
            assert mtf["passed"] is None
            assert mtf["value"] == (None if signal.direction == "neutral" else NOT_CLOSED)
            assert context["mtf_candle"] == {"timeframe": higher.value, "open_time": higher_open}
            assert context["warmup"] == {
                "candles": index + 1,
                "stable": index + 1 >= 150,
                "ema200_stable": index + 1 >= 500,
            }
            row = frame.rows[index]
            assert context["candle"] == {
                "open": row.open, "high": row.high, "low": row.low, "close": row.close, "volume": row.volume,
            }  # fmt: skip
            assert context["repaired"] is False
            assert context["regime"]["history"] == len(HISTORY)
            assert context["levels"]["atr_1h"] is not None


def test_no_look_ahead_for_patterns() -> None:
    checked = 0
    for timeframe in (M5, M15, H1, H4):
        frame = FRAMES[timeframe]
        for open_time in hit_times(timeframe, len(frame.rows) // 2, 3):
            as_of = open_time + timeframe.duration_ms
            expected = patterns_at(timeframe, open_time)
            assert expected
            for frames in (garbage_after(FRAMES, as_of), cut_at(FRAMES, as_of)):
                got = evaluate_patterns(1, timeframe, open_time, frames, atr_pct_history_1h=HISTORY)
                assert got == expected
            checked += 1
    assert checked == 12


def test_candle_without_patterns_gives_no_rows() -> None:
    frame = FRAMES[H1]
    bars = frame.bars()
    quiet = next(i for i in range(300, len(bars)) if not detect20(bars, i))
    assert patterns_at(H1, frame.rows[quiet].open_time) == []


def test_repaired_and_daily_patterns() -> None:
    open_time = hit_times(H1, 500, 1)[0]
    rows = patterns_at(H1, open_time, repaired=True)
    assert rows
    assert all(row.context["repaired"] is True for row in rows)
    daily = hit_times(D1, 20, 1)[0]
    rows = patterns_at(D1, daily)
    assert rows
    assert all(row.context["mtf_candle"] is None for row in rows)


def test_pattern_errors() -> None:
    open_time = FRAMES[H1].rows[-1].open_time
    with pytest.raises(ValueError, match="no 4h frame"):
        evaluate_patterns(1, H4, open_time, {H1: FRAMES[H1]}, atr_pct_history_1h=[])
    with pytest.raises(ValueError, match="no 1h candle"):
        patterns_at(H1, open_time + 1)
    with pytest.raises(ValueError, match="holds 4h candles"):
        evaluate_patterns(1, H1, open_time, {H1: FRAMES[H4]}, atr_pct_history_1h=[])


@pytest.mark.parametrize("timeframe", [H1, H4, D1])
def test_regime_rows(timeframe: Timeframe) -> None:
    frame = FRAMES[timeframe]
    history = [0.5] * 50
    assert evaluate_regime(1, timeframe, frame.rows[48].open_time, frame, atr_pct_history=history) is None
    last = len(frame.rows) - 1
    for index in (49, (49 + last) // 2, last):
        open_time = frame.rows[index].open_time
        signal = evaluate_regime(7, timeframe, open_time, frame, atr_pct_history=history)
        assert signal is not None
        context = signal.context
        assert set(context) == REGIME_KEYS
        json.dumps(context, allow_nan=False)
        assert signal.name == f"regime.{context['state']}"
        assert context["state"] in {"trend_up", "trend_down", "range", "transition"}
        direction = {"trend_up": "bullish", "trend_down": "bearish"}.get(context["state"], "neutral")
        assert (signal.market_id, signal.timeframe, signal.open_time_ms) == (7, timeframe.value, open_time)
        assert (signal.direction, signal.checks_passed, signal.shadow) == (direction, 0, True)
        assert (signal.detector_version, signal.params_hash) == (DETECTOR_VERSION, params_hash())
        assert context["warmup"] == {"candles": index + 1, "stable": index + 1 >= 150}
        assert context["history"] == 50
        # Later candles never change the row.
        as_of = open_time + timeframe.duration_ms
        later = garbage_after({timeframe: frame}, as_of)[timeframe]
        assert evaluate_regime(7, timeframe, open_time, later, atr_pct_history=history) == signal
        assert (
            evaluate_regime(7, timeframe, open_time, frame.upto(open_time), atr_pct_history=history) == signal
        )


def test_regime_errors() -> None:
    frame = FRAMES[H1]
    with pytest.raises(ValueError, match="no 1h candle"):
        evaluate_regime(1, H1, frame.rows[-1].open_time + 1, frame, atr_pct_history=[])
    with pytest.raises(ValueError, match="holds 1h candles"):
        evaluate_regime(1, H4, frame.rows[-1].open_time, frame, atr_pct_history=[])

"""Phase 2 reproduction: the harness's engulfing and RSI, counts on a synthetic series built to know them, and
the original harness's results on a recorded month (es_repro_reference.json, make_es_repro_reference.py).

The real run (12 verified monthly files from data.binance.vision, n 126 / 24 hits) needs the network and is
not a unit test.
"""

from __future__ import annotations

import dataclasses
import json
import math
import random
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app.research.binance_vision import month_files, parse_checksum, parse_klines_zip, verify
from app.research.es_repro import (
    CODE_VERSION,
    EXPECTED,
    EXPECTED_ALL,
    EXPECTED_BASELINE,
    PHASE2,
    PHASE2_COSTS,
    dataset_problems,
    harness_bullish_engulfing,
    harness_rsi,
    harness_signals,
    mismatches,
    reproduce,
)
from app.research.events import outcome_at
from app.research.stats import Summary, summarize, wilson
from app.ta.bars import Bar
from app.ta.indicators import rsi

M15 = 15 * 60_000
DATA = Path(__file__).parent / "data" / "research"
SUMMARY_FIELDS = {
    "hit_rate": "hit_rate",
    "wilson_lo": "wilson_lo",
    "wilson_hi": "wilson_hi",
    "mean_net": "mean",
    "median_net": "median",
    "profit_factor": "profit_factor",
}


def ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def test_phase2_spec_is_the_documented_harness() -> None:
    assert (PHASE2.symbol, PHASE2.interval, PHASE2.start, PHASE2.end) == (
        "BTCUSDT",
        "15m",
        date(2025, 12, 1),
        date(2026, 12, 1),
    )
    assert (PHASE2.split_at, PHASE2.rsi_period, PHASE2.rsi_max, PHASE2.horizon, PHASE2.warmup) == (
        date(2026, 8, 1),
        14,
        35.0,
        4,
        200,
    )
    assert PHASE2_COSTS.as_dict() == {"name": "phase2", "fee": 0.001, "slippage": 0.0005, "sell_tax": 0.0}
    assert dict(EXPECTED) == {"all": (126, 24), "in_sample": (87, 15), "out_of_sample": (39, 9)}
    assert len(month_files(PHASE2.symbol, PHASE2.interval, PHASE2.start, PHASE2.end)) == 12
    assert CODE_VERSION.endswith("es_repro v1")


def test_a_flat_year_has_the_phase2_candle_count_and_baseline_size() -> None:
    bars = [Bar(ms(PHASE2.start) + i * M15, 100.0, 100.0, 100.0, 100.0) for i in range(35_040)]
    assert dataset_problems(bars) == []
    results = reproduce(bars)
    assert results["all"].n == 0
    assert results["baseline"].n == EXPECTED_BASELINE[0]  # every candle after the warm-up with an exit
    assert results["baseline"].hits == 0  # costs make an unchanged price a loss


def bar(i: int, o: float, c: float) -> Bar:
    return Bar(i * M15, o, max(o, c) + 0.25, min(o, c) - 0.25, c)


@pytest.mark.parametrize(
    ("prev", "cur", "expected"),
    [
        ((10.0, 9.0), (9.0, 10.5), True),  # opens at the previous close, closes above the previous open
        ((10.0, 9.0), (8.5, 10.0), True),  # closes exactly at the previous open
        ((10.0, 9.0), (9.0, 10.0), False),  # bodies equal: body t must be larger
        ((10.0, 9.0), (9.1, 10.5), False),  # opens above the previous close
        ((10.0, 9.0), (8.0, 9.9), False),  # closes below the previous open
        ((9.0, 10.0), (8.0, 11.0), False),  # previous candle bullish
        ((10.0, 10.0), (9.0, 11.0), False),  # previous candle without a body
        ((10.0, 9.0), (11.0, 11.0), False),  # current candle without a body
    ],
)
def test_harness_engulfing_conditions(
    prev: tuple[float, float], cur: tuple[float, float], expected: bool
) -> None:
    assert harness_bullish_engulfing([bar(0, *prev), bar(1, *cur)]) == [False, expected]


def test_harness_rsi_is_wilder_rsi() -> None:
    rng = random.Random(20261214)
    closes = [100.0]
    for _ in range(399):
        closes.append(closes[-1] * math.exp(rng.gauss(0.0, 0.01)))
    mine, frozen = harness_rsi(closes), rsi(closes)
    assert mine[:14] == [None] * 14
    assert all(
        a is not None and b is not None and abs(a - b) < 1e-9
        for a, b in zip(mine[14:], frozen[14:], strict=True)
    )
    # Where the two formulas differ: no change at all (harness 50, TA-Lib 0) and no losses (both 100).
    assert harness_rsi([5.0] * 20)[14:] == [50.0] * 6
    assert harness_rsi([float(i) for i in range(20)])[19] == 100.0
    assert harness_rsi([1.0] * 14) == [None] * 14


class Candles:
    """Builds 15m candles: falling candles drive RSI down, engulfing candles at chosen places."""

    def __init__(self) -> None:
        self.pairs: list[tuple[float, float]] = []
        self.price = 1000.0

    def down(self, count: int) -> None:
        for _ in range(count):
            self.pairs.append((self.price, self.price - 1.0))
            self.price -= 1.0

    def up(self, count: int, *, gap: float = 0.0) -> None:
        """Rising candles; ``gap`` opens the first one above the previous close (then it is no engulfing)."""
        self.price += gap
        for _ in range(count):
            self.pairs.append((self.price, self.price + 2.0))
            self.price += 2.0

    def engulf(self) -> int:
        prev_open, prev_close = self.pairs[-1]
        assert prev_close < prev_open
        self.pairs.append((prev_close, prev_open + 0.5))
        self.price = prev_open + 0.5
        return len(self.pairs) - 1

    def bars(self, start: int) -> list[Bar]:
        return [
            Bar(start + i * M15, o, max(o, c) + 0.25, min(o, c) - 0.25, c)
            for i, (o, c) in enumerate(self.pairs)
        ]


# Three days of 15m candles; the split is at the start of day 3 (index 192).
SYNTHETIC = dataclasses.replace(
    PHASE2, start=date(2026, 1, 1), end=date(2026, 1, 4), split_at=date(2026, 1, 3), warmup=40
)


def synthetic() -> tuple[list[Bar], dict[str, int]]:
    c = Candles()
    marks: dict[str, int] = {}
    c.down(30)
    marks["warmup"] = c.engulf()  # RSI low, but inside the 40-candle warm-up
    c.down(30)
    marks["a_hit"] = c.engulf()
    c.up(4)  # +8 by the exit close: a hit after costs
    c.down(30)
    marks["b_miss"] = c.engulf()
    c.down(30)
    c.up(6, gap=0.25)
    c.down(1)
    marks["high_rsi"] = c.engulf()  # after a rally: RSI above 35
    c.down(54)
    marks["f_miss"] = c.engulf()  # in-sample by its signal time although its exit is after the split
    c.down(2)
    marks["c_hit"] = c.engulf()  # first candle of day 3
    c.up(4)
    c.down(30)
    marks["d_miss"] = c.engulf()
    c.down(1)
    marks["e_miss"] = c.engulf()  # two candles after d: overlapping events both count
    c.down(56)
    marks["no_exit"] = c.engulf()  # only one candle after it
    c.down(1)
    return c.bars(ms(SYNTHETIC.start)), marks


def test_synthetic_series_has_the_intended_shape() -> None:
    bars, marks = synthetic()
    assert len(bars) == 288
    assert dataset_problems(bars, SYNTHETIC) == []
    assert (marks["c_hit"], marks["f_miss"], marks["no_exit"]) == (192, 189, 286)
    flags = harness_bullish_engulfing(bars)
    assert [i for i, flag in enumerate(flags) if flag] == sorted(marks.values())
    values = harness_rsi([b.close for b in bars])
    assert all((v := values[i]) is not None and v < 35 for name, i in marks.items() if name != "high_rsi")
    high = values[marks["high_rsi"]]
    assert high is not None
    assert high > 35


def test_reproduce_counts_on_a_series_with_known_events() -> None:
    bars, marks = synthetic()
    signals = harness_signals(bars, SYNTHETIC)
    assert signals == sorted(
        marks[k] for k in ("a_hit", "b_miss", "f_miss", "c_hit", "d_miss", "e_miss", "no_exit")
    )
    results = reproduce(bars, spec=SYNTHETIC)
    assert {key: (s.n, s.hits) for key, s in results.items() if key != "baseline"} == {
        "all": (6, 2),
        "in_sample": (3, 1),
        "out_of_sample": (3, 1),
    }
    # Every candle from the warm-up on whose exit candle exists, with the harness's cost formula.
    s, f = PHASE2_COSTS.slippage, PHASE2_COSTS.fee
    nets = [
        bars[i + 4].close * (1 - s) * (1 - f) / (bars[i + 1].open * (1 + s) * (1 + f)) - 1.0
        for i in range(40, len(bars) - 4)
    ]
    assert (results["baseline"].n, results["baseline"].hits) == (len(bars) - 40 - 4, sum(v > 0 for v in nets))
    a = marks["a_hit"]
    expected_a = bars[a + 4].close * (1 - s) * (1 - f) / (bars[a + 1].open * (1 + s) * (1 + f)) - 1.0
    assert expected_a > 0
    assert results["all"].mean == pytest.approx(
        sum(
            bars[i + 4].close * (1 - s) * (1 - f) / (bars[i + 1].open * (1 + s) * (1 + f)) - 1.0
            for i in signals[:-1]
        )
        / 6
    )


def test_dataset_problems_name_gaps_and_wrong_bounds() -> None:
    bars, _ = synthetic()
    problems = dataset_problems(bars[:100] + bars[101:], SYNTHETIC)
    assert problems == [
        "287 candles, expected 288",
        f"1 gaps or out-of-order candles, first after {bars[99].open_time}",
    ]
    assert dataset_problems(bars[1:], SYNTHETIC)[0].startswith("first candle opens at")
    assert dataset_problems([], SYNTHETIC) == ["no candles"]


def phase2_like() -> dict[str, Summary]:
    lo, hi = wilson(24, 126) or (0.0, 0.0)
    every = Summary(126, 24, 24 / 126, lo, hi, EXPECTED_ALL["mean"], -0.0031, 0.13)
    assert (every.wilson_lo, every.wilson_hi) == (
        pytest.approx(EXPECTED_ALL["wilson_lo"], abs=1e-15),
        pytest.approx(EXPECTED_ALL["wilson_hi"], abs=1e-15),
    )
    return {
        "all": every,
        "in_sample": dataclasses.replace(every, n=87, hits=15),
        "out_of_sample": dataclasses.replace(every, n=39, hits=9),
        "baseline": dataclasses.replace(every, n=34_836, hits=5_698),
    }


def test_mismatches_compare_counts_and_the_headline_numbers() -> None:
    results = phase2_like()
    assert mismatches(results) == []
    changed = dict(results)
    changed["out_of_sample"] = summarize([0.01] * 9 + [-0.01] * 31)
    changed["all"] = dataclasses.replace(results["all"], mean=-0.0034)
    del changed["baseline"]
    assert mismatches(changed) == [
        "out_of_sample: n 40, hits 9; Phase 2: n 39, hits 9",
        "baseline: missing",
        "all mean: -0.0034; Phase 2: -0.0033678057937085943",
    ]


# The last Phase 2 month alone, split at its middle; the reference is the original numpy harness on this zip.
NOVEMBER = dataclasses.replace(
    PHASE2, start=date(2026, 11, 1), end=date(2026, 12, 1), split_at=date(2026, 11, 16)
)


def test_recorded_month_matches_the_original_harness() -> None:
    name = "BTCUSDT-15m-2026-11.zip"
    data = (DATA / name).read_bytes()
    verify(data, parse_checksum((DATA / f"{name}.CHECKSUM").read_text(encoding="ascii"), name))
    reference = json.loads((DATA / "es_repro_reference.json").read_text(encoding="utf-8"))
    assert reference["source"] == name
    assert reference["split_ms"] == ms(NOVEMBER.split_at)
    bars = [row.bar() for row in parse_klines_zip(data)]
    assert len(bars) == reference["candles"] == 2880
    assert dataset_problems(bars, NOVEMBER) == []

    signals = harness_signals(bars, NOVEMBER)
    assert signals == reference["signals"] == reference["outcome_indices"]
    nets = []
    for i in signals:
        result = outcome_at(bars, i, NOVEMBER.horizon, NOVEMBER.costs)
        assert result is not None
        nets.append(result.ret_net)
    assert nets == pytest.approx(reference["net"], rel=1e-12, abs=0.0)

    results = reproduce(bars, spec=NOVEMBER)
    assert set(results) == {"all", "in_sample", "out_of_sample", "baseline"}
    for key, found in results.items():
        wanted = reference[key]
        assert (found.n, found.hits) == (wanted["n"], wanted["hits"]), key
        for field, attribute in SUMMARY_FIELDS.items():
            # numpy sums in another order than math.fsum: means may differ in the last digits.
            assert getattr(found, attribute) == pytest.approx(wanted[field], rel=1e-9, abs=0.0), (key, field)
    assert {key: (results[key].n, results[key].hits) for key in ("all", "in_sample", "out_of_sample")} == {
        "all": (11, 4),
        "in_sample": (9, 3),
        "out_of_sample": (2, 1),
    }

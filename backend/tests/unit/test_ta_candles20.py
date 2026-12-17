"""The 20 candlestick patterns of app/ta/candles20.py: the 16 TA-Lib forms against TA-Lib 0.8.4 output
(tests/unit/data/talib_patterns20_reference.json, written by make_talib_patterns20_reference.py), the four own
patterns on hand-built candles, the pattern tables, and detect20 against detect20_series."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.ta import candles20, patterns
from app.ta.bars import Bar
from app.ta.candles20 import (
    OWN_MIN_INDEX,
    PATTERN_DIRECTION,
    PATTERN_KIND,
    TALIB_FUNCTION,
    TALIB_FUNCTIONS,
    TALIB_LOOKBACK,
    TWEEZER_RANGE_CANDLES,
    TWEEZER_TOLERANCE,
    Hit20,
    Pattern20,
    detect20,
    detect20_series,
    talib_outputs,
)

DATA = Path(__file__).parent / "data"
REFERENCE: dict[str, Any] = json.loads((DATA / "talib_patterns20_reference.json").read_text(encoding="utf-8"))
# The candles of the datasets reused from talib_patterns_reference.json (REFERENCE has only TA-Lib's output).
INPUTS: dict[str, dict[str, Any]] = {
    dataset["name"]: dataset
    for dataset in json.loads((DATA / "talib_patterns_reference.json").read_text(encoding="utf-8"))[
        "datasets"
    ]
}
DATASETS: dict[str, dict[str, Any]] = {dataset["name"]: dataset for dataset in REFERENCE["datasets"]}
WINDOWS: list[dict[str, Any]] = REFERENCE["windows"]
BINANCE = ("BTCUSDT 1h", "ETHUSDT 1h", "SOLUSDT 1h", "BNBUSDT 1h", "XRPUSDT 1h", "BTCUSDT 15m")
# Every candle set with TA-Lib's output: the datasets and the 5m Binance windows.
CASES: dict[str, dict[str, Any]] = DATASETS | {
    f"5m {window['symbol']} {window['first_open_time']} {window['form']}": window for window in WINDOWS
}
REAL = [*BINANCE, *(name for name in CASES if name.startswith("5m "))]

SPEC_TABLE: dict[str, tuple[str, str, str | None]] = {  # SPEC §B.4: kind, direction, TA-Lib function
    "doji": ("neutral", "neutral", "CDLDOJI"),
    "spinning_top": ("neutral", "neutral", "CDLSPINNINGTOP"),
    "hammer": ("reversal", "bullish", "CDLHAMMER"),
    "hanging_man": ("reversal", "bearish", "CDLHANGINGMAN"),
    "inverted_hammer": ("reversal", "bullish", "CDLINVERTEDHAMMER"),
    "shooting_star": ("reversal", "bearish", "CDLSHOOTINGSTAR"),
    "bullish_engulfing": ("reversal", "bullish", "CDLENGULFING"),
    "bearish_engulfing": ("reversal", "bearish", "CDLENGULFING"),
    "piercing_line": ("reversal", "bullish", "CDLPIERCING"),
    "dark_cloud_cover": ("reversal", "bearish", "CDLDARKCLOUDCOVER"),
    "morning_star": ("reversal", "bullish", "CDLMORNINGSTAR"),
    "evening_star": ("reversal", "bearish", "CDLEVENINGSTAR"),
    "three_white_soldiers": ("reversal", "bullish", "CDL3WHITESOLDIERS"),
    "three_black_crows": ("reversal", "bearish", "CDL3BLACKCROWS"),
    "rising_three_methods": ("continuation", "bullish", "CDLRISEFALL3METHODS"),
    "falling_three_methods": ("continuation", "bearish", "CDLRISEFALL3METHODS"),
    "inside_bar": ("neutral", "neutral", None),
    "outside_bar": ("neutral", "neutral", None),
    "tweezer_bottom": ("reversal", "bullish", None),
    "tweezer_top": ("reversal", "bearish", None),
}
TALIB_FORMS = [pattern for pattern in Pattern20 if TALIB_FUNCTION[pattern] is not None]
OWN = [pattern for pattern in Pattern20 if TALIB_FUNCTION[pattern] is None]
# The forms of the six functions of the frozen detector, by its (pattern, direction).
FROZEN_FORMS: dict[tuple[patterns.Pattern, str], Pattern20] = {
    (patterns.Pattern.DOJI, "neutral"): Pattern20.DOJI,
    (patterns.Pattern.HAMMER, "bullish"): Pattern20.HAMMER,
    (patterns.Pattern.SHOOTING_STAR, "bearish"): Pattern20.SHOOTING_STAR,
    (patterns.Pattern.ENGULFING, "bullish"): Pattern20.BULLISH_ENGULFING,
    (patterns.Pattern.ENGULFING, "bearish"): Pattern20.BEARISH_ENGULFING,
    (patterns.Pattern.MORNING_STAR, "bullish"): Pattern20.MORNING_STAR,
    (patterns.Pattern.EVENING_STAR, "bearish"): Pattern20.EVENING_STAR,
}
# The function each tie-trap family of the generator tests.
TRAP_FUNCTION = {
    "spinning": "CDLSPINNINGTOP",
    "hanging": "CDLHANGINGMAN",
    "inverted": "CDLINVERTEDHAMMER",
    "piercing": "CDLPIERCING",
    "dark": "CDLDARKCLOUDCOVER",
    "soldiers": "CDL3WHITESOLDIERS",
    "crows": "CDL3BLACKCROWS",
    "methods": "CDLRISEFALL3METHODS",
}
# TA-Lib hits the fixture must hold at least per form, so that a regenerated fixture keeps covering all 16.
MIN_SYNTHETIC_HITS = 12  # in synthetic20
MIN_REAL_HITS = 10  # over the six Binance sets and the 5m windows

Key = tuple[Pattern20, int, int]  # pattern, index, TA-Lib value


@cache
def candles(name: str) -> list[Bar]:
    case = CASES[name]
    source = INPUTS[name] if "inputs" in case else case
    start = source["first_open_time"]
    step = source.get("interval_ms", REFERENCE["windows_source"]["interval_ms"])
    rows = zip(source["open"], source["high"], source["low"], source["close"], strict=True)
    return [Bar(start + i * step, o, h, low, c) for i, (o, h, low, c) in enumerate(rows)]


def talib_forms(case: dict[str, Any]) -> set[Key]:
    """The 16 forms in TA-Lib's output; two forms share a function and are told apart by its sign."""
    keys: set[Key] = set()
    for pattern in TALIB_FORMS:
        direction = PATTERN_DIRECTION[pattern]
        for index, value in case["signals"][TALIB_FUNCTION[pattern]]:
            if direction == "neutral" or (value > 0) is (direction == "bullish"):
                keys.add((pattern, index, value))
    # Every TA-Lib hit is exactly one form: no function reports a sign its forms do not have.
    assert len(keys) == sum(len(pairs) for pairs in case["signals"].values())
    return keys


def our_forms(bars: Sequence[Bar]) -> set[Key]:
    return {
        (hit.pattern, hit.index, hit.talib_value)
        for hits in detect20_series(bars)
        for hit in hits
        if hit.talib_value is not None
    }


def has(pattern: Pattern20, bars: Sequence[Bar], index: int) -> bool:
    return pattern in {hit.pattern for hit in detect20(bars, index)}


def test_reference_fixture_is_the_documented_one() -> None:
    assert REFERENCE["talib"] == "0.8.4"
    assert REFERENCE["talib_c"].startswith("0.8.4 ")
    parameters = REFERENCE["parameters"]
    assert list(parameters) == list(TALIB_FUNCTIONS)
    assert (
        parameters["CDLDARKCLOUDCOVER"]
        == {"penetration": candles20.DARK_CLOUD_PENETRATION}
        == {"penetration": 0.5}
    )
    assert parameters["CDLMORNINGSTAR"] == parameters["CDLEVENINGSTAR"] == {"penetration": 0.3}
    assert list(DATASETS) == ["synthetic20", "synthetic", *BINANCE]
    assert len(DATASETS["synthetic20"]["close"]) == 3000
    for name in ("synthetic", *BINANCE):  # TA-Lib's output was computed from exactly these candles
        source = INPUTS[name]
        prices = [source["open"], source["high"], source["low"], source["close"]]
        digest = hashlib.sha256(json.dumps(prices, separators=(",", ":")).encode()).hexdigest()
        assert DATASETS[name]["inputs_sha256"] == digest, name
    assert len(CASES) == len(DATASETS) + len(WINDOWS)
    assert len(REFERENCE["windows_source"]["files"]) == 10  # 5 symbols x 2 months
    hit_index = REFERENCE["windows_source"]["hit_index"]
    for window in WINDOWS:
        assert len(window["close"]) == 24
        function, value = window["form"].split()
        assert [hit_index, int(value)] in window["signals"][function]
    for case in CASES.values():
        for function, pairs in case["signals"].items():
            assert Counter(str(value) for _, value in pairs) == case["counts"][function]


def test_lookbacks_are_talibs() -> None:
    assert list(TALIB_LOOKBACK) == list(TALIB_FUNCTIONS)
    assert dict(TALIB_LOOKBACK) == REFERENCE["lookback"]


@pytest.mark.parametrize("name", list(CASES))
def test_the_14_functions_match_talib(name: str) -> None:
    outputs = talib_outputs(candles(name))
    assert list(outputs) == list(TALIB_FUNCTIONS)
    theirs = CASES[name]["signals"]
    disagreements = {
        function: sorted({(i, v) for i, v in enumerate(values) if v} ^ {(i, v) for i, v in theirs[function]})
        for function, values in outputs.items()
    }
    assert disagreements == {function: [] for function in TALIB_FUNCTIONS}


@pytest.mark.parametrize("name", list(CASES))
def test_the_16_forms_match_talib(name: str) -> None:
    different = our_forms(candles(name)) ^ talib_forms(CASES[name])
    disagreements = {
        pattern: sorted(key[1:] for key in different if key[0] is pattern) for pattern in TALIB_FORMS
    }
    assert disagreements == {pattern: [] for pattern in TALIB_FORMS}


def test_the_fixture_covers_every_form() -> None:
    synthetic = Counter(pattern for pattern, _, _ in talib_forms(DATASETS["synthetic20"]))
    real = Counter(pattern for name in REAL for pattern, _, _ in talib_forms(CASES[name]))
    for pattern in TALIB_FORMS:
        assert synthetic[pattern] >= MIN_SYNTHETIC_HITS, pattern
        assert real[pattern] >= MIN_REAL_HITS, pattern
    values = {
        (function, value) for case in CASES.values() for function, n in case["counts"].items() for value in n
    }
    assert {("CDLENGULFING", v) for v in ("80", "-80", "100", "-100")} <= values  # equal ends of the bodies
    assert {("CDLSPINNINGTOP", "100"), ("CDLSPINNINGTOP", "-100")} <= values  # both colours


def test_tie_traps_decide_as_talib() -> None:
    """A measure exactly on its threshold: TA-Lib's verdict (< or <=) is the one recorded for the trap."""
    synthetic = DATASETS["synthetic20"]
    ties = {name: index for name, index in synthetic["traps"].items() if not name.startswith("fma ")}
    assert len(ties) == 41
    assert set(ties) == set(synthetic["tie_verdicts"])
    outputs = talib_outputs(candles("synthetic20"))
    for name, index in ties.items():
        function = TRAP_FUNCTION[name.split()[0]]
        talib = {i: v for i, v in synthetic["signals"][function]}.get(index, 0)
        assert talib == synthetic["tie_verdicts"][name], name
        assert outputs[function][index] == talib, name
    verdicts = Counter(bool(value) for value in synthetic["tie_verdicts"].values())
    assert verdicts[True] >= 3  # ties that pass (>=, <=, a doji counted white) ...
    assert verdicts[False] >= 30  # ... and ties that fail (strict comparisons)


def test_multiply_add_traps_tell_separate_from_fused(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the 24 multiply-add traps a fused price -/+ factor x average decides otherwise than TA-Lib."""
    traps = {name: i for name, i in DATASETS["synthetic20"]["traps"].items() if name.startswith("fma ")}
    assert len(traps) == 24
    bars = candles("synthetic20")
    separate = talib_outputs(bars)

    def fused_plus(price: float, setting: tuple[int, float], total: float) -> float:
        period, factor = setting
        return float(Fraction(price) + Fraction(factor) * Fraction(total / period))

    def fused_minus(price: float, setting: tuple[int, float], total: float) -> float:
        period, factor = setting
        return float(Fraction(price) - Fraction(factor) * Fraction(total / period))

    monkeypatch.setattr(candles20, "_plus", fused_plus)
    monkeypatch.setattr(candles20, "_minus", fused_minus)
    fused = talib_outputs(bars)
    for name, index in traps.items():
        function = "CDLHANGINGMAN" if name.startswith("fma hanging") else "CDL3WHITESOLDIERS"
        assert fused[function][index] != separate[function][index], name


def test_detect20_is_the_series_element_and_reads_no_later_candle() -> None:
    bars = candles("synthetic20")
    series = detect20_series(bars)
    rare = [i for i, hits in enumerate(series) if any(hit.pattern in TALIB_FORMS[8:] for hit in hits)]
    traps = DATASETS["synthetic20"]["traps"].values()
    edges = {0, 1, 4, 5, 9, 10, 11, 12, 13, 14, len(bars) - 1}
    for index in sorted(edges | set(traps) | set(rare[::8])):
        assert detect20(bars, index) == series[index], index
    for cut in (0, 11, 14, 1049, 2046, len(bars) - 1):
        assert detect20(bars[: cut + 1], cut) == series[cut], cut
        assert detect20_series(bars[: cut + 1]) == series[: cut + 1], cut
    hit_index = REFERENCE["windows_source"]["hit_index"]
    for name in REAL[len(BINANCE) :]:
        window = candles(name)
        assert detect20(window, hit_index) == detect20_series(window)[hit_index], name


def test_every_hit_is_well_formed() -> None:
    order = list(Pattern20)
    for name in ("synthetic20", "BTCUSDT 15m"):
        for i, hits in enumerate(detect20_series(candles(name))):
            assert [hit.pattern for hit in hits] == sorted((hit.pattern for hit in hits), key=order.index)
            for hit in hits:
                assert hit.index == i
                assert hit.direction == PATTERN_DIRECTION[hit.pattern]
                assert (hit.talib_value is None) is (TALIB_FUNCTION[hit.pattern] is None)


def test_detect20_rejects_an_index_outside_the_candles() -> None:
    bars = candles("synthetic20")[:20]
    for index in (-1, 20):
        with pytest.raises(IndexError, match="outside"):
            detect20(bars, index)


def test_the_six_frozen_functions_come_from_patterns_detect_series(monkeypatch: pytest.MonkeyPatch) -> None:
    bars = candles("synthetic20")
    frozen = patterns.detect_series(bars, atrs=None)
    calls: list[object] = []
    original = patterns.detect_series

    def spy(bars_: Sequence[Bar], *, atrs: Sequence[float | None] | None) -> list[list[patterns.PatternHit]]:
        calls.append(atrs)
        return original(bars_, atrs=atrs)

    monkeypatch.setattr(patterns, "detect_series", spy)
    series = detect20_series(bars)
    detect20(bars, 100)
    assert calls == [None, None]
    six = set(FROZEN_FORMS.values())
    for i, hits in enumerate(series):
        assert {hit.pattern for hit in hits if hit.pattern in six} == {
            FROZEN_FORMS[hit.name, hit.direction] for hit in frozen[i]
        }, i
    monkeypatch.setattr(patterns, "detect_series", lambda bars_, *, atrs: [[] for _ in bars_])
    silenced = {hit.pattern for hits in detect20_series(bars) for hit in hits}
    assert silenced == set(Pattern20) - six


def test_the_tables_cover_the_20_patterns() -> None:
    assert [pattern.value for pattern in Pattern20] == list(SPEC_TABLE)
    for pattern in Pattern20:
        row = (PATTERN_KIND[pattern], PATTERN_DIRECTION[pattern], TALIB_FUNCTION[pattern])
        assert row == SPEC_TABLE[pattern.value], pattern
    assert set(PATTERN_KIND) == set(PATTERN_DIRECTION) == set(TALIB_FUNCTION) == set(Pattern20)
    assert len(TALIB_FUNCTIONS) == 14
    assert set(TALIB_FUNCTIONS) == {function for function in TALIB_FUNCTION.values() if function}
    assert (
        list(OWN_MIN_INDEX)
        == OWN
        == [
            Pattern20.INSIDE_BAR,
            Pattern20.OUTSIDE_BAR,
            Pattern20.TWEEZER_BOTTOM,
            Pattern20.TWEEZER_TOP,
        ]
    )


def own_reference(bars: Sequence[Bar], i: int) -> set[Pattern20]:
    """The four own patterns of SPEC §B.4, written out plainly."""
    out: set[Pattern20] = set()
    bar, prev = bars[i], bars[i - 1]
    if i >= 1 and bar.high < prev.high and bar.low > prev.low:
        out.add(Pattern20.INSIDE_BAR)
    if i >= 1 and bar.high > prev.high and bar.low < prev.low:
        out.add(Pattern20.OUTSIDE_BAR)
    if i >= 5:
        tolerance = 0.05 * (sum(b.high - b.low for b in bars[i - 5 : i]) / 5)
        if prev.close < prev.open and bar.close > bar.open and abs(bar.low - prev.low) <= tolerance:
            out.add(Pattern20.TWEEZER_BOTTOM)
        if prev.close > prev.open and bar.close < bar.open and abs(bar.high - prev.high) <= tolerance:
            out.add(Pattern20.TWEEZER_TOP)
    return out


@pytest.mark.parametrize("name", ["synthetic20", "synthetic", *BINANCE])
def test_own_patterns_follow_their_definition_on_the_fixture_candles(name: str) -> None:
    bars = candles(name)
    for i, hits in enumerate(detect20_series(bars)):
        assert {hit.pattern for hit in hits if hit.pattern in OWN} == own_reference(bars, i), i


# Inside and outside bars after a candle from 98 to 102.
PREV = Bar(0, 100.0, 102.0, 98.0, 101.0)


@pytest.mark.parametrize(
    ("high", "low", "inside", "outside"),
    [
        (101.5, 98.5, True, False),
        (102.0, 98.5, False, False),  # the same high
        (101.5, 98.0, False, False),  # the same low
        (102.0, 98.0, False, False),  # the same range
        (102.5, 97.5, False, True),
        (102.0, 97.5, False, False),  # the same high
        (102.5, 98.0, False, False),  # the same low
        (102.5, 98.5, False, False),  # higher high, higher low
        (101.5, 97.5, False, False),  # lower high, lower low
    ],
)
def test_inside_and_outside_bar(high: float, low: float, inside: bool, outside: bool) -> None:
    bars = [PREV, Bar(1, 100.5, high, low, 100.0)]
    assert has(Pattern20.INSIDE_BAR, bars, 1) is inside
    assert has(Pattern20.OUTSIDE_BAR, bars, 1) is outside
    hits = [hit for hit in detect20(bars, 1) if hit.pattern in OWN]
    expected = [p for p, on in ((Pattern20.INSIDE_BAR, inside), (Pattern20.OUTSIDE_BAR, outside)) if on]
    assert hits == [Hit20(pattern, "neutral", 1, None) for pattern in expected]
    assert detect20([bars[1]], 0) == []  # no previous candle


# Tweezers: candles of range 2.5 before the second candle make the tolerance 0.05 x 2.5 = 0.125.
STEP = 2.0**-10


def flat(ranges: Sequence[float]) -> list[Bar]:
    return [Bar(i, 100.0, 100.0 + r / 2, 100.0 - r / 2, 100.0) for i, r in enumerate(ranges)]


def bottom(
    low: float,
    *,
    first: tuple[float, float] = (101.0, 99.5),
    second: tuple[float, float] = (99.5, 100.75),
    ranges: Sequence[float] = (2.5,) * 4,
) -> list[Bar]:
    """Flat candles of the given ranges, a candle from 101.5 to 99 (range 2.5) and one with the given low."""
    before = flat(ranges)
    n = len(before)
    return [*before, Bar(n, first[0], 101.5, 99.0, first[1]), Bar(n + 1, second[0], 101.0, low, second[1])]


def top(
    high: float,
    *,
    first: tuple[float, float] = (99.5, 101.0),
    second: tuple[float, float] = (101.0, 99.75),
    ranges: Sequence[float] = (2.5,) * 4,
) -> list[Bar]:
    """Flat candles of the given ranges, a candle from 101.5 to 99 (range 2.5) and one with the given high."""
    before = flat(ranges)
    n = len(before)
    return [*before, Bar(n, first[0], 101.5, 99.0, first[1]), Bar(n + 1, second[0], high, 99.5, second[1])]


def test_tweezer_settings() -> None:
    assert TWEEZER_TOLERANCE == 0.05
    assert TWEEZER_RANGE_CANDLES == 5
    assert OWN_MIN_INDEX[Pattern20.TWEEZER_BOTTOM] == OWN_MIN_INDEX[Pattern20.TWEEZER_TOP] == 5
    assert TWEEZER_TOLERANCE * 2.5 == 0.125  # the edges below are exact


@pytest.mark.parametrize(
    ("bars", "expected"),
    [
        (bottom(99.0), True),  # equal lows
        (bottom(99.125), True),  # 0.125 apart: on the tolerance
        (bottom(98.875), True),
        (bottom(99.125 + STEP), False),  # just beyond it
        (bottom(98.875 - STEP), False),
        (bottom(99.0, first=(100.0, 100.0)), False),  # the first candle is not bearish (close == open)
        (bottom(99.0, first=(99.5, 101.0)), False),  # ... or bullish
        (bottom(99.0, second=(100.0, 100.0)), False),  # the second is not bullish (close == open)
        (bottom(99.0, second=(100.75, 99.5)), False),  # ... or bearish
        (bottom(99.140625, ranges=(5.0, 2.5, 2.5, 2.5)), True),  # t-5 counts: mean 3, tolerance 0.15
        (bottom(99.140625, ranges=(50.0, 2.5, 2.5, 2.5, 2.5)), False),  # t-6 does not: tolerance 0.125
        (bottom(99.0, ranges=(2.5, 2.5, 2.5)), False),  # only four candles before the second
    ],
)
def test_tweezer_bottom(bars: list[Bar], expected: bool) -> None:
    index = len(bars) - 1
    assert has(Pattern20.TWEEZER_BOTTOM, bars, index) is expected
    assert not has(Pattern20.TWEEZER_TOP, bars, index)
    if expected:
        assert Hit20(Pattern20.TWEEZER_BOTTOM, "bullish", index, None) in detect20_series(bars)[index]


@pytest.mark.parametrize(
    ("bars", "expected"),
    [
        (top(101.5), True),  # equal highs
        (top(101.375), True),  # 0.125 apart: on the tolerance
        (top(101.625), True),
        (top(101.375 - STEP), False),  # just beyond it
        (top(101.625 + STEP), False),
        (top(101.5, first=(100.0, 100.0)), False),  # the first candle is not bullish (close == open)
        (top(101.5, first=(101.0, 99.5)), False),  # ... or bearish
        (top(101.5, second=(100.0, 100.0)), False),  # the second is not bearish (close == open)
        (top(101.5, second=(99.75, 101.0)), False),  # ... or bullish
        (top(101.359375, ranges=(5.0, 2.5, 2.5, 2.5)), True),  # t-5 counts: mean 3, tolerance 0.15
        (top(101.359375, ranges=(50.0, 2.5, 2.5, 2.5, 2.5)), False),  # t-6 does not: tolerance 0.125
        (top(101.5, ranges=(2.5, 2.5, 2.5)), False),  # only four candles before the second
    ],
)
def test_tweezer_top(bars: list[Bar], expected: bool) -> None:
    index = len(bars) - 1
    assert has(Pattern20.TWEEZER_TOP, bars, index) is expected
    assert not has(Pattern20.TWEEZER_BOTTOM, bars, index)
    if expected:
        assert Hit20(Pattern20.TWEEZER_TOP, "bearish", index, None) in detect20_series(bars)[index]

"""Candlestick patterns against TA-Lib 0.8.4 output (tests/unit/data/talib_patterns_reference.json, written by
make_talib_patterns_reference.py), plus the pin bar, the context checks and the no-look-ahead rule."""

from __future__ import annotations

import json
import random
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.market.timeframes import Timeframe
from app.ta import patterns
from app.ta.bars import Bar
from app.ta.patterns import (
    MIN_PRIOR_CANDLES,
    ContextChecks,
    Direction,
    Pattern,
    PatternHit,
    context_checks,
    detect,
    detect_series,
    passed_count,
)

REFERENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "data" / "talib_patterns_reference.json").read_text(encoding="utf-8")
)
DATASETS: dict[str, dict[str, Any]] = {dataset["name"]: dataset for dataset in REFERENCE["datasets"]}
TALIB_FUNCTIONS = {
    Pattern.DOJI: "CDLDOJI",
    Pattern.HAMMER: "CDLHAMMER",
    Pattern.SHOOTING_STAR: "CDLSHOOTINGSTAR",
    Pattern.ENGULFING: "CDLENGULFING",
    Pattern.MORNING_STAR: "CDLMORNINGSTAR",
    Pattern.EVENING_STAR: "CDLEVENINGSTAR",
}
# TA-Lib hits the fixture must hold at least, so that a regenerated fixture keeps covering every pattern and
# direction. The synthetic candles are built for this; the Binance candles have fewer stars.
MIN_SYNTHETIC_HITS = {
    (Pattern.DOJI, "neutral"): 500,
    (Pattern.HAMMER, "bullish"): 150,
    (Pattern.SHOOTING_STAR, "bearish"): 100,
    (Pattern.ENGULFING, "bullish"): 200,
    (Pattern.ENGULFING, "bearish"): 200,
    (Pattern.MORNING_STAR, "bullish"): 60,
    (Pattern.EVENING_STAR, "bearish"): 50,
}
MIN_BINANCE_HITS = 20  # per pattern, over the six Binance sets

Key = tuple[Pattern, str, int]  # pattern, direction, index


@cache
def candles(name: str) -> list[Bar]:
    dataset = DATASETS[name]
    rows = zip(dataset["open"], dataset["high"], dataset["low"], dataset["close"], strict=True)
    start, step = dataset["first_open_time"], dataset["interval_ms"]
    return [Bar(start + i * step, o, h, low, c) for i, (o, h, low, c) in enumerate(rows)]


def talib_hits(dataset: dict[str, Any]) -> set[Key]:
    hits: set[Key] = set()
    for pattern, function in TALIB_FUNCTIONS.items():
        for index, value in dataset["signals"][function]:
            direction = "neutral" if pattern is Pattern.DOJI else "bullish" if value > 0 else "bearish"
            hits.add((pattern, direction, index))
    return hits


def our_hits(name: str) -> set[Key]:
    return {
        (hit.name, hit.direction, hit.index)
        for hits in detect_series(candles(name), atrs=None)
        for hit in hits
    }


def trailing_atr(bars: list[Bar], period: int = 14) -> list[float | None]:
    """Mean high-low range of the last ``period`` candles up to each one: a stand-in for ATR14."""
    out: list[float | None] = [None] * len(bars)
    for i in range(period - 1, len(bars)):
        out[i] = sum(bar.high - bar.low for bar in bars[i - period + 1 : i + 1]) / period
    return out


def random_candles(rng: random.Random, count: int, after: Bar) -> list[Bar]:
    out: list[Bar] = []
    price = after.close
    for i in range(count):
        close = price * (1 + rng.uniform(-0.03, 0.03))
        high = max(price, close) * (1 + rng.uniform(0.0, 0.02))
        low = min(price, close) * (1 - rng.uniform(0.0, 0.02))
        out.append(Bar(after.open_time + (i + 1) * 3_600_000, price, high, low, close))
        price = close
    return out


def test_reference_fixture_is_the_documented_one() -> None:
    assert REFERENCE["talib"] == "0.8.4"
    assert REFERENCE["talib_c"].startswith("0.8.4 ")
    assert (
        REFERENCE["parameters"]["CDLMORNINGSTAR"]
        == REFERENCE["parameters"]["CDLEVENINGSTAR"]
        == {"penetration": 0.3}
    )
    sizes = {name: len(dataset["close"]) for name, dataset in DATASETS.items()}
    assert sizes == {
        "synthetic": 3000,
        "BTCUSDT 1h": 1464,
        "ETHUSDT 1h": 720,
        "SOLUSDT 1h": 720,
        "BNBUSDT 1h": 720,
        "XRPUSDT 1h": 720,
        "BTCUSDT 15m": 2880,
    }
    for dataset in DATASETS.values():
        for function, pairs in dataset["signals"].items():
            assert Counter(str(value) for _, value in pairs) == dataset["counts"][function]


@pytest.mark.parametrize("name", list(DATASETS))
def test_every_pattern_matches_talib(name: str) -> None:
    different = our_hits(name) ^ talib_hits(DATASETS[name])
    disagreements = {
        pattern: sorted({key[2] for key in different if key[0] is pattern}) for pattern in TALIB_FUNCTIONS
    }
    assert disagreements == {pattern: [] for pattern in TALIB_FUNCTIONS}


def test_the_fixture_covers_every_pattern_and_direction() -> None:
    synthetic = Counter((pattern, direction) for pattern, direction, _ in talib_hits(DATASETS["synthetic"]))
    for case, minimum in MIN_SYNTHETIC_HITS.items():
        assert synthetic[case] >= minimum, case
    # Engulfing with one equal end of the bodies (TA-Lib's +-80) is reported like a full one.
    assert {"80", "-80", "100", "-100"} <= set(DATASETS["synthetic"]["counts"]["CDLENGULFING"])
    binance = Counter(
        pattern for name in DATASETS if name != "synthetic" for pattern, _, _ in talib_hits(DATASETS[name])
    )
    for pattern in TALIB_FUNCTIONS:
        assert binance[pattern] >= MIN_BINANCE_HITS, pattern


def test_min_prior_candles_are_talib_lookbacks() -> None:
    assert list(MIN_PRIOR_CANDLES) == list(Pattern)
    assert {TALIB_FUNCTIONS[pattern]: MIN_PRIOR_CANDLES[pattern] for pattern in TALIB_FUNCTIONS} == REFERENCE[
        "lookback"
    ]
    assert MIN_PRIOR_CANDLES[Pattern.PIN_BAR] == 0


def test_nothing_is_reported_before_the_lookback() -> None:
    varied = [Bar(i, 100.0, 101.0 + i % 3, 99.0, 100.5) for i in range(12)]
    doji = Bar(99, 100.0, 101.0, 99.0, 100.0)
    for index in range(12):
        names = [hit.name for hit in detect([*varied[:index], doji], index, atr=None)]
        assert (Pattern.DOJI in names) is (index >= MIN_PRIOR_CANDLES[Pattern.DOJI]), index
    black, white = Bar(0, 101.0, 101.5, 99.5, 100.0), Bar(1, 99.5, 102.0, 99.0, 101.5)
    assert detect([black, white], 1, atr=None) == []
    assert detect([black, black, white], 2, atr=None) == [PatternHit(Pattern.ENGULFING, "bullish", 2)]


def test_the_fixture_tells_exact_arithmetic_from_simpler_code(monkeypatch: pytest.MonkeyPatch) -> None:
    synthetic = DATASETS["synthetic"]
    bars, dojis = candles("synthetic"), {index for index, _ in synthetic["signals"]["CDLDOJI"]}
    # Flat candles after ten flat ones: TA-Lib's running total of ranges is exactly 0 after ordinary candles
    # (a doji) and a rounding error below 0 after the crashes (no doji). Exact sums would give two dojis.
    calm = [i for i in range(10, len(bars)) if all(bar.high == bar.low for bar in bars[i - 10 : i + 1])]
    assert {i in dojis for i in calm} == {True, False}
    # CDLMORNINGSTAR without its fused multiply-add misses some of the fixture's stars.
    monkeypatch.setattr(patterns, "_fma", lambda a, b, c: a * b + c)
    assert any(key[0] is Pattern.MORNING_STAR for key in our_hits("synthetic") ^ talib_hits(synthetic))


def test_future_candles_never_change_earlier_hits() -> None:
    bars = candles("synthetic")
    atrs = trailing_atr(bars)
    full = detect_series(bars, atrs=atrs)
    assert {hit.name for hits in full for hit in hits} == set(Pattern)
    with_hits = [i for i, hits in enumerate(full) if hits]
    rng = random.Random(20261214)
    for cut in sorted({0, 10, 11, 12, len(bars) - 1, *with_hits[::150]}):
        prefix = bars[: cut + 1]
        assert detect_series(prefix, atrs=atrs[: cut + 1]) == full[: cut + 1]
        future = random_candles(rng, 40, bars[cut])
        appended = detect_series([*prefix, *future], atrs=[*atrs[: cut + 1], *trailing_atr(future)])
        assert appended[: cut + 1] == full[: cut + 1], cut


def test_detect_reads_only_the_candles_up_to_index() -> None:
    bars = candles("synthetic")
    atrs = trailing_atr(bars)
    full = detect_series(bars, atrs=atrs)
    with_hits = [i for i, hits in enumerate(full) if hits]
    for index in sorted({0, 9, 10, 11, 12, len(bars) - 1, *with_hits[::40]}):
        assert detect(bars, index, atr=atrs[index]) == full[index], index
        assert detect(bars[: index + 1], index, atr=atrs[index]) == full[index], index


def test_detect_rejects_an_index_outside_the_candles() -> None:
    bars = candles("synthetic")[:20]
    for index in (-1, 20):
        with pytest.raises(IndexError, match="outside"):
            detect(bars, index, atr=None)
    with pytest.raises(ValueError, match="ATR"):
        detect_series(bars, atrs=[1.0] * 19)


# Pin bars: high 102 and low 99 give a range of 3, so the thresholds are a body of 1 and a wick of 2.
@pytest.mark.parametrize(
    ("bar", "atr", "expected"),
    [
        (Bar(0, 101.0, 102.0, 99.0, 102.0), 3.0, "bullish"),  # body 1, lower wick 2, range = ATR
        (Bar(0, 102.0, 102.0, 99.0, 101.0), 3.0, "bullish"),  # the body's colour does not matter
        (Bar(0, 100.0, 102.0, 99.0, 99.0), 3.0, "bearish"),  # body 1, upper wick 2
        (Bar(0, 101.5, 102.0, 99.0, 101.5), 2.0, "bullish"),  # no body at all
        (Bar(0, 100.99, 102.0, 99.0, 102.0), 3.0, None),  # lower wick 1.99, body 1.01
        (Bar(0, 100.4, 102.0, 99.0, 100.6), 3.0, None),  # two long wicks, neither 2/3
        (Bar(0, 101.0, 102.0, 99.0, 102.0), 3.01, None),  # range below ATR
        (Bar(0, 101.0, 102.0, 99.0, 102.0), None, None),  # no ATR
        (Bar(0, 100.0, 100.0, 100.0, 100.0), 0.0, None),  # no range
    ],
)
def test_pin_bar(bar: Bar, atr: float | None, expected: Direction | None) -> None:
    hits = detect([bar], 0, atr=atr)  # needs no earlier candle
    assert hits == ([] if expected is None else [PatternHit(Pattern.PIN_BAR, expected, 0)])


def test_hits_follow_the_pattern_order() -> None:
    before = [Bar(i, 100.0, 101.0 + i % 3, 99.0, 100.5) for i in range(10)]
    long_legged = Bar(10, 101.5, 102.0, 99.0, 101.5)  # a doji and a bullish pin bar at once
    assert detect([*before, long_legged], 10, atr=2.0) == [
        PatternHit(Pattern.DOJI, "neutral", 10),
        PatternHit(Pattern.PIN_BAR, "bullish", 10),
    ]


# Context checks: the candle spans 100 to 102 and closes at 101.5; ATR 2 makes every 0.5 x ATR band 1 wide.
BAR = Bar(0, 101.0, 102.0, 100.0, 101.5)


def checks(direction: Direction, **inputs: Any) -> ContextChecks:
    pattern = Pattern.DOJI if direction == "neutral" else Pattern.ENGULFING
    arguments: dict[str, Any] = {
        "bar": BAR,
        "trend": None,
        "volume_ratio": None,
        "support": None,
        "resistance": None,
        "atr": 2.0,
        "timeframe": "1h",
    }
    return context_checks(PatternHit(pattern, direction, 0), **(arguments | inputs))


@pytest.mark.parametrize(
    ("direction", "inputs", "expected"),
    [
        ("bullish", {"trend": "down"}, True),
        ("bullish", {"trend": "up", "support": 99.0}, True),  # low 100 is 1 (0.5 x ATR) above support
        ("bullish", {"trend": "up", "support": 100.5}, True),  # the wick went through support, close above
        ("bullish", {"trend": "up", "support": 98.5}, False),  # low 1.5 above support
        ("bullish", {"trend": "neutral", "support": 102.0}, False),  # closed below support
        ("bullish", {"trend": "up"}, None),  # support unknown
        ("bullish", {"trend": "up", "support": 99.0, "atr": None}, None),
        ("bullish", {"support": 99.0}, True),  # trend unknown, but the level is enough
        ("bullish", {"support": 98.5}, None),
        ("bearish", {"trend": "up"}, True),
        ("bearish", {"trend": "down", "resistance": 103.0}, True),  # high 102 is 1 below resistance
        ("bearish", {"trend": "down", "resistance": 101.75}, True),  # the wick went through, close below
        ("bearish", {"trend": "down", "resistance": 103.5}, False),
        ("bearish", {"trend": "neutral", "resistance": 101.0}, False),  # closed above resistance
        ("bearish", {"trend": "down"}, None),
        ("neutral", {"trend": "down", "support": 99.0, "resistance": 103.0}, None),
    ],
)
def test_in_trend_position(direction: Direction, inputs: dict[str, Any], expected: bool | None) -> None:
    assert checks(direction, **inputs)["in_trend_position"] is expected


@pytest.mark.parametrize(
    ("direction", "inputs", "expected"),
    [
        ("bullish", {"support": 99.0}, True),  # low 100 = support + 0.5 x ATR
        ("bullish", {"support": 101.0}, True),  # support inside the candle
        ("bullish", {"support": 103.0}, True),  # high 102 = support - 0.5 x ATR
        ("bullish", {"support": 98.75}, False),
        ("bullish", {"support": 103.25}, False),
        ("bullish", {"support": 99.0, "atr": None}, None),
        ("bullish", {"resistance": 101.0}, None),  # a bullish pattern looks at support only
        ("bearish", {"resistance": 103.0}, True),
        ("bearish", {"resistance": 103.25, "support": 101.0}, False),  # and a bearish one at resistance
        ("neutral", {"support": 95.0, "resistance": 102.5}, True),  # a doji at either level
        ("neutral", {"support": 95.0, "resistance": 105.0}, False),
        ("neutral", {"resistance": 102.5}, True),
        ("neutral", {"resistance": 105.0}, None),
    ],
)
def test_near_level(direction: Direction, inputs: dict[str, Any], expected: bool | None) -> None:
    assert checks(direction, **inputs)["near_level"] is expected


@pytest.mark.parametrize(("ratio", "expected"), [(1.2, True), (3.0, True), (1.19, False), (None, None)])
def test_volume_confirmed(ratio: float | None, expected: bool | None) -> None:
    assert checks("bullish", volume_ratio=ratio)["volume_confirmed"] is expected


@pytest.mark.parametrize(
    ("timeframe", "expected"),
    [("5m", False), ("15m", False), (Timeframe.M15, False), ("1h", True), ("4h", True), ("1d", True)],
)
def test_timeframe_ok(timeframe: str, expected: bool) -> None:
    assert checks("bearish", timeframe=timeframe)["timeframe_ok"] is expected


@pytest.mark.parametrize(("atr", "expected"), [(4.0, True), (4.5, False), (None, None)])
def test_volatility_ok(atr: float | None, expected: bool | None) -> None:
    assert checks("neutral", atr=atr)["volatility_ok"] is expected  # range 2 against 0.5 x ATR


def test_all_checks_together_and_their_count() -> None:
    result = checks("bullish", trend="down", volume_ratio=1.5, support=99.0, timeframe="15m")
    assert result == {
        "in_trend_position": True,
        "volume_confirmed": True,
        "near_level": True,
        "timeframe_ok": False,
        "volatility_ok": True,
    }
    assert list(result) == [
        "in_trend_position",
        "volume_confirmed",
        "near_level",
        "timeframe_ok",
        "volatility_ok",
    ]
    assert passed_count(result) == 4
    assert passed_count(checks("neutral", atr=None)) == 1  # only the timeframe; None does not count


def test_context_checks_reject_unknown_trends_and_timeframes() -> None:
    with pytest.raises(ValueError, match="trend"):
        checks("bullish", trend="sideways")
    with pytest.raises(ValueError, match="15min"):
        checks("bullish", timeframe="15min")

"""The nine context checks (app/ta/context.py, SPEC §B.4): each one True, False and None (unknown or n/a),
the counts, the warm-up flag and the indicator set."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from app.market.timeframes import Timeframe
from app.ta import indicators
from app.ta.candles20 import PATTERN_DIRECTION, Hit20, Pattern20
from app.ta.context import (
    CHECK_NAMES,
    NOT_CLOSED,
    SIZE_PATTERNS,
    STABLE_CANDLES,
    ContextResult,
    IndicatorSet,
    evaluate_context,
    indicators_for,
    mtf_check,
)
from app.ta.frame import CandleFrame, CandleRow
from app.ta.indicators_ext import adx, taker_buy_ratio, volume_ratio_series
from app.ta.levels import Level, LevelSet

P = Pattern20
H1 = Timeframe.H1
T0 = int(datetime(2026, 11, 2, tzinfo=UTC).timestamp() * 1000)
N = 8
AT = N - 1  # the evaluated candle
SERIES = (
    "rsi14",
    "macd_hist",
    "ema20",
    "ema50",
    "ema200",
    "atr14",
    "adx14",
    "volume_ratio20",
    "taker_buy_ratio",
)
ATR = {AT: 2.0}


def candle(open_: float = 100.0, high: float = 101.0, low: float = 99.0, close: float = 100.0) -> CandleRow:
    return CandleRow(0, open_, high, low, close, 1.0, None, None)


def frame_with(last: CandleRow, count: int = N) -> CandleFrame:
    rows = [
        CandleRow(T0 + i * H1.duration_ms, 100.0, 101.0, 99.0, 100.0, 1.0, None, None) for i in range(count)
    ]
    rows[-1] = replace(last, open_time=rows[-1].open_time)
    return CandleFrame(H1, tuple(rows))


def indicator_set(count: int = N, **values: dict[int, float]) -> IndicatorSet:
    lists: dict[str, list[float | None]] = {name: [None] * count for name in SERIES}
    for name, by_index in values.items():
        for index, value in by_index.items():
            lists[name][index] = value
    return IndicatorSet(bars=count, **lists)


def level_set(support: float | None = None, resistance: float | None = None) -> LevelSet:
    def level(price: float | None, kind: Any) -> Level | None:
        return None if price is None else Level(price, kind, 1, 1.0, ("pivot_p",), 0)

    return LevelSet(
        100.0, 2.0, level(support, "support"), None, level(resistance, "resistance"), None, None, None, ()
    )


def evaluate(
    pattern: Pattern20,
    *,
    last: CandleRow | None = None,
    levels: LevelSet | None = None,
    percentile: float | None = None,
    **values: dict[int, float],
) -> ContextResult:
    hit = Hit20(pattern, PATTERN_DIRECTION[pattern], AT, None)
    return evaluate_context(
        hit,
        frame_with(last or candle()),
        AT,
        ind=indicator_set(**values),
        levels=levels or level_set(),
        regime_percentile=percentile,
    )


def passed(name: str, pattern: Pattern20, **kwargs: Any) -> bool | None:
    return evaluate(pattern, **kwargs).checks[name].passed


@pytest.mark.parametrize(
    ("pattern", "kwargs", "expected"),
    [
        (P.HAMMER, {"last": candle(low=99.9), "levels": level_set(support=99.0), "atr14": ATR}, True),
        (
            P.HAMMER,
            {"last": candle(low=100.0), "levels": level_set(support=99.0), "atr14": ATR},
            True,
        ),  # 0.5 ATR
        (P.HAMMER, {"last": candle(low=100.5), "levels": level_set(support=99.0), "atr14": ATR}, False),
        (P.HAMMER, {"levels": level_set(resistance=101.0), "atr14": ATR}, None),  # no support
        (P.HAMMER, {"levels": level_set(support=99.0)}, None),  # no ATR
        (
            P.SHOOTING_STAR,
            {"last": candle(high=101.6), "levels": level_set(resistance=101.0), "atr14": ATR},
            True,
        ),
        (
            P.SHOOTING_STAR,
            {"last": candle(high=103.0), "levels": level_set(resistance=101.0), "atr14": ATR},
            False,
        ),
        (P.DOJI, {"levels": level_set(support=90.0, resistance=101.5), "atr14": ATR}, True),  # either level
        (P.DOJI, {"levels": level_set(support=90.0, resistance=110.0), "atr14": ATR}, False),
        (P.DOJI, {"levels": level_set(support=90.0), "atr14": ATR}, None),
    ],
)
def test_near_sr(pattern: Pattern20, kwargs: dict[str, Any], expected: bool | None) -> None:
    assert passed("near_sr", pattern, **kwargs) is expected


def test_near_sr_value_is_the_distance_in_atr() -> None:
    check = evaluate(P.HAMMER, last=candle(low=99.9), levels=level_set(support=99.0), atr14=ATR).checks[
        "near_sr"
    ]
    assert check.value == pytest.approx(0.45)
    assert check.threshold == "|low - support| <= 0.5 ATR"


def slope(value: float) -> dict[str, dict[int, float]]:
    """EMA20 and ATR so that (EMA20[t-1] - EMA20[t-6]) / ATR14[t-1] = value."""
    return {"ema20": {AT - 6: 10.0, AT - 1: 10.0 + 2.0 * value}, "atr14": {AT - 1: 2.0}}


@pytest.mark.parametrize(
    ("pattern", "value", "expected", "trend"),
    [
        (P.HAMMER, -0.5, True, "down"),  # a bullish reversal needs a downtrend
        (P.HAMMER, -0.49, False, "flat"),
        (P.HAMMER, 1.0, False, "up"),
        (P.SHOOTING_STAR, 0.5, True, "up"),
        (P.SHOOTING_STAR, -1.0, False, "down"),
        (P.RISING_THREE_METHODS, 0.7, True, "up"),  # a continuation needs its own direction
        (P.RISING_THREE_METHODS, -0.7, False, "down"),
        (P.FALLING_THREE_METHODS, -0.7, True, "down"),
        (P.FALLING_THREE_METHODS, 0.0, False, "flat"),
        (P.INSIDE_BAR, -1.0, None, "down"),  # neutral: n/a
    ],
)
def test_prior_trend(pattern: Pattern20, value: float, expected: bool | None, trend: str) -> None:
    result = evaluate(pattern, **slope(value))
    assert result.checks["prior_trend"].passed is expected
    assert result.checks["prior_trend"].value == pytest.approx(value)
    assert result.prior_trend == trend


def test_prior_trend_unknown_without_ema() -> None:
    result = evaluate(P.HAMMER, atr14={AT - 1: 2.0})
    assert result.checks["prior_trend"].passed is None
    assert result.prior_trend is None


@pytest.mark.parametrize(
    ("pattern", "ratio", "expected"),
    [(P.HAMMER, 1.5, True), (P.HAMMER, 1.49, False), (P.HAMMER, None, None), (P.DOJI, 2.0, True)],
)
def test_volume(pattern: Pattern20, ratio: float | None, expected: bool | None) -> None:
    values = {} if ratio is None else {"volume_ratio20": {AT: ratio}}
    assert passed("volume", pattern, **values) is expected


@pytest.mark.parametrize(
    ("pattern", "previous", "value", "expected"),
    [
        (P.HAMMER, None, 40.0, True),
        (P.HAMMER, 34.0, 41.0, True),  # rising from below 35
        (P.HAMMER, 35.0, 41.0, False),
        (P.HAMMER, 30.0, 29.0, True),  # falling, but at most 40
        (P.HAMMER, None, 41.0, None),  # the turn is unknown
        (P.HAMMER, 30.0, None, None),
        (P.SHOOTING_STAR, None, 60.0, True),
        (P.SHOOTING_STAR, 66.0, 59.0, True),  # falling from above 65
        (P.SHOOTING_STAR, 65.0, 59.0, False),
        (P.SHOOTING_STAR, 70.0, 71.0, True),
        (P.DOJI, 30.0, 20.0, None),
    ],
)
def test_rsi(pattern: Pattern20, previous: float | None, value: float | None, expected: bool | None) -> None:
    rsi = {index: v for index, v in ((AT - 1, previous), (AT, value)) if v is not None}
    assert passed("rsi", pattern, rsi14=rsi) is expected


@pytest.mark.parametrize(
    ("pattern", "previous", "value", "expected"),
    [
        (P.HAMMER, 1.0, 1.5, True),
        (P.HAMMER, 1.0, 1.0, False),
        (P.HAMMER, None, 1.0, None),
        (P.BEARISH_ENGULFING, 1.0, 0.5, True),
        (P.BEARISH_ENGULFING, -1.0, 0.5, False),
        (P.DOJI, 1.0, 2.0, None),
    ],
)
def test_macd(pattern: Pattern20, previous: float | None, value: float | None, expected: bool | None) -> None:
    hist = {index: v for index, v in ((AT - 1, previous), (AT, value)) if v is not None}
    assert passed("macd", pattern, macd_hist=hist) is expected


@pytest.mark.parametrize(
    ("pattern", "kwargs", "expected"),
    [
        (P.HAMMER, {"last": candle(close=100.0), "ema50": {AT: 99.0}, "atr14": ATR}, True),  # EMA50 + 0.5 ATR
        (P.HAMMER, {"last": candle(close=100.1), "ema50": {AT: 99.0}, "atr14": ATR}, False),
        (P.HAMMER, {"ema50": {AT: 99.0}}, None),  # no ATR
        (P.HAMMER, {"atr14": ATR}, None),  # no EMA50
        (P.SHOOTING_STAR, {"last": candle(close=98.0), "ema50": {AT: 99.0}, "atr14": ATR}, True),
        (P.SHOOTING_STAR, {"last": candle(close=97.9), "ema50": {AT: 99.0}, "atr14": ATR}, False),
        (P.RISING_THREE_METHODS, {"ema20": {AT: 101.0}, "ema50": {AT: 100.0}}, True),
        (P.RISING_THREE_METHODS, {"ema20": {AT: 100.0}, "ema50": {AT: 100.0}}, False),
        (P.RISING_THREE_METHODS, {"ema50": {AT: 100.0}}, None),
        (P.FALLING_THREE_METHODS, {"ema20": {AT: 99.0}, "ema50": {AT: 100.0}}, True),
        (P.FALLING_THREE_METHODS, {"ema20": {AT: 101.0}, "ema50": {AT: 100.0}}, False),
        (P.OUTSIDE_BAR, {"ema20": {AT: 101.0}, "ema50": {AT: 100.0}, "atr14": ATR}, None),
    ],
)
def test_ema(pattern: Pattern20, kwargs: dict[str, Any], expected: bool | None) -> None:
    assert passed("ema", pattern, **kwargs) is expected


@pytest.mark.parametrize(
    ("pattern", "kwargs", "expected"),
    [
        (P.BULLISH_ENGULFING, {"last": candle(open_=99.0, close=100.0), "atr14": ATR}, True),  # body 0.5 ATR
        (P.BULLISH_ENGULFING, {"last": candle(open_=99.1, close=100.0), "atr14": ATR}, False),
        (P.EVENING_STAR, {"last": candle(open_=100.0, close=98.5), "atr14": ATR}, True),
        (P.DARK_CLOUD_COVER, {"last": candle(open_=100.0, close=99.5)}, None),  # no ATR
        (P.HAMMER, {"last": candle(open_=99.0, close=101.0), "atr14": ATR}, None),  # n/a
        (P.THREE_WHITE_SOLDIERS, {"last": candle(open_=99.0, close=101.0), "atr14": ATR}, None),
    ],
)
def test_size(pattern: Pattern20, kwargs: dict[str, Any], expected: bool | None) -> None:
    assert passed("size", pattern, **kwargs) is expected


def test_size_patterns() -> None:
    assert {
        P.BULLISH_ENGULFING,
        P.BEARISH_ENGULFING,
        P.PIERCING_LINE,
        P.DARK_CLOUD_COVER,
        P.MORNING_STAR,
        P.EVENING_STAR,
    } == SIZE_PATTERNS


def higher(open_: float, close: float) -> CandleRow:
    return CandleRow(0, open_, max(open_, close) + 1, min(open_, close) - 1, close, 1.0, None, None)


@pytest.mark.parametrize(
    ("direction", "candle_", "expected"),
    [
        ("bullish", higher(100.0, 101.0), True),
        ("bullish", higher(100.0, 100.0), True),  # not opposite
        ("bullish", higher(100.0, 99.0), False),
        ("bearish", higher(100.0, 99.0), True),
        ("bearish", higher(100.0, 100.0), True),
        ("bearish", higher(100.0, 101.0), False),
        ("bullish", None, None),
        ("neutral", higher(100.0, 101.0), None),
    ],
)
def test_mtf_check(direction: str, candle_: CandleRow | None, expected: bool | None) -> None:
    check = mtf_check(direction, candle_)
    assert check.passed is expected
    if candle_ is None:
        assert check.value == NOT_CLOSED
        assert NOT_CLOSED == "belum close"


def test_mtf_is_not_closed_at_insert_time() -> None:
    check = evaluate(P.HAMMER).checks["mtf"]
    assert (check.passed, check.value) == (None, NOT_CLOSED)
    assert evaluate(P.DOJI).checks["mtf"].passed is None
    with pytest.raises(ValueError, match="direction"):
        mtf_check("sideways", None)


@pytest.mark.parametrize(("percentile", "expected"), [(94.9, True), (95.0, False), (None, None)])
def test_regime(percentile: float | None, expected: bool | None) -> None:
    assert passed("regime", P.DOJI, percentile=percentile) is expected
    assert passed("regime", P.HAMMER, percentile=percentile) is expected


def test_counts_and_order() -> None:
    result = evaluate(
        P.BULLISH_ENGULFING,
        last=candle(open_=98.0, low=97.5, close=100.0),
        levels=level_set(support=97.0),
        percentile=50.0,
        atr14={AT - 1: 2.0, AT: 2.0},
        ema20={AT - 6: 12.0, AT - 1: 10.0},  # slope -1: down
        volume_ratio20={AT: 1.0},  # False
        rsi14={AT - 1: 30.0, AT: 38.0},
        macd_hist={AT - 1: 1.0, AT: 0.5},  # False
        ema50={AT: 105.0},
    )
    assert tuple(result.checks) == CHECK_NAMES
    states = {name: check.passed for name, check in result.checks.items()}
    assert states == {
        "near_sr": True,
        "prior_trend": True,
        "volume": False,
        "rsi": True,
        "macd": False,
        "ema": True,
        "size": True,
        "mtf": None,
        "regime": True,
    }
    assert (result.passed, result.known, result.prior_trend) == (6, 8, "down")
    neutral = evaluate(P.DOJI, percentile=50.0, volume_ratio20={AT: 2.0})
    assert (neutral.passed, neutral.known) == (2, 2)  # volume and regime; near_sr unknown without levels


def test_stable_from_150_candles() -> None:
    for count, stable in ((STABLE_CANDLES - 1, False), (STABLE_CANDLES, True)):
        hit = Hit20(P.DOJI, "neutral", count - 1, 100)
        result = evaluate_context(
            hit,
            frame_with(candle(), count),
            count - 1,
            ind=indicator_set(count),
            levels=level_set(),
            regime_percentile=None,
        )
        assert result.stable is stable


def test_indicators_must_belong_to_the_frame() -> None:
    hit = Hit20(P.DOJI, "neutral", AT, 100)
    with pytest.raises(ValueError, match="belong"):
        evaluate_context(
            hit,
            frame_with(candle()),
            AT,
            ind=indicator_set(N + 1),
            levels=level_set(),
            regime_percentile=None,
        )
    with pytest.raises(ValueError, match="belong"):
        evaluate_context(
            hit, frame_with(candle()), N, ind=indicator_set(), levels=level_set(), regime_percentile=None
        )


def test_indicators_for_uses_the_frozen_indicators() -> None:
    rng = random.Random(3)
    rows = []
    close = 100.0
    for i in range(260):
        open_ = close
        close = open_ * (1 + rng.gauss(0, 0.01))
        high, low = max(open_, close) * 1.002, min(open_, close) * 0.998
        quote = rng.uniform(0, 1000) if i % 7 else None
        rows.append(
            CandleRow(T0 + i * H1.duration_ms, open_, high, low, close, rng.uniform(1, 9), quote, 100.0)
        )
    frame = CandleFrame(H1, tuple(rows))
    ind = indicators_for(frame)
    highs, lows, closes = frame.highs(), frame.lows(), frame.closes()
    assert ind.bars == 260
    assert ind.rsi14 == indicators.rsi(closes, 14)
    assert ind.macd_hist == indicators.macd(closes, 12, 26, 9)[2]
    assert ind.ema20 == indicators.ema(closes, 20)
    assert ind.ema50 == indicators.ema(closes, 50)
    assert ind.ema200 == indicators.ema(closes, 200)
    assert ind.atr14 == indicators.atr(highs, lows, closes, 14)
    assert ind.adx14 == adx(highs, lows, closes, 14)
    assert ind.volume_ratio20 == volume_ratio_series(frame.volumes(), 20)
    assert ind.taker_buy_ratio == taker_buy_ratio([100.0] * 260, [row.quote_volume for row in rows])

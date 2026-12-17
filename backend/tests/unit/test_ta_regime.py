"""Market regime (app/ta/regime.py): thresholds, synthetic trends and ranges, volatility, no look-ahead."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.market.timeframes import Timeframe
from app.ta import indicators
from app.ta.frame import CandleFrame, CandleRow
from app.ta.regime import RegimeState, classify, regime_at

H1 = Timeframe.H1
T0 = int(datetime(2026, 11, 2, tzinfo=UTC).timestamp() * 1000)


def frame(candles: list[tuple[float, float, float]]) -> CandleFrame:
    """(high, low, close) per candle, one hour apart."""
    return CandleFrame(
        H1,
        tuple(
            CandleRow(T0 + i * H1.duration_ms, close, high, low, close, 1.0, None, None)
            for i, (high, low, close) in enumerate(candles)
        ),
    )


def trend(count: int, step: float) -> CandleFrame:
    closes = [1000.0 + step * i for i in range(count)]
    return frame([(close + 0.5, close - 0.5, close) for close in closes])


def sideways(count: int) -> CandleFrame:
    """Candles alternating between 99-101 and 99.5-101.5: +DM and -DM take turns, so ADX falls towards 0."""
    return frame([(101.0, 99.0, 100.0) if i % 2 == 0 else (101.5, 99.5, 100.5) for i in range(count)])


@pytest.mark.parametrize(
    ("adx", "fast", "slow", "state"),
    [
        (25.0, 2.0, 1.0, RegimeState.TREND_UP),
        (60.0, 2.0, 1.0, RegimeState.TREND_UP),
        (25.0, 1.0, 2.0, RegimeState.TREND_DOWN),
        (25.0, 1.0, 1.0, RegimeState.TRANSITION),  # equal EMAs
        (24.99, 2.0, 1.0, RegimeState.TRANSITION),
        (20.0, 1.0, 2.0, RegimeState.TRANSITION),
        (19.99, 2.0, 1.0, RegimeState.RANGE),
        (5.0, 1.0, 2.0, RegimeState.RANGE),
    ],
)
def test_thresholds(adx: float, fast: float, slow: float, state: RegimeState) -> None:
    assert classify(adx, fast, slow) is state


def test_uptrend_downtrend_and_range() -> None:
    up = regime_at(trend(120, 1.0), 119, atr_pct_history=[])
    assert up is not None
    assert up.state is RegimeState.TREND_UP
    assert up.adx is not None
    assert up.adx > 25
    assert up.ema20 is not None
    assert up.ema50 is not None
    assert up.ema20 > up.ema50
    down = regime_at(trend(120, -1.0), 119, atr_pct_history=[])
    assert down is not None
    assert down.state is RegimeState.TREND_DOWN
    flat = regime_at(sideways(120), 119, atr_pct_history=[])
    assert flat is not None
    assert flat.state is RegimeState.RANGE
    assert flat.adx is not None
    assert flat.adx < 20


def test_first_regime_needs_ema50() -> None:
    candles = trend(60, 1.0)
    assert regime_at(candles, 48, atr_pct_history=[]) is None
    assert regime_at(candles, 49, atr_pct_history=[]) is not None
    with pytest.raises(IndexError):
        regime_at(candles, 60, atr_pct_history=[])


def test_atr_pct_and_volatility() -> None:
    candles = trend(120, 1.0)
    found = regime_at(candles, 119, atr_pct_history=[])
    assert found is not None
    atr = indicators.atr(candles.highs(), candles.lows(), candles.closes(), 14)[119]
    assert atr is not None
    assert found.atr_pct == pytest.approx(100 * atr / candles.rows[119].close)
    assert found.atr_pct_percentile is None
    assert found.volatile is False
    value = found.atr_pct
    assert value is not None
    at_90 = regime_at(candles, 119, atr_pct_history=[value - 1] * 9 + [value + 1])
    assert at_90 is not None
    assert at_90.atr_pct_percentile == 90.0
    assert at_90.volatile is True
    at_80 = regime_at(candles, 119, atr_pct_history=[value - 1] * 8 + [value + 1] * 2)
    assert at_80 is not None
    assert at_80.atr_pct_percentile == 80.0
    assert at_80.volatile is False


def test_no_look_ahead() -> None:
    long = trend(150, 1.0)
    for index in (49, 80, 99):
        cut = CandleFrame(H1, long.rows[: index + 1])
        assert regime_at(long, index, atr_pct_history=[1.0]) == regime_at(cut, index, atr_pct_history=[1.0])

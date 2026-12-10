"""Signal rule v1: every threshold, the 7-day levels, precedence and the warm-up."""

from __future__ import annotations

import pytest

from app.ta.bars import Bar
from app.ta.rules import (
    ACTIONS,
    DEFAULT_PARAMS,
    DIRECTIONS,
    Action,
    Evaluation,
    RuleParams,
    decide,
    evaluate_series,
)

H4 = 4 * 3_600_000


def evaluate(
    *,
    close: float = 100.0,
    rsi: float = 50.0,
    trend_up: bool = False,
    support: float = 90.0,
    resistance: float = 110.0,
) -> Evaluation:
    fast, slow = (101.0, 100.0) if trend_up else (99.0, 100.0)
    return decide(
        open_time=0,
        close=close,
        rsi=rsi,
        ema_fast=fast,
        ema_slow=slow,
        support=support,
        resistance=resistance,
    )


def test_uptrend_below_the_rsi_limit_is_a_buy() -> None:
    result = evaluate(trend_up=True, rsi=64.99)
    assert result.action is Action.BUY
    assert result.checks_passed == 1


def test_no_buy_at_or_above_rsi_65() -> None:
    assert evaluate(trend_up=True, rsi=65.0).action is Action.HOLD


def test_downtrend_away_from_the_levels_is_hold() -> None:
    # The situation of the 10 Dec 2026 messages: trend down, RSI 48-58, far from both 7-day levels.
    result = evaluate(trend_up=False, rsi=57.9, close=100.0, support=81.0, resistance=119.0)
    assert result.action is Action.HOLD
    assert result.checks_passed == 0


@pytest.mark.parametrize(("close", "near"), [(90.0, True), (91.8, True), (91.81, False)])
def test_near_support_means_at_most_2_percent_above_it(close: float, near: bool) -> None:
    result = evaluate(close=close, support=90.0, resistance=200.0)
    assert result.near_support is near
    assert result.action is (Action.BUY if near else Action.HOLD)


@pytest.mark.parametrize(("close", "near"), [(110.0, True), (107.8, True), (107.79, False), (110.01, False)])
def test_near_resistance_means_at_most_2_percent_below_it(close: float, near: bool) -> None:
    result = evaluate(close=close, support=50.0, resistance=110.0)
    assert result.near_resistance is near
    assert result.action is (Action.SELL if near else Action.HOLD)


def test_breakdown_below_support_is_a_sell() -> None:
    result = evaluate(close=89.99, support=90.0)
    assert result.breakdown
    assert result.action is Action.SELL


def test_no_panic_sell_at_or_below_rsi_32() -> None:
    assert evaluate(close=80.0, support=90.0, rsi=32.0).action is Action.HOLD
    assert evaluate(close=80.0, support=90.0, rsi=32.01).action is Action.SELL


@pytest.mark.parametrize(("rsi", "action"), [(67.99, Action.HOLD), (68.0, Action.SELL)])
def test_overbought_sell_from_rsi_68(rsi: float, action: Action) -> None:
    assert evaluate(rsi=rsi).action is action


def test_sell_wins_over_buy() -> None:
    # Uptrend with RSI below 65 (buy) but within 2% under the 7-day high (sell).
    result = evaluate(trend_up=True, rsi=60.0, close=109.0, resistance=110.0)
    assert result.action is Action.SELL
    assert result.trend_up
    assert result.checks_passed == 1


def test_context_holds_every_input_and_condition() -> None:
    context = evaluate(trend_up=True, rsi=60.0).context()
    assert context["action"] == "buy"
    assert set(context) == {
        "action",
        "close",
        "rsi",
        "ema_fast",
        "ema_slow",
        "support",
        "resistance",
        "trend_up",
        "near_support",
        "near_resistance",
        "breakdown",
        "rsi_overbought",
    }


def test_directions_map_both_ways() -> None:
    assert DIRECTIONS == {Action.BUY: "bullish", Action.SELL: "bearish", Action.HOLD: "neutral"}
    assert {ACTIONS[d] for d in DIRECTIONS.values()} == set(Action)


def test_params_hash_is_stable_and_changes_with_any_parameter() -> None:
    assert DEFAULT_PARAMS.params_hash == RuleParams().params_hash
    assert len(DEFAULT_PARAMS.params_hash) == 12
    assert RuleParams(near_pct=0.03).params_hash != DEFAULT_PARAMS.params_hash


def series(count: int) -> list[Bar]:
    """A rising zig-zag: closes go up 1, down 0.5, and so on."""
    bars, price = [], 100.0
    for i in range(count):
        price += 1.0 if i % 2 == 0 else -0.5
        bars.append(Bar(i * H4, price - 0.2, price + 0.5, price - 0.5, price))
    return bars


def test_evaluation_starts_after_the_warm_up() -> None:
    evaluations = evaluate_series(series(200))
    first = DEFAULT_PARAMS.first_index
    assert first == 149
    assert all(e is None for e in evaluations[:first])
    assert all(e is not None for e in evaluations[first:])


def test_levels_come_from_the_42_candles_before_the_evaluated_one() -> None:
    bars = series(200)
    evaluation = evaluate_series(bars)[-1]
    assert evaluation is not None
    window = bars[-43:-1]
    assert evaluation.support == min(b.low for b in window)
    assert evaluation.resistance == max(b.high for b in window)
    assert evaluation.open_time == bars[-1].open_time


def test_an_evaluation_does_not_depend_on_later_candles() -> None:
    bars = series(260)
    full = evaluate_series(bars)
    for cut in (180, 220, 259):
        assert evaluate_series(bars[: cut + 1])[cut] == full[cut]

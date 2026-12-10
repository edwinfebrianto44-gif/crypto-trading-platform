"""Backtest mechanics: strategy fills and returns, event study, claim rule, reproducibility."""

from __future__ import annotations

import dataclasses
import math
import random
import uuid

import pytest

from app.research.backtest import (
    ALL_SCOPE,
    BacktestResult,
    EventStats,
    Split,
    eligible,
    judge,
    make_splits,
    non_overlapping,
    onsets,
    outcome,
    run_backtest,
    simulate,
    stat_rows,
)
from app.research.stats import summarize
from app.ta.bars import Bar
from app.ta.paper import AJAIB_ASSUMED, CostModel
from app.ta.rules import DEFAULT_PARAMS, Action, Evaluation, decide

H4 = 4 * 3_600_000
FREE = CostModel(name="free", fee=0.0, slippage=0.0, sell_tax=0.0)


def bars_from(opens: list[float]) -> list[Bar]:
    """Each candle closes where the next one opens; the last closes 1% above its open."""
    closes = [*opens[1:], opens[-1] * 1.01]
    return [
        Bar(i * H4, o, max(o, c) * 1.005, min(o, c) * 0.995, c)
        for i, (o, c) in enumerate(zip(opens, closes, strict=True))
    ]


def ev(action: Action | None) -> Evaluation | None:
    """An evaluation with the given action; the other fields do not matter to the simulation."""
    if action is None:
        return None
    evaluation = decide(open_time=0, close=1, rsi=50, ema_fast=1, ema_slow=1, support=1, resistance=1)
    return dataclasses.replace(evaluation, action=action)


OPENS = [100.0, 101.0, 102.0, 104.0, 103.0, 106.0, 108.0, 107.0, 109.0, 110.0]
WHOLE = Split("full", 0, len(OPENS) * H4)


def test_buy_fills_at_the_next_open_and_sell_exits_at_the_open_after_it() -> None:
    bars = bars_from(OPENS)
    evaluations = [
        ev(a) for a in (None, None, Action.BUY, Action.HOLD, Action.HOLD, Action.SELL, None, None, None, None)
    ]
    result = simulate(bars, evaluations, WHOLE, FREE, scope="X", duration_ms=H4)
    assert result is not None
    (trade,) = result.trades
    assert (trade.entry_time, trade.entry_price) == (3 * H4, 104.0)
    assert (trade.exit_time, trade.exit_price, trade.exit_reason) == (6 * H4, 108.0, "signal")
    assert trade.entry_signal_time == 2 * H4
    assert trade.exit_signal_time == 5 * H4
    assert trade.candles_held == 3
    assert result.total_return == pytest.approx(108 / 104 - 1)
    assert result.exposure == pytest.approx(0.3)
    assert result.buy_hold_return == pytest.approx(bars[-1].close / 100.0 - 1)


def test_costs_reduce_the_strategy_return() -> None:
    bars = bars_from(OPENS)
    evaluations = [ev(a) for a in (None, None, Action.BUY, None, None, Action.SELL, None, None, None, None)]
    result = simulate(bars, evaluations, WHOLE, AJAIB_ASSUMED, scope="X", duration_ms=H4)
    assert result is not None
    assert result.total_return == pytest.approx(AJAIB_ASSUMED.net_return(104.0, 108.0))


def test_open_position_is_sold_at_the_last_close_of_the_period() -> None:
    bars = bars_from(OPENS)
    evaluations = [ev(a) for a in (None, None, None, None, None, None, None, Action.BUY, None, None)]
    result = simulate(bars, evaluations, WHOLE, FREE, scope="X", duration_ms=H4)
    assert result is not None
    (trade,) = result.trades
    assert trade.exit_reason == "period_end"
    assert trade.exit_signal_time is None
    assert trade.exit_price == bars[-1].close
    assert trade.exit_time == len(OPENS) * H4


def test_a_period_acts_on_the_decision_taken_just_before_it_and_ignores_later_ones() -> None:
    bars = bars_from(OPENS)
    evaluations = [ev(a) for a in (None, None, None, Action.BUY, None, Action.SELL, None, None, None, None)]
    inside = Split("in_sample", 4 * H4, 6 * H4)
    result = simulate(bars, evaluations, inside, FREE, scope="X", duration_ms=H4)
    assert result is not None
    (trade,) = result.trades
    assert trade.entry_time == 4 * H4  # BUY at candle 3's close, filled at the period's first open
    assert trade.exit_reason == "period_end"  # the SELL at candle 5 would fill at candle 6, outside
    assert result.candles == 2


def test_drawdown_is_measured_on_the_value_at_every_close() -> None:
    opens = [100.0, 100.0, 100.0, 80.0, 90.0, 95.0]
    bars = bars_from(opens)
    evaluations = [ev(a) for a in (Action.BUY, None, None, None, None, None)]
    result = simulate(bars, evaluations, Split("full", 0, len(opens) * H4), FREE, scope="X", duration_ms=H4)
    assert result is not None
    assert result.max_drawdown == pytest.approx(-0.2)


def test_onsets_count_only_the_first_candle_of_a_run() -> None:
    evaluations = [
        ev(a) for a in (None, Action.BUY, Action.BUY, Action.HOLD, Action.BUY, Action.SELL, Action.BUY)
    ]
    assert onsets(evaluations, range(7), Action.BUY) == [1, 4, 6]
    assert onsets(evaluations, range(7), Action.SELL) == [5]


def test_non_overlapping_events() -> None:
    assert non_overlapping([1, 3, 6, 7, 20], 4) == [1, 6, 20]


def test_event_outcomes() -> None:
    bars = bars_from(OPENS)
    buy = outcome(bars, 2, 3, Action.BUY, AJAIB_ASSUMED)  # enter at open 3 (104), look at close 5 (108)
    assert buy.value == pytest.approx(AJAIB_ASSUMED.net_return(104.0, 108.0))
    sell = outcome(bars, 2, 3, Action.SELL, AJAIB_ASSUMED)
    assert sell.value == pytest.approx(1 - 108 / 104)  # negative: the price rose after JUAL
    assert buy.mfe == pytest.approx(max(b.high for b in bars[3:6]) / 104 - 1)


def test_outcomes_never_reach_past_the_split() -> None:
    bars = bars_from(OPENS)
    evaluations = [ev(Action.HOLD) for _ in OPENS]
    split = Split("in_sample", 0, 6 * H4)
    assert eligible(bars, evaluations, split, 3) == [0, 1, 2]


def random_walk(seed: int, count: int) -> list[Bar]:
    rng = random.Random(seed)
    bars, price = [], 100.0
    for i in range(count):
        close = price * math.exp(rng.gauss(0.0, 0.02))
        high = max(price, close) * (1 + abs(rng.gauss(0.0, 0.005)))
        low = min(price, close) * (1 - abs(rng.gauss(0.0, 0.005)))
        bars.append(Bar(i * H4, price, high, low, close))
        price = close
    return bars


def run_synthetic() -> BacktestResult:
    series = {"AAA": random_walk(1, 900), "BBB": random_walk(2, 900)}
    return run_backtest(
        series,
        start=300 * H4,
        split_at=600 * H4,
        end=900 * H4,
        params=DEFAULT_PARAMS,
        costs=AJAIB_ASSUMED,
        duration_ms=H4,
    )


def test_backtest_is_reproducible_and_complete() -> None:
    first, second = run_synthetic(), run_synthetic()
    assert first == second
    assert first.assets == ("AAA", "BBB")
    assert len(first.events) == 2 * 3 * 3 * 3  # actions x horizons x (assets + ALL) x splits
    assert len(first.claims) == 2 * 3 * 3
    assert {r.scope for r in first.strategy} == {"AAA", "BBB", ALL_SCOPE}
    pooled = first.event(Action.BUY, 6, ALL_SCOPE, "full")
    parts = [first.event(Action.BUY, 6, a, "full") for a in first.assets]
    assert pooled.events.n == sum(p.events.n for p in parts)
    assert all(0.0 <= s.q_value <= 1.0 and s.q_value >= s.p_value for s in first.events.values())
    rows = stat_rows(
        first, run_id=uuid.uuid4(), code_version="test", timeframe="4h", name="rule.x", version=1
    )
    assert len(rows) == len(first.events) + len(first.strategy)
    assert {row["split"] for row in rows} == {"full", "in_sample", "out_of_sample"}
    oos = [r for r in rows if r["split"] == "out_of_sample" and r["name"] != "rule.x.strategy"]
    assert all(r["passes_claim_rule"] is not None and "grade" in r["details"] for r in oos)


def stats(hits: int, n: int, baseline_rate: float, *, q: float, split: str, mean: float = 0.01) -> EventStats:
    events = summarize([mean if i < hits else -0.01 for i in range(n)])
    baseline = summarize([0.01 if i < baseline_rate * 1000 else -0.01 for i in range(1000)])
    return EventStats(Action.BUY, 6, ALL_SCOPE, split, events, baseline, None, None, p_value=q, q_value=q)


def test_claim_rule_needs_100_oos_events_significance_and_the_same_direction() -> None:
    good_is = stats(70, 120, 0.5, q=0.01, split="in_sample")
    assert judge(good_is, stats(70, 120, 0.5, q=0.01, split="out_of_sample")).passes
    small = judge(good_is, stats(60, 99, 0.5, q=0.01, split="out_of_sample"))
    assert not small.passes
    assert small.grade == "C"
    assert not judge(good_is, stats(70, 120, 0.5, q=0.2, split="out_of_sample")).passes
    worse_is = stats(40, 120, 0.5, q=0.9, split="in_sample")
    assert not judge(worse_is, stats(70, 120, 0.5, q=0.01, split="out_of_sample")).passes
    assert judge(good_is, stats(10, 20, 0.5, q=0.5, split="out_of_sample")).grade == "D"


def test_grade_a_needs_the_wilson_lower_bound_above_the_baseline_plus_2_points() -> None:
    good_is = stats(70, 120, 0.5, q=0.01, split="in_sample")
    strong = judge(good_is, stats(90, 120, 0.5, q=0.001, split="out_of_sample"))
    assert (strong.passes, strong.grade) == (True, "A")
    modest = judge(good_is, stats(70, 120, 0.5, q=0.01, split="out_of_sample"))
    assert (modest.passes, modest.grade) == (True, "B")


def test_splits_must_be_ordered() -> None:
    with pytest.raises(ValueError, match="start < split < end"):
        make_splits(10, 5, 20)

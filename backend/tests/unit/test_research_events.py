"""Generic event study: outcomes, splits without leaks, overlap rule, baseline, BH, claim rule, rows."""

from __future__ import annotations

import dataclasses
import math
import random
import uuid
from datetime import UTC, datetime

import pytest

from app.models.signals import SignalStat
from app.research.backtest import Split, make_splits
from app.research.events import (
    EventSpec,
    EventStudy,
    baseline_returns,
    claims,
    eligible_indices,
    event_outcomes,
    from_outcomes,
    horizon_label,
    outcome_at,
    stat_rows,
    study,
    with_bh,
)
from app.research.stats import benjamini_hochberg, binomial_greater, summarize
from app.ta.bars import Bar
from app.ta.paper import AJAIB_ASSUMED, CostModel

M15 = 15 * 60_000
FREE = CostModel(name="free", fee=0.0, slippage=0.0, sell_tax=0.0)
OPENS = [100.0, 101.0, 102.0, 104.0, 103.0, 106.0, 108.0, 107.0, 109.0, 110.0]


def bars_from(opens: list[float]) -> list[Bar]:
    """Each candle closes where the next one opens; the last closes 1% above its open."""
    closes = [*opens[1:], opens[-1] * 1.01]
    return [
        Bar(i * M15, o, max(o, c) * 1.005, min(o, c) * 0.995, c)
        for i, (o, c) in enumerate(zip(opens, closes, strict=True))
    ]


def random_walk(seed: int, count: int) -> list[Bar]:
    rng = random.Random(seed)
    bars, price = [], 100.0
    for i in range(count):
        close = price * math.exp(rng.gauss(0.0, 0.01))
        high = max(price, close) * (1 + abs(rng.gauss(0.0, 0.003)))
        low = min(price, close) * (1 - abs(rng.gauss(0.0, 0.003)))
        bars.append(Bar(i * M15, price, high, low, close))
        price = close
    return bars


def spec(
    name: str = "pattern.x", horizon: int = 2, *, overlap: bool = False, costs: CostModel = FREE
) -> EventSpec:
    return EventSpec(
        name=name, timeframe="15m", detector_version=1, horizon=horizon, cost_model=costs, overlap=overlap
    )


WHOLE = Split("full", 0, len(OPENS) * M15)


def test_outcome_enters_at_the_next_open_and_exits_at_the_close_after_the_horizon() -> None:
    bars = bars_from(OPENS)
    result = outcome_at(bars, 2, 3, AJAIB_ASSUMED)
    assert result is not None
    assert (result.index, result.entry_price, result.exit_price) == (2, 104.0, bars[5].close)
    assert result.ret_gross == pytest.approx(108.0 / 104.0 - 1)
    assert result.ret_net == AJAIB_ASSUMED.net_return(104.0, 108.0)
    assert result.mae == pytest.approx(min(b.low for b in bars[3:6]) / 104.0 - 1)
    assert result.mfe == pytest.approx(max(b.high for b in bars[3:6]) / 104.0 - 1)


def test_outcome_needs_the_exit_candle() -> None:
    bars = bars_from(OPENS)
    assert outcome_at(bars, len(bars) - 4, 3, FREE) is not None
    assert outcome_at(bars, len(bars) - 3, 3, FREE) is None
    assert outcome_at(bars, -1, 3, FREE) is None
    with pytest.raises(ValueError, match="horizon"):
        outcome_at(bars, 0, 0, FREE)


def test_event_spec_checks_timeframe_and_horizon() -> None:
    with pytest.raises(ValueError, match="3m"):
        EventSpec("x", "3m", 1, 4, FREE)
    with pytest.raises(ValueError, match="horizon"):
        EventSpec("x", "15m", 1, 0, FREE)


def test_eligible_candles_keep_their_exit_inside_the_split() -> None:
    bars = bars_from(OPENS)
    assert eligible_indices(bars, Split("in_sample", 0, 6 * M15), 3) == [0, 1, 2]
    assert eligible_indices(bars, Split("out_of_sample", 6 * M15, 10 * M15), 3) == [6]
    assert baseline_returns(bars, Split("in_sample", 0, 6 * M15), 3, FREE) == [
        FREE.net_return(bars[i + 1].open, bars[i + 3].close) for i in (0, 1, 2)
    ]


def test_non_overlapping_by_default_and_every_signal_with_overlap() -> None:
    bars = bars_from(OPENS)
    signals = [6, 1, 2, 3, 6, 9, 50, -2]  # unsorted, repeated, without exit and out of range
    assert [o.index for o in event_outcomes(bars, signals, spec(horizon=2), WHOLE)] == [1, 6]
    assert [o.index for o in event_outcomes(bars, signals, spec(horizon=2, overlap=True), WHOLE)] == [
        1,
        2,
        3,
        6,
    ]


def test_study_compares_the_hit_rate_with_every_candle_of_the_split() -> None:
    bars = random_walk(7, 400)
    splits = make_splits(0, 200 * M15, 400 * M15)
    signals = list(range(0, 400, 9))
    for split in splits:
        s = spec(horizon=4, costs=AJAIB_ASSUMED)
        result = study(bars, signals, s, split, scope="BTC")
        events = event_outcomes(bars, signals, s, split)
        baseline = summarize(baseline_returns(bars, split, 4, AJAIB_ASSUMED))
        assert result.events == summarize([o.ret_net for o in events])
        assert result.baseline == baseline
        assert result.p_value == binomial_greater(
            result.events.hits, result.events.n, baseline.hit_rate or 0.0
        )
        assert result.edge == pytest.approx((result.events.hit_rate or 0.0) - (baseline.hit_rate or 0.0))
        assert result.mae_mean == pytest.approx(sum(o.mae for o in events) / len(events))
        assert (result.split, result.scope, result.fold) == (split.name, "BTC", None)
        assert (result.period_start, result.period_end) == (split.start, split.end)
        assert all(split.contains(bars[o.index + 4].open_time) for o in events)
        assert study(bars, signals, s, split, scope="BTC", baseline=baseline) == result


def test_a_study_without_events_has_no_edge_and_p_value_one() -> None:
    bars = random_walk(3, 100)
    result = study(bars, [], spec(), Split("full", 0, 100 * M15), scope="BTC")
    assert result.events.n == 0
    assert (result.edge, result.p_value, result.mae_mean) == (None, 1.0, None)


def test_pooled_scope_combines_outcomes_and_baselines_of_every_series() -> None:
    split = Split("full", 0, 300 * M15)
    s = spec(horizon=3)
    series = {"AAA": random_walk(1, 300), "BBB": random_walk(2, 300)}
    signals = {"AAA": list(range(5, 290, 7)), "BBB": list(range(3, 290, 11))}
    events = [o for asset in series for o in event_outcomes(series[asset], signals[asset], s, split)]
    base = summarize([r for asset in series for r in baseline_returns(series[asset], split, 3, FREE)])
    pooled = from_outcomes(s, split, events, base, scope="ALL")
    parts = [study(series[a], signals[a], s, split, scope=a) for a in series]
    assert pooled.events.n == sum(p.events.n for p in parts)
    assert pooled.events.hits == sum(p.events.hits for p in parts)
    assert pooled.baseline.n == sum(p.baseline.n for p in parts)
    assert pooled.scope == "ALL"


def test_with_bh_adjusts_every_study_as_one_family_in_order() -> None:
    bars = random_walk(5, 300)
    split = Split("full", 0, 300 * M15)
    studies = [study(bars, list(range(k, 290, 5 + k)), spec(f"p{k}"), split, scope="X") for k in range(6)]
    adjusted = with_bh(studies)
    assert [s.q_value for s in adjusted] == benjamini_hochberg([s.p_value for s in studies])
    assert [dataclasses.replace(s, q_value=1.0) for s in adjusted] == studies
    assert with_bh([]) == []


def made(split: str, *, hits: int, n: int, base_rate: float, q: float, mean: float = 0.01) -> EventStudy:
    """A study with chosen counts (only the numbers the claim rule reads matter)."""
    events = summarize([mean if i < hits else -0.01 for i in range(n)])
    baseline = summarize([0.01 if i < base_rate * 1000 else -0.01 for i in range(1000)])
    return EventStudy(spec(), "ALL", split, None, events, baseline, None, None, q, 0, 10 * M15, q_value=q)


def test_claim_rule_is_judged_per_spec_and_scope_from_in_sample_and_out_of_sample() -> None:
    good_is = made("in_sample", hits=70, n=120, base_rate=0.5, q=0.01)
    strong = made("out_of_sample", hits=90, n=120, base_rate=0.5, q=0.001)
    judged = claims([good_is, strong, made("full", hits=1, n=2, base_rate=0.5, q=1.0)])
    assert list(judged) == [(spec(), "ALL")]
    assert (judged[(spec(), "ALL")].passes, judged[(spec(), "ALL")].grade) == (True, "A")
    alone = claims([strong])[(spec(), "ALL")]
    assert not alone.passes
    assert "both in-sample and out-of-sample" in alone.reasons[0]
    with pytest.raises(ValueError, match="two out_of_sample"):
        claims([strong, strong])


def test_stat_rows_fill_signal_stats_and_judge_only_out_of_sample_rows() -> None:
    good_is = made("in_sample", hits=70, n=120, base_rate=0.5, q=0.01)
    small = made("out_of_sample", hits=20, n=40, base_rate=0.5, q=0.2)
    full = made("full", hits=90, n=160, base_rate=0.5, q=0.01)
    fold = dataclasses.replace(small, split="walk_forward", fold=3, train=good_is.events)
    run_id = uuid.uuid4()
    rows = stat_rows(
        [full, good_is, small, fold], run_id=run_id, dataset_hash="d" * 64, code_version="t", params_hash="p"
    )
    by_split = {row["split"]: row for row in rows}
    assert [row["split"] for row in rows] == ["full", "in_sample", "out_of_sample", "walk_forward"]
    oos = by_split["out_of_sample"]
    assert (oos["passes_claim_rule"], oos["details"]["grade"]) == (False, "C")
    assert oos["details"]["claim_failures"][0] == "n OOS 40 < 100"
    assert all(
        by_split[s]["passes_claim_rule"] is None and "grade" not in by_split[s]["details"]
        for s in ("full", "in_sample", "walk_forward")
    )
    assert by_split["walk_forward"]["fold"] == 3
    assert by_split["walk_forward"]["details"]["train"]["n"] == 120
    assert oos["period_start"] == datetime(1970, 1, 1, tzinfo=UTC)
    assert oos["period_end"] == datetime(1970, 1, 1, 2, 30, tzinfo=UTC)
    assert (oos["run_id"], oos["horizon"], oos["cost_model"], oos["name"]) == (
        run_id,
        "30m",
        "free",
        "pattern.x",
    )
    assert (oos["n"], oos["hits"], oos["bh_q"], oos["baseline_hit_rate"]) == (40, 20, 0.2, 0.5)
    assert (oos["details"]["baseline_n"], oos["details"]["edge"]) == (1000, 0.0)
    assert oos["details"]["costs"] == FREE.as_dict()


def test_stat_rows_use_the_signal_stats_columns_plus_fold() -> None:
    columns = {c.name for c in SignalStat.__table__.columns}
    required = {
        c.name
        for c in SignalStat.__table__.columns
        if not c.nullable and c.server_default is None and c.name != "id"
    }
    (row,) = stat_rows(
        [made("out_of_sample", hits=1, n=2, base_rate=0.5, q=1.0)],
        run_id=uuid.uuid4(),
        dataset_hash="d",
        code_version="t",
        params_hash="p",
    )
    assert set(row) - {"fold"} <= columns
    assert required <= set(row)


def test_same_data_and_code_give_identical_rows() -> None:
    def run() -> list[dict[str, object]]:
        bars = random_walk(11, 600)
        splits = make_splits(0, 400 * M15, 600 * M15)
        studies = [
            study(
                bars,
                list(range(3, 600, 13)),
                spec(f"p{h}", horizon=h, costs=AJAIB_ASSUMED),
                split,
                scope="BTC",
            )
            for h in (4, 16)
            for split in splits
        ]
        run_id = uuid.UUID(int=1)
        return stat_rows(with_bh(studies), run_id=run_id, dataset_hash="d", code_version="t", params_hash="p")

    assert run() == run()


@pytest.mark.parametrize(
    ("timeframe", "candles", "label"),
    [
        ("5m", 6, "30m"),
        ("5m", 12, "1h"),
        ("15m", 4, "1h"),
        ("15m", 16, "4h"),
        ("1h", 4, "4h"),
        ("1h", 24, "1d"),
        ("4h", 6, "1d"),
        ("4h", 18, "3d"),
        ("1m", 90, "90m"),
    ],
)
def test_horizon_labels(timeframe: str, candles: int, label: str) -> None:
    assert horizon_label(timeframe, candles) == label

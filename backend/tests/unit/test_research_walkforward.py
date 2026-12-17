"""Walk-forward: rolling month folds, choice on training data only, test results per fold."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from itertools import pairwise

import pytest

from app.research.events import EventSpec, stat_rows
from app.research.walkforward import Fold, folds, walk_forward
from app.ta.bars import Bar
from app.ta.paper import CostModel

H1 = 3_600_000
FREE = CostModel(name="free", fee=0.0, slippage=0.0, sell_tax=0.0)
START = date(2026, 1, 1)


def ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def test_folds_train_three_months_and_test_the_next_one() -> None:
    result = folds(date(2025, 12, 1), date(2026, 12, 1))
    assert len(result) == 9
    first, last = result[0], result[-1]
    assert (first.index, first.train.name, first.test.name) == (0, "train", "walk_forward")
    assert (first.train.start, first.train.end) == (ms(date(2025, 12, 1)), ms(date(2026, 3, 1)))
    assert (first.test.start, first.test.end) == (ms(date(2026, 3, 1)), ms(date(2026, 4, 1)))
    assert (last.index, last.test.start, last.test.end) == (8, ms(date(2026, 11, 1)), ms(date(2026, 12, 1)))
    assert all(f.train.end == f.test.start for f in result)
    assert all(a.test.end == b.test.start for a, b in pairwise(result))


def test_folds_with_two_month_tests_step_by_two_months() -> None:
    result = folds(START, date(2026, 8, 1), train_months=3, test_months=2)
    assert [(f.train.start, f.test.start, f.test.end) for f in result] == [
        (ms(date(2026, 1, 1)), ms(date(2026, 4, 1)), ms(date(2026, 6, 1))),
        (ms(date(2026, 3, 1)), ms(date(2026, 6, 1)), ms(date(2026, 8, 1))),
    ]


def test_folds_need_month_starts_positive_lengths_and_enough_months() -> None:
    with pytest.raises(ValueError, match="first day of a month"):
        folds(date(2026, 1, 15), date(2026, 12, 1))
    with pytest.raises(ValueError, match="at least 1"):
        folds(START, date(2026, 12, 1), train_months=0)
    assert folds(START, date(2026, 4, 1)) == []


def series(moves: dict[int, float], count: int) -> list[Bar]:
    """Hourly candles at 100; after a signal at ``s`` the closes of ``s+1..s+4`` sit ``move`` above it."""
    closes = [100.0] * count
    for s, move in moves.items():
        for i in range(s + 1, s + 5):
            closes[i] = 100.0 * (1 + move)
    bars, previous = [], 100.0
    for i, close in enumerate(closes):
        bars.append(Bar(ms(START) + i * H1, previous, max(previous, close), min(previous, close), close))
        previous = close
    return bars


# Hours since 2026-01-01: Feb starts at 744, Apr at 2160, May at 2880, Jun at 3624.
A = {100: 0.01, 300: 0.01, 500: 0.01, 900: 0.01, 1300: 0.01, 2200: -0.01, 2400: -0.01, 2950: 0.01, 3100: 0.01}
B = {200: -0.01, 400: -0.01, 1000: -0.01, 2300: 0.02, 2500: 0.02, 3000: -0.01}
SPECS = [EventSpec(name, "1h", 1, 4, FREE) for name in ("a", "b")]


def run(**kwargs: int) -> tuple[list[Fold], list[object]]:
    bars = series(A | B, 3624)
    windows = folds(START, date(2026, 6, 1))
    candidates = {"a": sorted(A), "b": sorted(B)}
    return windows, list(walk_forward(bars, candidates, SPECS, windows, scope="BTC", **kwargs))


def test_the_choice_uses_training_data_only_and_is_measured_on_the_next_month() -> None:
    bars = series(A | B, 3624)
    windows = folds(START, date(2026, 6, 1))
    assert len(windows) == 2
    results = walk_forward(
        bars, {"a": sorted(A), "b": sorted(B)}, SPECS, windows, scope="BTC", min_train_events=2
    )
    first, second = results
    # Fold 0 trains on Jan-Mar: "a" gained 1% five times, "b" lost; April then goes against "a".
    assert (first.spec.name, first.fold, first.split, first.scope) == ("a", 0, "walk_forward", "BTC")
    assert first.train is not None
    assert (first.train.n, first.train.mean) == (5, pytest.approx(0.01))
    assert (first.events.n, first.events.mean) == (2, pytest.approx(-0.01))
    assert (first.period_start, first.period_end) == (windows[0].test.start, windows[0].test.end)
    # Fold 1 trains on Feb-Apr, where "a" averages 0 and "b" +1%; May then loses 1% on "b".
    assert (second.spec.name, second.fold) == ("b", 1)
    assert second.train is not None
    assert (second.train.n, second.train.mean) == (3, pytest.approx(0.01))
    assert (second.events.n, second.events.hits, second.events.mean) == (1, 0, pytest.approx(-0.01))


def test_folds_without_enough_training_events_give_no_result() -> None:
    windows, results = run()  # default: at least 10 training events
    assert len(windows) == 2
    assert results == []


def test_a_tie_keeps_the_first_spec() -> None:
    bars = series(A, 3624)
    twins = [EventSpec(name, "1h", 1, 4, FREE) for name in ("first", "second")]
    candidates = {"first": sorted(A), "second": sorted(A)}
    (result,) = walk_forward(
        bars, candidates, twins, folds(START, date(2026, 5, 1)), scope="BTC", min_train_events=2
    )
    assert result.spec.name == "first"


def test_walk_forward_rows_carry_the_fold_and_the_training_result() -> None:
    bars = series(A | B, 3624)
    results = walk_forward(
        bars,
        {"a": sorted(A), "b": sorted(B)},
        SPECS,
        folds(START, date(2026, 6, 1)),
        scope="BTC",
        min_train_events=2,
    )
    rows = stat_rows(results, run_id=uuid.uuid4(), dataset_hash="d", code_version="t", params_hash="p")
    assert [(r["name"], r["split"], r["fold"]) for r in rows] == [
        ("a", "walk_forward", 0),
        ("b", "walk_forward", 1),
    ]
    assert all(r["passes_claim_rule"] is None and "grade" not in r["details"] for r in rows)
    assert rows[0]["details"]["train"] == {
        "n": 5,
        "hits": 5,
        "hit_rate": 1.0,
        "mean_net": pytest.approx(0.01),
    }
    assert rows[0]["period_start"] == datetime(2026, 4, 1, tzinfo=UTC)

"""Walk-forward: choose a variant on a rolling training window, then measure it on the following month(s).

Fold ``k`` trains on months ``[k, k + train)`` and tests on ``[k + train, k + train + test)`` counted from the
start (UTC month starts), so the test windows follow each other without overlap. The choice uses training data
only: the spec with the highest mean net return among specs with at least ``min_train_events`` training
events (ties: the first in ``specs``), as Phase 2 part B did (docs/upgrade/GITHUB_RESEARCH_REPORT.md §5.3).
Test results are stored with ``split='walk_forward'`` and their fold; they measure what choosing costs out of
sample and are never judged by the claim rule.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from app.research.backtest import Split
from app.research.events import WALK_FORWARD, EventSpec, EventStudy, baseline_returns, study
from app.research.stats import Summary, summarize
from app.ta.bars import Bar
from app.ta.paper import CostModel

TRAIN = "train"
# Phase 2 part B: a configuration needed at least 10 training trades to be chosen.
MIN_TRAIN_EVENTS = 10


@dataclass(frozen=True, slots=True)
class Fold:
    index: int
    train: Split
    test: Split


def folds(start: date, end: date, *, train_months: int = 3, test_months: int = 1) -> list[Fold]:
    """Every fold whose test window ends by ``end``; ``start`` and ``end`` are first days of a month."""
    if start.day != 1 or end.day != 1:
        raise ValueError("walk-forward periods start and end on the first day of a month")
    if train_months < 1 or test_months < 1:
        raise ValueError("train_months and test_months must be at least 1")
    result: list[Fold] = []
    while True:
        index = len(result)
        train_start = _add_months(start, index * test_months)
        test_start = _add_months(train_start, train_months)
        test_end = _add_months(test_start, test_months)
        if test_end > end:
            return result
        result.append(
            Fold(
                index=index,
                train=Split(TRAIN, _ms(train_start), _ms(test_start)),
                test=Split(WALK_FORWARD, _ms(test_start), _ms(test_end)),
            )
        )


def walk_forward(
    bars: Sequence[Bar],
    candidates: Mapping[str, Sequence[int]],
    specs: Sequence[EventSpec],
    folds: Sequence[Fold],
    *,
    scope: str,
    min_train_events: int = MIN_TRAIN_EVENTS,
) -> list[EventStudy]:
    """Test result of the chosen spec per fold (``train`` holds its training result).

    ``candidates`` maps each spec name to its signal indices in ``bars``. A fold where no spec has enough
    training events gives no result.
    """
    baselines: dict[tuple[Split, int, CostModel], Summary] = {}

    def run(spec: EventSpec, split: Split, fold: int) -> EventStudy:
        key = (split, spec.horizon, spec.cost_model)
        if key not in baselines:
            baselines[key] = summarize(baseline_returns(bars, split, spec.horizon, spec.cost_model))
        return study(
            bars, candidates[spec.name], spec, split, scope=scope, fold=fold, baseline=baselines[key]
        )

    results: list[EventStudy] = []
    for fold in folds:
        chosen: EventStudy | None = None
        best = 0.0
        for spec in specs:
            trained = run(spec, fold.train, fold.index)
            mean = trained.events.mean
            if trained.events.n < min_train_events or mean is None:
                continue
            if chosen is None or mean > best:
                chosen, best = trained, mean
        if chosen is None:
            continue
        tested = run(chosen.spec, fold.test, fold.index)
        results.append(dataclasses.replace(tested, train=chosen.events))
    return results


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)

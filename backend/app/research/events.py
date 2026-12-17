"""Generic event study for any signal (M6; claim rule in docs/upgrade/AGENT_DESIGN.md §8).

A signal at candle ``i`` is known at its close: entry at the open of ``i + 1``, exit at the close of
``i + horizon``, net of the cost model's fee, slippage and sell tax; a hit is a net return above zero.
Every signal is measured as a long trade (spot, long only), so a bearish pattern that works shows a
negative edge and never passes the claim rule. Events and the baseline (every candle of the same split and
series) only use candles whose exit lies inside the split, so no outcome reaches into the next split. By
default an event counts only after the previous event's exit (``non_overlapping``); ``EventSpec.overlap``
counts every signal (Phase 2 reproduction, SPEC E2-13). The p-value is the exact binomial test of the hit
rate against the baseline hit rate. ``with_bh`` adjusts the tests it is given as one family; ``stat_rows``
adds the claim rule and grade from the in-sample and out-of-sample studies of the same spec and scope.

Bars must be contiguous (no missing candles); callers check ``app.ta.bars.gaps`` first.
"""

from __future__ import annotations

import dataclasses
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.market.timeframes import MINUTE_MS, Timeframe
from app.research.backtest import Claim, Split, claim_rule, non_overlapping
from app.research.stats import Summary, benjamini_hochberg, binomial_greater, summarize
from app.ta.bars import Bar
from app.ta.paper import CostModel

IN_SAMPLE = "in_sample"
OUT_OF_SAMPLE = "out_of_sample"
WALK_FORWARD = "walk_forward"


@dataclass(frozen=True, slots=True)
class EventSpec:
    """One test: ``name`` includes the variant (e.g. ``pattern.bullish_engulfing+ctx>=5``)."""

    name: str
    timeframe: str
    detector_version: int
    horizon: int  # candles
    cost_model: CostModel
    overlap: bool = False

    def __post_init__(self) -> None:
        Timeframe(self.timeframe)  # ValueError for an unknown timeframe
        if self.horizon < 1:
            raise ValueError("horizon must be at least one candle")


@dataclass(frozen=True, slots=True)
class EventOutcome:
    index: int  # the signal candle
    entry_price: float  # open of index + 1
    exit_price: float  # close of index + horizon
    ret_gross: float
    ret_net: float
    mae: float  # lowest low while held, relative to the entry price, before costs
    mfe: float  # highest high while held, relative to the entry price, before costs


def outcome_at(bars: Sequence[Bar], signal_index: int, horizon: int, costs: CostModel) -> EventOutcome | None:
    """Outcome of a signal at ``signal_index``; None while the exit candle is not in ``bars``."""
    if horizon < 1:
        raise ValueError("horizon must be at least one candle")
    if signal_index < 0 or signal_index + horizon >= len(bars):
        return None
    entry = bars[signal_index + 1].open
    exit_price = bars[signal_index + horizon].close
    held = bars[signal_index + 1 : signal_index + horizon + 1]
    return EventOutcome(
        index=signal_index,
        entry_price=entry,
        exit_price=exit_price,
        ret_gross=exit_price / entry - 1.0,
        ret_net=costs.net_return(entry, exit_price),
        mae=min(bar.low for bar in held) / entry - 1.0,
        mfe=max(bar.high for bar in held) / entry - 1.0,
    )


@dataclass(frozen=True, slots=True)
class EventStudy:
    spec: EventSpec
    scope: str  # asset or ALL
    split: str  # full, in_sample, out_of_sample or walk_forward
    fold: int | None  # walk-forward fold, else None
    events: Summary
    baseline: Summary
    mae_mean: float | None
    mfe_mean: float | None
    p_value: float
    period_start: int  # ms, inclusive: the split's bounds
    period_end: int  # ms, exclusive
    q_value: float = 1.0
    train: Summary | None = None  # walk-forward: training result of the spec chosen for this fold

    @property
    def edge(self) -> float | None:
        """Hit rate minus baseline hit rate."""
        if self.events.hit_rate is None or self.baseline.hit_rate is None:
            return None
        return self.events.hit_rate - self.baseline.hit_rate


def eligible_indices(bars: Sequence[Bar], split: Split, horizon: int) -> list[int]:
    """Candles of the split whose exit candle (``i + horizon``) is inside the split as well."""
    return [
        i
        for i in range(len(bars) - horizon)
        if split.contains(bars[i].open_time) and split.contains(bars[i + horizon].open_time)
    ]


def baseline_returns(bars: Sequence[Bar], split: Split, horizon: int, costs: CostModel) -> list[float]:
    """Net return of the same trade from every eligible candle of the split."""
    return [
        costs.net_return(bars[i + 1].open, bars[i + horizon].close)
        for i in eligible_indices(bars, split, horizon)
    ]


def event_outcomes(
    bars: Sequence[Bar], signal_indices: Sequence[int], spec: EventSpec, split: Split
) -> list[EventOutcome]:
    """Outcomes of the eligible signals, oldest first (non-overlapping unless ``spec.overlap``)."""
    horizon = spec.horizon
    chosen = sorted(
        {
            i
            for i in signal_indices
            if 0 <= i < len(bars) - horizon
            and split.contains(bars[i].open_time)
            and split.contains(bars[i + horizon].open_time)
        }
    )
    if not spec.overlap:
        chosen = non_overlapping(chosen, spec.horizon)
    outcomes: list[EventOutcome] = []
    for i in chosen:
        result = outcome_at(bars, i, spec.horizon, spec.cost_model)
        if result is not None:  # always set for an eligible index
            outcomes.append(result)
    return outcomes


def from_outcomes(
    spec: EventSpec,
    split: Split,
    events: Sequence[EventOutcome],
    baseline: Summary,
    *,
    scope: str,
    fold: int | None = None,
) -> EventStudy:
    """The study of given outcomes; pooled scopes (ALL) pass the outcomes and baseline of every series."""
    summary = summarize([o.ret_net for o in events])
    p_value = (
        binomial_greater(summary.hits, summary.n, baseline.hit_rate)
        if summary.n and baseline.hit_rate is not None
        else 1.0
    )
    return EventStudy(
        spec=spec,
        scope=scope,
        split=split.name,
        fold=fold,
        events=summary,
        baseline=baseline,
        mae_mean=_mean([o.mae for o in events]),
        mfe_mean=_mean([o.mfe for o in events]),
        p_value=p_value,
        period_start=split.start,
        period_end=split.end,
    )


def study(
    bars: Sequence[Bar],
    signal_indices: Sequence[int],
    spec: EventSpec,
    split: Split,
    *,
    scope: str,
    fold: int | None = None,
    baseline: Summary | None = None,
) -> EventStudy:
    """Event study of one series; ``baseline``: a precomputed ``summarize(baseline_returns(...))``."""
    if baseline is None:
        baseline = summarize(baseline_returns(bars, split, spec.horizon, spec.cost_model))
    events = event_outcomes(bars, signal_indices, spec, split)
    return from_outcomes(spec, split, events, baseline, scope=scope, fold=fold)


def with_bh(studies: Sequence[EventStudy]) -> list[EventStudy]:
    """Benjamini-Hochberg q-values over the given studies as one family, in their order."""
    q_values = benjamini_hochberg([s.p_value for s in studies])
    return [dataclasses.replace(s, q_value=q) for s, q in zip(studies, q_values, strict=True)]


def claims(studies: Sequence[EventStudy]) -> dict[tuple[EventSpec, str], Claim]:
    """Claim rule and grade per (spec, scope) that has an out-of-sample study; folds are not judged."""
    found: dict[tuple[EventSpec, str, str], EventStudy] = {}
    for s in studies:
        if s.fold is not None or s.split not in (IN_SAMPLE, OUT_OF_SAMPLE):
            continue
        key = (s.spec, s.scope, s.split)
        if key in found:
            raise ValueError(f"two {s.split} studies of {s.spec.name} for {s.scope}")
        found[key] = s
    result: dict[tuple[EventSpec, str], Claim] = {}
    for (spec, scope, split), oos in found.items():
        if split != OUT_OF_SAMPLE:
            continue
        ins = found.get((spec, scope, IN_SAMPLE))
        result[(spec, scope)] = claim_rule(
            n_oos=oos.events.n,
            q_oos=oos.q_value,
            edge_is=ins.edge if ins is not None else None,
            edge_oos=oos.edge,
            mean_oos=oos.events.mean,
            wilson_lo_oos=oos.events.wilson_lo,
            baseline_hit_oos=oos.baseline.hit_rate,
        )
    return result


def horizon_label(timeframe: str, candles: int) -> str:
    """Duration of ``candles`` candles: ``30m``, ``4h``, ``1d``."""
    minutes = Timeframe(timeframe).duration_ms // MINUTE_MS * candles
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def stat_rows(
    studies: Sequence[EventStudy],
    *,
    run_id: uuid.UUID,
    dataset_hash: str,
    code_version: str,
    params_hash: str,
) -> list[dict[str, Any]]:
    """``signal_stats`` rows (with ``fold``, migration 0016), one per study, in the order given.

    Out-of-sample rows carry ``passes_claim_rule`` and ``details.grade``; other rows have None.
    """
    judged = claims(studies)
    rows: list[dict[str, Any]] = []
    for s in studies:
        spec = s.spec
        claim = judged.get((spec, s.scope)) if s.split == OUT_OF_SAMPLE and s.fold is None else None
        details: dict[str, Any] = {
            "horizon_candles": spec.horizon,
            "baseline_n": s.baseline.n,
            "edge": s.edge,
            "events": "every signal (overlapping)" if spec.overlap else "non-overlapping",
            "outcome": "long: entry next open, exit close at signal + horizon, net after costs",
            "costs": spec.cost_model.as_dict(),
        }
        if claim is not None:
            details |= {"grade": claim.grade, "claim_failures": list(claim.reasons)}
        if s.train is not None:
            details["train"] = {
                "n": s.train.n,
                "hits": s.train.hits,
                "hit_rate": s.train.hit_rate,
                "mean_net": s.train.mean,
            }
        events = s.events
        rows.append(
            {
                "run_id": run_id,
                "name": spec.name,
                "detector_version": spec.detector_version,
                "timeframe": spec.timeframe,
                "scope": s.scope,
                "params_hash": params_hash,
                "dataset_hash": dataset_hash,
                "period_start": _moment(s.period_start),
                "period_end": _moment(s.period_end),
                "split": s.split,
                "fold": s.fold,
                "horizon": horizon_label(spec.timeframe, spec.horizon),
                "cost_model": spec.cost_model.name,
                "n": events.n,
                "hits": events.hits,
                "hit_rate": events.hit_rate,
                "wilson_lo": events.wilson_lo,
                "wilson_hi": events.wilson_hi,
                "mean_net": events.mean,
                "median_net": events.median,
                "profit_factor": events.profit_factor,
                "mae_mean": s.mae_mean,
                "mfe_mean": s.mfe_mean,
                "baseline_hit_rate": s.baseline.hit_rate,
                "baseline_mean_net": s.baseline.mean,
                "p_value": s.p_value,
                "bh_q": s.q_value,
                "passes_claim_rule": claim.passes if claim is not None else None,
                "code_version": code_version,
                "details": details,
            }
        )
    return rows


def _mean(values: Sequence[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


def _moment(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)

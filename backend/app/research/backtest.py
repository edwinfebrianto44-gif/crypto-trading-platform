"""Historical test of a signal rule on stored candles (docs/SIGNALS.md).

Two views, both with the cost model's fee, slippage and sell tax:

1. Strategy: follow every BELI and JUAL, long only, one position per asset, as someone acting on the
   messages would. Compared with buying at the start and holding to the end.
2. Event study (the test behind the claim rules, docs/upgrade/AGENT_DESIGN.md §8): what happened 1, 3 and 7
   days after a BELI or JUAL started, compared with the same horizon from every candle (baseline). Only the
   first candle of a run of identical signals counts, and events of one series do not overlap.

The period is split into in-sample and out-of-sample. Nothing is fitted: the rule's numbers were fixed
before the test ran, so the split only checks that a result keeps its direction.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.research.stats import Summary, benjamini_hochberg, binomial_greater, summarize
from app.ta.bars import Bar, dataset_hash, gaps
from app.ta.paper import ClosedTrade, CostModel, Fill, OpenPosition, close_position, fill_for
from app.ta.rules import Action, Evaluation, RuleParams, evaluate_series

BACKTEST_VERSION = 1
HORIZONS: tuple[int, ...] = (6, 18, 42)  # candles: 1, 3 and 7 days of 4h candles
WARMUP_CANDLES = 600
ALL_SCOPE = "ALL"
SPLITS = ("full", "in_sample", "out_of_sample")
CLAIM_MIN_OOS = 100
CLAIM_MAX_Q = 0.05
GRADE_A_MARGIN = 0.02
GRADE_C_MIN_OOS = 30


@dataclass(frozen=True, slots=True)
class Split:
    name: str
    start: int  # ms, inclusive
    end: int  # ms, exclusive

    def contains(self, open_time: int) -> bool:
        return self.start <= open_time < self.end


def make_splits(start: int, split_at: int, end: int) -> tuple[Split, Split, Split]:
    if not start < split_at < end:
        raise ValueError("expected start < split < end")
    return (
        Split("full", start, end),
        Split("in_sample", start, split_at),
        Split("out_of_sample", split_at, end),
    )


@dataclass(frozen=True, slots=True)
class StrategyResult:
    scope: str
    split: str
    trades: tuple[ClosedTrade, ...]
    total_return: float  # compounded, after costs
    buy_hold_return: float  # buy at the first open, sell at the last close, after costs
    max_drawdown: float  # of the value marked at every close (0 or negative)
    exposure: float  # share of candles with a position
    candles: int


@dataclass(frozen=True, slots=True)
class EventStats:
    action: Action
    horizon: int
    scope: str
    split: str
    events: Summary
    baseline: Summary
    mae_mean: float | None
    mfe_mean: float | None
    p_value: float
    q_value: float = 1.0

    @property
    def edge(self) -> float | None:
        """Hit rate minus baseline hit rate."""
        if self.events.hit_rate is None or self.baseline.hit_rate is None:
            return None
        return self.events.hit_rate - self.baseline.hit_rate


@dataclass(frozen=True, slots=True)
class Claim:
    """Claim rule and evidence grade of one (action, horizon, scope) test, judged out-of-sample."""

    passes: bool
    grade: str
    reasons: tuple[str, ...]


EventKey = tuple[Action, int, str, str]  # action, horizon, scope, split
ClaimKey = tuple[Action, int, str]  # action, horizon, scope


@dataclass(frozen=True, slots=True)
class BacktestResult:
    params: RuleParams
    costs: CostModel
    horizons: tuple[int, ...]
    splits: tuple[Split, ...]
    assets: tuple[str, ...]
    dataset_hash: str
    candles: dict[str, int]
    gaps: dict[str, list[tuple[int, int]]]
    strategy: tuple[StrategyResult, ...]
    events: dict[EventKey, EventStats]
    claims: dict[ClaimKey, Claim]

    def event(self, action: Action, horizon: int, scope: str, split: str) -> EventStats:
        return self.events[(action, horizon, scope, split)]

    def strategy_for(self, scope: str, split: str) -> StrategyResult | None:
        return next((r for r in self.strategy if r.scope == scope and r.split == split), None)


# --------------------------------------------------------------------------- strategy
def simulate(
    bars: Sequence[Bar],
    evaluations: Sequence[Evaluation | None],
    split: Split,
    costs: CostModel,
    *,
    scope: str,
    duration_ms: int,
) -> StrategyResult | None:
    """Follow every signal inside ``split``; a position still open at the end is sold at the last close."""
    indices = [i for i, bar in enumerate(bars) if split.contains(bar.open_time)]
    if not indices:
        return None
    first, last = indices[0], indices[-1]
    # The decision at the close just before the period is known at its start, so it may be acted on.
    before = evaluations[first - 1] if first > 0 else None
    previous = before.action if before is not None else None
    position: OpenPosition | None = None
    entry_index = first
    equity = peak = 1.0
    worst = 0.0
    in_market = 0
    trades: list[ClosedTrade] = []
    for i in indices:
        bar = bars[i]
        fill = fill_for(previous, holding=position is not None)
        if fill is Fill.ENTER:
            position = OpenPosition(
                entry_signal_time=bars[i - 1].open_time, entry_time=bar.open_time, entry_price=bar.open
            )
            entry_index = i
        elif fill is Fill.EXIT and position is not None:
            trade = close_position(
                position,
                exit_signal_time=bars[i - 1].open_time,
                exit_time=bar.open_time,
                exit_price=bar.open,
                exit_reason="signal",
                held=bars[entry_index:i],
                costs=costs,
            )
            trades.append(trade)
            equity *= 1 + trade.ret_net
            position = None
        value = equity * (1 + costs.net_return(position.entry_price, bar.close)) if position else equity
        in_market += position is not None
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
        evaluation = evaluations[i]
        previous = evaluation.action if evaluation is not None else None
    if position is not None:
        trade = close_position(
            position,
            exit_signal_time=None,
            exit_time=bars[last].open_time + duration_ms,
            exit_price=bars[last].close,
            exit_reason="period_end",
            held=bars[entry_index : last + 1],
            costs=costs,
        )
        trades.append(trade)
        equity *= 1 + trade.ret_net
    return StrategyResult(
        scope=scope,
        split=split.name,
        trades=tuple(trades),
        total_return=equity - 1,
        buy_hold_return=costs.net_return(bars[first].open, bars[last].close),
        max_drawdown=worst,
        exposure=in_market / len(indices),
        candles=len(indices),
    )


def combine(results: Sequence[StrategyResult], split: str) -> StrategyResult:
    """Equal-weight view over assets: average returns, pooled trades, worst drawdown."""
    count = len(results)
    return StrategyResult(
        scope=ALL_SCOPE,
        split=split,
        trades=tuple(trade for result in results for trade in result.trades),
        total_return=sum(r.total_return for r in results) / count,
        buy_hold_return=sum(r.buy_hold_return for r in results) / count,
        max_drawdown=min(r.max_drawdown for r in results),
        exposure=sum(r.exposure for r in results) / count,
        candles=sum(r.candles for r in results),
    )


# --------------------------------------------------------------------------- event study
def onsets(evaluations: Sequence[Evaluation | None], indices: Sequence[int], action: Action) -> list[int]:
    """Candles where ``action`` starts: this candle has it and the one before does not."""
    found: list[int] = []
    for i in indices:
        current = evaluations[i]
        if current is None or current.action is not action:
            continue
        before = evaluations[i - 1] if i > 0 else None
        if before is None or before.action is not action:
            found.append(i)
    return found


def non_overlapping(indices: Sequence[int], horizon: int) -> list[int]:
    """Keep an event only after the previous kept event's horizon has passed."""
    kept: list[int] = []
    last = -(10**12)
    for i in indices:
        if i >= last + horizon + 1:
            kept.append(i)
            last = i
    return kept


@dataclass(frozen=True, slots=True)
class Outcome:
    value: float
    mae: float
    mfe: float


def outcome_value(bars: Sequence[Bar], i: int, horizon: int, action: Action, costs: CostModel) -> float:
    """Act at the next open after candle ``i`` and look at the close of candle ``i + horizon``.

    BELI: return of buying then and selling at that close, after costs. JUAL: the fall avoided by selling
    then instead of holding (positive when the price fell). No costs for JUAL: a holder pays the selling
    costs whenever they sell, and the cost of buying back is part of the strategy view.
    """
    entry, final = bars[i + 1].open, bars[i + horizon].close
    return costs.net_return(entry, final) if action is Action.BUY else 1.0 - final / entry


def outcome(bars: Sequence[Bar], i: int, horizon: int, action: Action, costs: CostModel) -> Outcome:
    """``outcome_value`` plus the lowest low and highest high while held, relative to the entry price."""
    entry = bars[i + 1].open
    held = bars[i + 1 : i + horizon + 1]
    return Outcome(
        value=outcome_value(bars, i, horizon, action, costs),
        mae=min(bar.low for bar in held) / entry - 1.0,
        mfe=max(bar.high for bar in held) / entry - 1.0,
    )


def eligible(
    bars: Sequence[Bar], evaluations: Sequence[Evaluation | None], split: Split, horizon: int
) -> list[int]:
    """Candles of the split whose outcome candle is inside the split as well (no leak into the next one)."""
    return [
        i
        for i, bar in enumerate(bars)
        if split.contains(bar.open_time)
        and evaluations[i] is not None
        and i + horizon < len(bars)
        and split.contains(bars[i + horizon].open_time)
    ]


@dataclass(slots=True)
class _Sample:
    events: list[Outcome] = field(default_factory=list)
    baseline: list[float] = field(default_factory=list)


def _event_stats(action: Action, horizon: int, scope: str, split: str, sample: _Sample) -> EventStats:
    events = summarize([o.value for o in sample.events])
    baseline = summarize(sample.baseline)
    p_value = (
        binomial_greater(events.hits, events.n, baseline.hit_rate)
        if events.n and baseline.hit_rate is not None
        else 1.0
    )
    count = len(sample.events)
    return EventStats(
        action=action,
        horizon=horizon,
        scope=scope,
        split=split,
        events=events,
        baseline=baseline,
        mae_mean=sum(o.mae for o in sample.events) / count if count else None,
        mfe_mean=sum(o.mfe for o in sample.events) / count if count else None,
        p_value=p_value,
    )


def claim_rule(
    *,
    n_oos: int,
    q_oos: float,
    edge_is: float | None,
    edge_oos: float | None,
    mean_oos: float | None,
    wilson_lo_oos: float | None,
    baseline_hit_oos: float | None,
) -> Claim:
    """Claim rule and evidence grade from the in-sample and out-of-sample results of one test.

    Passes with n OOS >= 100, BH q OOS <= 0.05 and a hit rate above the baseline both in-sample and
    out-of-sample (``edge_*``); costs are counted because every outcome is net of them. Grade A: passes, mean
    net OOS > 0 and the Wilson lower bound OOS above the baseline hit rate + 2 points; B: passes and mean net
    OOS > 0; C: n OOS >= 30; D: otherwise.
    """
    reasons: list[str] = []
    if n_oos < CLAIM_MIN_OOS:
        reasons.append(f"n OOS {n_oos} < {CLAIM_MIN_OOS}")
    if q_oos > CLAIM_MAX_Q:
        reasons.append(f"q OOS {q_oos:.3g} > {CLAIM_MAX_Q}")
    if edge_is is None or edge_oos is None or edge_is <= 0 or edge_oos <= 0:
        reasons.append("not better than the baseline both in-sample and out-of-sample")
    passes = not reasons
    if passes and mean_oos is not None and mean_oos > 0:
        strong = (
            wilson_lo_oos is not None
            and baseline_hit_oos is not None
            and wilson_lo_oos > baseline_hit_oos + GRADE_A_MARGIN
        )
        grade = "A" if strong else "B"
    elif n_oos >= GRADE_C_MIN_OOS:
        grade = "C"
    else:
        grade = "D"
    return Claim(passes=passes, grade=grade, reasons=tuple(reasons))


def judge(in_sample: EventStats, out_of_sample: EventStats) -> Claim:
    """``claim_rule`` for one (action, horizon, scope) test of the rule backtest."""
    return claim_rule(
        n_oos=out_of_sample.events.n,
        q_oos=out_of_sample.q_value,
        edge_is=in_sample.edge,
        edge_oos=out_of_sample.edge,
        mean_oos=out_of_sample.events.mean,
        wilson_lo_oos=out_of_sample.events.wilson_lo,
        baseline_hit_oos=out_of_sample.baseline.hit_rate,
    )


# --------------------------------------------------------------------------- run
def run_backtest(
    series: Mapping[str, Sequence[Bar]],
    *,
    start: int,
    split_at: int,
    end: int,
    params: RuleParams,
    costs: CostModel,
    duration_ms: int,
    horizons: Sequence[int] = HORIZONS,
) -> BacktestResult:
    """``series``: per asset, candles from the warm-up before ``start`` up to ``end`` (exclusive)."""
    splits = make_splits(start, split_at, end)
    assets = tuple(sorted(series))
    evaluations = {asset: evaluate_series(series[asset], params) for asset in assets}

    strategy: list[StrategyResult] = []
    for split in splits:
        per_asset = [
            result
            for asset in assets
            if (
                result := simulate(
                    series[asset], evaluations[asset], split, costs, scope=asset, duration_ms=duration_ms
                )
            )
        ]
        strategy.extend(per_asset)
        if per_asset:
            strategy.append(combine(per_asset, split.name))

    events: dict[EventKey, EventStats] = {}
    for split in splits:
        family: list[EventStats] = []
        for action in (Action.BUY, Action.SELL):
            for horizon in horizons:
                pooled = _Sample()
                for asset in assets:
                    bars, evals = series[asset], evaluations[asset]
                    candidates = eligible(bars, evals, split, horizon)
                    sample = _Sample(
                        events=[
                            outcome(bars, i, horizon, action, costs)
                            for i in non_overlapping(onsets(evals, candidates, action), horizon)
                        ],
                        baseline=[outcome_value(bars, i, horizon, action, costs) for i in candidates],
                    )
                    pooled.events.extend(sample.events)
                    pooled.baseline.extend(sample.baseline)
                    family.append(_event_stats(action, horizon, asset, split.name, sample))
                family.append(_event_stats(action, horizon, ALL_SCOPE, split.name, pooled))
        # Benjamini-Hochberg within each split, over every test of this run.
        q_values = benjamini_hochberg([stats.p_value for stats in family])
        for stats, q_value in zip(family, q_values, strict=True):
            events[(stats.action, stats.horizon, stats.scope, stats.split)] = _with_q(stats, q_value)

    claims: dict[ClaimKey, Claim] = {
        (action, horizon, scope): judge(
            events[(action, horizon, scope, "in_sample")], events[(action, horizon, scope, "out_of_sample")]
        )
        for action in (Action.BUY, Action.SELL)
        for horizon in horizons
        for scope in (*assets, ALL_SCOPE)
    }
    return BacktestResult(
        params=params,
        costs=costs,
        horizons=tuple(horizons),
        splits=splits,
        assets=assets,
        dataset_hash=dataset_hash(series.items()),
        candles={asset: len(series[asset]) for asset in assets},
        gaps={asset: gaps(series[asset], duration_ms) for asset in assets},
        strategy=tuple(strategy),
        events=events,
        claims=claims,
    )


def horizon_label(candles: int, candle_hours: int = 4) -> str:
    hours = candles * candle_hours
    return f"{hours // 24}d" if hours % 24 == 0 else f"{hours}h"


def stat_rows(
    result: BacktestResult, *, run_id: uuid.UUID, code_version: str, timeframe: str, name: str, version: int
) -> list[dict[str, Any]]:
    """``signal_stats`` rows: one per event-study test and one per strategy scope and split."""

    def moment(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, UTC)

    periods = {split.name: (moment(split.start), moment(split.end)) for split in result.splits}
    common = {
        "run_id": run_id,
        "detector_version": version,
        "timeframe": timeframe,
        "params_hash": result.params.params_hash,
        "dataset_hash": result.dataset_hash,
        "cost_model": result.costs.name,
        "code_version": code_version,
    }
    rows: list[dict[str, Any]] = []
    for (action, horizon, scope, split), stats in result.events.items():
        claim = result.claims.get((action, horizon, scope)) if split == "out_of_sample" else None
        events = stats.events
        rows.append(
            common
            | _summary_columns(events)
            | {
                "name": f"{name}.{action.value}",
                "scope": scope,
                "period_start": periods[split][0],
                "period_end": periods[split][1],
                "split": split,
                "horizon": horizon_label(horizon),
                "mae_mean": stats.mae_mean,
                "mfe_mean": stats.mfe_mean,
                "baseline_hit_rate": stats.baseline.hit_rate,
                "baseline_mean_net": stats.baseline.mean,
                "p_value": stats.p_value,
                "bh_q": stats.q_value,
                "passes_claim_rule": claim.passes if claim else None,
                "details": {
                    "horizon_candles": horizon,
                    "baseline_n": stats.baseline.n,
                    "edge": stats.edge,
                    "events": "first candle of a run, non-overlapping",
                    "outcome": "net return after costs" if action is Action.BUY else "fall avoided, no costs",
                }
                | ({"grade": claim.grade, "claim_failures": list(claim.reasons)} if claim else {}),
            }
        )
    for strategy in result.strategy:
        trades = summarize([t.ret_net for t in strategy.trades])
        rows.append(
            common
            | _summary_columns(trades)
            | {
                "name": f"{name}.strategy",
                "scope": strategy.scope,
                "period_start": periods[strategy.split][0],
                "period_end": periods[strategy.split][1],
                "split": strategy.split,
                "horizon": "until_sell",
                "mae_mean": _mean([t.mae for t in strategy.trades]),
                "mfe_mean": _mean([t.mfe for t in strategy.trades]),
                # Descriptive only: no baseline test and no claim for the strategy view.
                "baseline_hit_rate": None,
                "baseline_mean_net": None,
                "p_value": None,
                "bh_q": None,
                "passes_claim_rule": None,
                "details": {
                    "total_return": strategy.total_return,
                    "buy_hold_return": strategy.buy_hold_return,
                    "max_drawdown": strategy.max_drawdown,
                    "exposure": strategy.exposure,
                    "candles": strategy.candles,
                    "closed_at_period_end": sum(t.exit_reason == "period_end" for t in strategy.trades),
                },
            }
        )
    return rows


def _summary_columns(summary: Summary) -> dict[str, Any]:
    return {
        "n": summary.n,
        "hits": summary.hits,
        "hit_rate": summary.hit_rate,
        "wilson_lo": summary.wilson_lo,
        "wilson_hi": summary.wilson_hi,
        "mean_net": summary.mean,
        "median_net": summary.median,
        "profit_factor": summary.profit_factor,
    }


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _with_q(stats: EventStats, q_value: float) -> EventStats:
    return EventStats(
        action=stats.action,
        horizon=stats.horizon,
        scope=stats.scope,
        split=stats.split,
        events=stats.events,
        baseline=stats.baseline,
        mae_mean=stats.mae_mean,
        mfe_mean=stats.mfe_mean,
        p_value=stats.p_value,
        q_value=q_value,
    )

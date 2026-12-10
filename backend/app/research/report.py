"""Plain-text report of a backtest, for the CLI (docs/SIGNALS.md explains how to read it)."""

from __future__ import annotations

from datetime import UTC, datetime

from app.research.backtest import ALL_SCOPE, BacktestResult, EventStats, StrategyResult, horizon_label
from app.research.stats import summarize
from app.ta.rules import RULE_NAME, RULE_VERSION, Action

ACTION_LABELS = {Action.BUY: "BELI", Action.SELL: "JUAL", Action.HOLD: "HOLD"}
SPLIT_LABELS = {"full": "full", "in_sample": "IS", "out_of_sample": "OOS"}


def _date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


def pct(value: float | None, digits: int = 2, *, signed: bool = True) -> str:
    if value is None:
        return "-"
    return f"{value * 100:+.{digits}f}%" if signed else f"{value * 100:.{digits}f}%"


def _interval(lo: float | None, hi: float | None) -> str:
    if lo is None or hi is None:
        return "-"
    return f"{lo * 100:.0f}-{hi * 100:.0f}%"


def _rate(value: float | None) -> str:
    return pct(value, 0, signed=False)


def _strategy_row(result: StrategyResult) -> str:
    trades = summarize([t.ret_net for t in result.trades])
    columns = [
        f"{result.scope:5}",
        f"{SPLIT_LABELS[result.split]:4}",
        f"{trades.n:6}",
        f"{_rate(trades.hit_rate):>5}",
        f"{_interval(trades.wilson_lo, trades.wilson_hi):>9}",
        f"{pct(trades.mean):>8}",
        f"{pct(trades.median):>8}",
        f"{pct(result.total_return, 1):>8}",
        f"{pct(result.buy_hold_return, 1):>8}",
        f"{pct(result.max_drawdown, 1):>8}",
        f"{_rate(result.exposure):>5}",
    ]
    return " ".join(columns)


def _event_row(stats: EventStats) -> str:
    events, base = stats.events, stats.baseline
    columns = [
        f"{ACTION_LABELS[stats.action]:4}",
        f"{horizon_label(stats.horizon):>3}",
        f"{stats.scope:5}",
        f"{SPLIT_LABELS[stats.split]:4}",
        f"{events.n:5}",
        f"{_rate(events.hit_rate):>5}",
        f"{_interval(events.wilson_lo, events.wilson_hi):>9}",
        f"{_rate(base.hit_rate):>5}",
        f"{pct(events.mean):>8}",
        f"{pct(base.mean):>8}",
        f"{stats.p_value:7.3f}",
        f"{stats.q_value:6.3f}",
    ]
    return " ".join(columns)


def render(result: BacktestResult, *, detail: bool = False) -> list[str]:
    full, in_sample, out_of_sample = result.splits
    costs = result.costs
    gaps = {asset: found for asset, found in result.gaps.items() if found}
    lines = [
        f"Signal rule {RULE_NAME} v{RULE_VERSION} (params {result.params.params_hash}) on closed 4h candles",
        f"Costs (assumption, {costs.name}): fee {costs.fee:.2%} and slippage {costs.slippage:.2%} per side, "
        f"sell tax {costs.sell_tax:.2%}; a round trip at an unchanged price loses {costs.round_trip:.2%}",
        f"Period {_date(full.start)} to {_date(full.end)} UTC; in-sample to {_date(in_sample.end)}, "
        f"out-of-sample from {_date(out_of_sample.start)}",
        "Candles incl. warm-up: " + ", ".join(f"{a} {n}" for a, n in result.candles.items()),
        f"Gaps: {', '.join(f'{a} {len(g)}' for a, g in gaps.items()) if gaps else 'none'}; "
        f"dataset sha256 {result.dataset_hash}",
        "",
        "Strategy: follow every BELI and JUAL, long only, next-open fills, after costs",
        "scope split trades  win%    95% CI avg/trd   median    total buy&hold   max DD   in",
    ]
    for split in ("full", "in_sample", "out_of_sample"):
        for scope in (*result.assets, ALL_SCOPE):
            strategy = result.strategy_for(scope, split)
            if strategy is not None:
                lines.append(_strategy_row(strategy))
    lines += [
        "(ALL: average of the assets' returns, pooled trades, worst drawdown)",
        "",
        "Event study: first candle of each BELI/JUAL run, non-overlapping",
        "(BELI: return after costs; JUAL: fall avoided by selling; base = same horizon from every candle)",
        "sig  hor scope split    n  hit%    95% CI  base   avg     base avg       p      q",
    ]
    scopes = (*result.assets, ALL_SCOPE) if detail else (ALL_SCOPE,)
    for split in ("full", "in_sample", "out_of_sample"):
        for action in (Action.BUY, Action.SELL):
            for horizon in result.horizons:
                for scope in scopes:
                    lines.append(_event_row(result.event(action, horizon, scope, split)))
    passed = [key for key, claim in result.claims.items() if claim.passes]
    grades = {grade: 0 for grade in "ABCD"}
    for claim in result.claims.values():
        grades[claim.grade] += 1
    lines += [
        "",
        f"Claim rule (OOS n >= 100, BH q <= 0.05, better than baseline IS and OOS): "
        f"{len(passed)} of {len(result.claims)} tests pass",
        "Evidence grades: " + ", ".join(f"{grade} {count}" for grade, count in grades.items()),
    ]
    for action, horizon, scope in passed:
        lines.append(f"  passes: {ACTION_LABELS[action]} {horizon_label(horizon)} {scope}")
    return lines

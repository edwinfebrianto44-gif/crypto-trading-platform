"""Reproduction of the Phase 2 event study (docs/upgrade/GITHUB_RESEARCH_REPORT.md §5.2).

The harness is ``docs/upgrade/evidence/phase2/runs/backtest/scripts/es_core.py`` with part A of
``es_validation.py``; its numbers are in ``outputs/es_validation.txt``. Ported here as it ran, not as the
event study of ``events.py`` would do it:

- data: BTCUSDT 15m, 2025-12 to 2026-11 (35,040 candles, no gaps), the period's candles only;
- signal at candle t: the harness's bullish engulfing (t-1 bearish, t bullish, ``open[t] <= close[t-1]``,
  ``close[t] >= open[t-1]``, body t larger than body t-1; not TA-Lib's CDLENGULFING) and Wilder RSI14 < 35
  with the harness's formula (``100 - 100 / (1 + gain / loss)``; 100 without losses, 50 without any
  change); signals in the first 200 candles are ignored (warm-up);
- entry at the open of t+1, exit at the close of t+4, costs fee 0.1% and slippage 0.05% per side, no tax;
  every signal counts (overlapping, SPEC E2-13); signals without an exit candle are dropped;
- in-sample: signal open time before 2026-08-01 (an exit may fall after it); out-of-sample: the rest;
- baseline: the same trade from every candle after the warm-up.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import pairwise
from types import MappingProxyType

from app import __version__
from app.market.timeframes import Timeframe
from app.research.events import outcome_at
from app.research.stats import Summary, summarize
from app.ta.bars import Bar, gaps
from app.ta.paper import CostModel

ES_REPRO_VERSION = 1
CODE_VERSION = f"app {__version__}, es_repro v{ES_REPRO_VERSION}"


@dataclass(frozen=True, slots=True)
class ReproSpec:
    symbol: str
    interval: str
    start: date  # first candle's day (UTC), inclusive
    end: date  # exclusive
    split_at: date  # in-sample: signal candles opening before this day (UTC)
    rsi_period: int
    rsi_max: float
    horizon: int  # candles: entry at the next open, exit at the close of signal + horizon
    warmup: int  # signals in the first ``warmup`` candles are ignored
    costs: CostModel


PHASE2_COSTS = CostModel(name="phase2", fee=0.001, slippage=0.0005, sell_tax=0.0)
PHASE2 = ReproSpec(
    symbol="BTCUSDT",
    interval="15m",
    start=date(2025, 12, 1),
    end=date(2026, 12, 1),
    split_at=date(2026, 8, 1),
    rsi_period=14,
    rsi_max=35.0,
    horizon=4,
    warmup=200,
    costs=PHASE2_COSTS,
)
# (n, hits) from es_validation.txt part A.
EXPECTED: Mapping[str, tuple[int, int]] = MappingProxyType(
    {"all": (126, 24), "in_sample": (87, 15), "out_of_sample": (39, 9)}
)
EXPECTED_BASELINE = (34_836, 5_698)
EXPECTED_ALL = MappingProxyType(
    {
        "hit_rate": 0.19047619047619047,
        "wilson_lo": 0.13147331144653382,
        "wilson_hi": 0.2677940665662556,
        "mean": -0.0033678057937085943,
    }
)
# numpy sums in another order than math.fsum, so the mean may differ in the last digits.
MEAN_REL_TOLERANCE = 1e-9


def harness_rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    """Wilder RSI as ``es_core.rsi_wilder``: first value at index ``period``, None before it."""
    out: list[float | None] = [None] * len(closes)
    changes = [b - a for a, b in pairwise(closes)]
    if len(changes) < period:
        return out
    gains = [c if c > 0 else 0.0 for c in changes]
    losses = [-c if c < 0 else 0.0 for c in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i + 1] = _rsi_value(avg_gain, avg_loss)
    return out


def harness_bullish_engulfing(bars: Sequence[Bar]) -> list[bool]:
    """``es_core.bullish_engulfing``: candle t-1 bearish, t bullish, body t covers and exceeds body t-1."""
    flags = [False] * len(bars)
    for t in range(1, len(bars)):
        prev, cur = bars[t - 1], bars[t]
        flags[t] = (
            prev.close < prev.open
            and cur.close > cur.open
            and cur.open <= prev.close
            and cur.close >= prev.open
            and (cur.close - cur.open) > (prev.open - prev.close)
        )
    return flags


def harness_signals(bars: Sequence[Bar], spec: ReproSpec = PHASE2) -> list[int]:
    """Signal candles after the warm-up: harness engulfing and RSI below ``spec.rsi_max``."""
    rsi = harness_rsi([bar.close for bar in bars], spec.rsi_period)
    engulfing = harness_bullish_engulfing(bars)
    return [
        i
        for i in range(spec.warmup, len(bars))
        if engulfing[i] and (value := rsi[i]) is not None and value < spec.rsi_max
    ]


def reproduce(bars: Sequence[Bar], *, spec: ReproSpec = PHASE2) -> dict[str, Summary]:
    """Net-return summaries ``all``, ``in_sample``, ``out_of_sample`` and ``baseline`` of the harness.

    ``bars``: exactly the period's candles (check with ``dataset_problems``); indices count from its first.
    """
    split_ms = _ms(spec.split_at)
    horizon, costs = spec.horizon, spec.costs
    outcomes = [
        result
        for i in harness_signals(bars, spec)
        if (result := outcome_at(bars, i, horizon, costs)) is not None  # no exit candle: dropped
    ]
    return {
        "all": summarize([o.ret_net for o in outcomes]),
        "in_sample": summarize([o.ret_net for o in outcomes if bars[o.index].open_time < split_ms]),
        "out_of_sample": summarize([o.ret_net for o in outcomes if bars[o.index].open_time >= split_ms]),
        "baseline": summarize(
            [
                costs.net_return(bars[i + 1].open, bars[i + horizon].close)
                for i in range(spec.warmup, len(bars) - horizon)
            ]
        ),
    }


def dataset_problems(bars: Sequence[Bar], spec: ReproSpec = PHASE2) -> list[str]:
    """Why ``bars`` is not the reproduction's dataset (empty when it is)."""
    duration = Timeframe(spec.interval).duration_ms
    start, end = _ms(spec.start), _ms(spec.end)
    if not bars:
        return ["no candles"]
    problems: list[str] = []
    if bars[0].open_time != start:
        problems.append(f"first candle opens at {bars[0].open_time}, expected {start}")
    if bars[-1].open_time != end - duration:
        problems.append(f"last candle opens at {bars[-1].open_time}, expected {end - duration}")
    expected = (end - start) // duration
    if len(bars) != expected:
        problems.append(f"{len(bars)} candles, expected {expected}")
    found = gaps(bars, duration)
    if found:
        problems.append(f"{len(found)} gaps or out-of-order candles, first after {found[0][0]}")
    return problems


def mismatches(results: Mapping[str, Summary]) -> list[str]:
    """Differences from the Phase 2 numbers (counts exactly, hit rate and Wilson to 1e-12, mean to 1e-9)."""
    wanted = {**EXPECTED, "baseline": EXPECTED_BASELINE}
    problems: list[str] = []
    for key, (n, hits) in wanted.items():
        found = results.get(key)
        if found is None:
            problems.append(f"{key}: missing")
        elif (found.n, found.hits) != (n, hits):
            problems.append(f"{key}: n {found.n}, hits {found.hits}; Phase 2: n {n}, hits {hits}")
    every = results.get("all")
    if every is not None:
        values = {
            "hit_rate": every.hit_rate,
            "wilson_lo": every.wilson_lo,
            "wilson_hi": every.wilson_hi,
            "mean": every.mean,
        }
        for name, expected in EXPECTED_ALL.items():
            value = values[name]
            tolerance = MEAN_REL_TOLERANCE if name == "mean" else 1e-12
            if value is None or not math.isclose(value, expected, rel_tol=tolerance, abs_tol=0.0):
                problems.append(f"all {name}: {value!r}; Phase 2: {expected!r}")
    return problems


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)

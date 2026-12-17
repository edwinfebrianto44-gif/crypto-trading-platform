"""Live outcomes of stored signals (``signal_outcomes``) and the live degradation rule for grades.

An outcome is due once the exit candle (signal + horizon) has closed, and is computed from stored candles
with the same trade as the event study (``events.outcome_at``). A grade drops one step when the live mean
net return of the last 3 months is negative over at least 100 outcomes (docs/upgrade/AGENT_DESIGN.md §8);
the caller selects the window.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from app.market.timeframes import Timeframe
from app.research.events import EventOutcome, outcome_at
from app.ta.bars import Bar
from app.ta.paper import CostModel

DEGRADE_MIN_N = 100


def outcome_due(open_time_ms: int, timeframe: Timeframe, horizon: int, now_ms: int) -> bool:
    """True once ``open_time + (horizon + 1) x timeframe <= now``: the exit candle has closed."""
    if horizon < 1:
        raise ValueError("horizon must be at least one candle")
    return open_time_ms + (horizon + 1) * timeframe.duration_ms <= now_ms


def live_outcome(
    bars: Sequence[Bar], signal_open_time_ms: int, timeframe: Timeframe, horizon: int, costs: CostModel
) -> EventOutcome | None:
    """Outcome of one stored signal; None until every candle from the signal to the exit is in ``bars``.

    ``bars``: candles of the signal's market and timeframe, oldest first.
    """
    index = next((i for i, bar in enumerate(bars) if bar.open_time == signal_open_time_ms), None)
    if index is None or index + horizon >= len(bars):
        return None
    duration = timeframe.duration_ms
    window = bars[index : index + horizon + 1]
    if any(bar.open_time != signal_open_time_ms + k * duration for k, bar in enumerate(window)):
        return None  # a candle is missing; the gap repair may still fill it
    return outcome_at(bars, index, horizon, costs)


def degraded(live_net_returns: Sequence[float], *, min_n: int = DEGRADE_MIN_N) -> bool:
    """True when at least ``min_n`` live outcomes have a negative mean net return."""
    n = len(live_net_returns)
    return n >= min_n and math.fsum(live_net_returns) / n < 0

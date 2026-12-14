"""``risk_overlay_v1`` (docs/paper-trading/BLUEPRINT.md §6): hold by default; exit or re-enter only when
several 1d and 4h conditions agree. A pure function, so every decision can be replayed from stored inputs.

- X1 exit (trend broken): 1d trend down, 4h trend down, 4h close below the last 4h swing low, 4h MACD
  histogram negative; at least ``min_hold_hours`` since the last entry.
- X2 exit (protection): 4h close at or below the highest 4h close since the entry minus 3 x ATR14, and the
  4h trend down.
- N entry: 1d trend not down, 4h trend up, 4h close above the last 4h swing high, 4h MACD histogram
  positive, 4h volume at least the 20-candle median; at least ``reentry_cooldown_hours`` since the last
  exit and at most ``max_entries_per_24h`` entries in 24 hours.

A missing value never satisfies a condition. Reasons always say how many conditions of each rule held, so
"almost exited" decisions can be evaluated as well.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.paper.config import StrategyParams

HOLD = "hold"
ENTER = "enter"
EXIT = "exit"
SKIP = "skip"


@dataclass(frozen=True, slots=True)
class SleeveState:
    """The 24-hour rules count from decision times (6 decisions = 24 h); ``entry_fill_at`` is when the
    position was really entered, for the highest close since entry (X2)."""

    holding: bool
    last_entry_at: datetime | None = None  # decision time of the last entry
    last_exit_at: datetime | None = None  # decision time of the last exit
    entries_last_24h: int = 0  # entries decided in the 24 h before the decision
    entry_fill_at: datetime | None = None  # fill time of the last entry


@dataclass(frozen=True, slots=True)
class Decision:
    action: str
    reasons: tuple[str, ...]
    checks: dict[str, Any] = field(default_factory=dict)
    # Initial risk of an entry (1R) as a fraction of the 4h close: distance to swing low - 0.5 x ATR.
    risk_fraction: float | None = None


def _number(inputs: Mapping[str, Any], key: str) -> float | None:
    value = inputs.get(key)
    return float(value) if isinstance(value, int | float) else None


def _rule(name: str, conditions: dict[str, bool]) -> tuple[bool, str]:
    met = sum(conditions.values())
    failed = [key for key, ok in conditions.items() if not ok]
    detail = f"{name} {met}/{len(conditions)}"
    return all(conditions.values()), detail + (f" ({', '.join(failed)})" if failed else "")


def _hours_since(moment: datetime | None, now: datetime) -> float | None:
    return None if moment is None else (now - moment) / timedelta(hours=1)


def exit_conditions(
    inputs: Mapping[str, Any], params: StrategyParams
) -> tuple[dict[str, bool], dict[str, bool]]:
    close = _number(inputs, "close_4h")
    swing_low = _number(inputs, "swing_low_4h")
    hist = _number(inputs, "macd_hist_4h")
    atr_value = _number(inputs, "atr_4h")
    peak = _number(inputs, "max_close_since_entry")
    x1 = {
        "trend_1d_down": inputs.get("trend_1d") == "down",
        "trend_4h_down": inputs.get("trend_4h") == "down",
        "close_below_swing_low": close is not None and swing_low is not None and close < swing_low,
        "macd_hist_negative": hist is not None and hist < 0,
    }
    x2 = {
        "below_peak_minus_atr": close is not None
        and peak is not None
        and atr_value is not None
        and close <= peak - params.stop_atr_multiple * atr_value,
        "trend_4h_down": inputs.get("trend_4h") == "down",
    }
    return x1, x2


def entry_conditions(inputs: Mapping[str, Any], params: StrategyParams) -> dict[str, bool]:
    close = _number(inputs, "close_4h")
    swing_high = _number(inputs, "swing_high_4h")
    hist = _number(inputs, "macd_hist_4h")
    ratio = _number(inputs, "volume_ratio_4h")
    return {
        "trend_1d_not_down": inputs.get("trend_1d") in ("up", "neutral"),
        "trend_4h_up": inputs.get("trend_4h") == "up",
        "close_above_swing_high": close is not None and swing_high is not None and close > swing_high,
        "macd_hist_positive": hist is not None and hist > 0,
        "volume_confirmed": ratio is not None and ratio >= params.entry_min_volume_ratio,
    }


def risk_fraction(inputs: Mapping[str, Any], params: StrategyParams) -> float | None:
    close = _number(inputs, "close_4h")
    swing_low = _number(inputs, "swing_low_4h")
    atr_value = _number(inputs, "atr_4h")
    if close is None or swing_low is None or atr_value is None or close <= 0:
        return None
    stop = swing_low - params.risk_atr_buffer * atr_value
    return (close - stop) / close if stop < close else None


def decide(
    inputs: Mapping[str, Any], state: SleeveState, params: StrategyParams, decision_time: datetime
) -> Decision:
    if state.holding:
        x1, x2 = exit_conditions(inputs, params)
        x1_ok, x1_text = _rule("X1", x1)
        x2_ok, x2_text = _rule("X2", x2)
        held = _hours_since(state.last_entry_at, decision_time)
        min_hold_ok = held is None or held >= params.min_hold_hours
        checks = {"X1": x1, "X2": x2, "hours_since_entry": held, "min_hold_ok": min_hold_ok}
        if x2_ok:
            return Decision(EXIT, ("X2", x2_text, x1_text), checks)
        if x1_ok and min_hold_ok:
            return Decision(EXIT, ("X1", x1_text, x2_text), checks)
        reasons = ["hold", x1_text, x2_text]
        if x1_ok:
            reasons.append("X1 blocked: min_hold")
        return Decision(HOLD, tuple(reasons), checks)
    entry = entry_conditions(inputs, params)
    entry_ok, entry_text = _rule("N", entry)
    since_exit = _hours_since(state.last_exit_at, decision_time)
    cooldown_ok = since_exit is None or since_exit >= params.reentry_cooldown_hours
    limit_ok = state.entries_last_24h < params.max_entries_per_24h
    checks = {
        "N": entry,
        "hours_since_exit": since_exit,
        "cooldown_ok": cooldown_ok,
        "entry_limit_ok": limit_ok,
    }
    if entry_ok and cooldown_ok and limit_ok:
        return Decision(ENTER, ("N", entry_text), checks, risk_fraction(inputs, params))
    reasons = ["wait", entry_text]
    if entry_ok and not cooldown_ok:
        reasons.append("N blocked: cooldown")
    if entry_ok and not limit_ok:
        reasons.append("N blocked: entry_limit")
    return Decision(HOLD, tuple(reasons), checks)

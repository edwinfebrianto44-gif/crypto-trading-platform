"""risk_overlay_v1 rules (BLUEPRINT §6): exits and entries need every condition, plus the time limits."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.paper.config import StrategyParams
from app.paper.strategy import ENTER, EXIT, HOLD, SleeveState, decide, risk_fraction

T = datetime(2026, 12, 21, 4, tzinfo=UTC)
P = StrategyParams()


def falling(**overrides: Any) -> dict[str, Any]:
    """Every X1 condition true; X2 false (close well above peak - 3 ATR)."""
    values: dict[str, Any] = {
        "trend_1d": "down",
        "trend_4h": "down",
        "close_4h": 95.0,
        "swing_low_4h": 96.0,
        "swing_high_4h": 104.0,
        "macd_hist_4h": -0.4,
        "atr_4h": 2.0,
        "volume_ratio_4h": 1.3,
        "max_close_since_entry": 100.0,
    }
    return values | overrides


def rising(**overrides: Any) -> dict[str, Any]:
    """Every entry condition true."""
    values: dict[str, Any] = {
        "trend_1d": "neutral",
        "trend_4h": "up",
        "close_4h": 106.0,
        "swing_low_4h": 100.0,
        "swing_high_4h": 104.0,
        "macd_hist_4h": 0.3,
        "atr_4h": 2.0,
        "volume_ratio_4h": 1.0,
        "max_close_since_entry": None,
    }
    return values | overrides


def held(hours: float = 48) -> SleeveState:
    return SleeveState(
        holding=True, last_entry_at=T - timedelta(hours=hours), entry_fill_at=T - timedelta(hours=hours)
    )


def in_cash(hours: float = 48, entries: int = 0) -> SleeveState:
    return SleeveState(holding=False, last_exit_at=T - timedelta(hours=hours), entries_last_24h=entries)


def test_x1_exits_only_when_all_four_conditions_hold() -> None:
    decision = decide(falling(), held(), P, T)
    assert (decision.action, decision.reasons[0]) == (EXIT, "X1")
    almost = decide(falling(macd_hist_4h=0.1), held(), P, T)
    assert almost.action == HOLD
    assert "X1 3/4 (macd_hist_negative)" in almost.reasons


@pytest.mark.parametrize(
    "change",
    [
        {"trend_1d": "neutral"},
        {"trend_4h": "up"},
        {"close_4h": 96.5},
        {"macd_hist_4h": None},
        {"swing_low_4h": None},
    ],
)
def test_a_missing_or_failed_condition_never_exits(change: dict[str, Any]) -> None:
    assert decide(falling(**change), held(), P, T).action == HOLD


def test_x1_waits_24_hours_after_the_entry_decision() -> None:
    blocked = decide(falling(), held(hours=20), P, T)
    assert blocked.action == HOLD
    assert "X1 blocked: min_hold" in blocked.reasons
    # Exactly 24 h after the entry decision: six 4h decisions later.
    assert decide(falling(), held(hours=24), P, T).action == EXIT


def test_x2_protects_without_the_minimum_hold() -> None:
    # 100 - 3 x 2 = 94: a close of 94 with the 4h trend down exits even one decision after entry.
    stop = falling(close_4h=94.0, trend_1d="up", swing_low_4h=90.0, macd_hist_4h=0.2)
    decision = decide(stop, held(hours=4), P, T)
    assert (decision.action, decision.reasons[0]) == (EXIT, "X2")
    assert decide(stop | {"close_4h": 94.01}, held(hours=4), P, T).action == HOLD
    assert decide(stop | {"trend_4h": "neutral"}, held(hours=4), P, T).action == HOLD


def test_entry_needs_all_five_conditions_and_the_time_limits() -> None:
    decision = decide(rising(), in_cash(), P, T)
    assert (decision.action, decision.reasons[0]) == (ENTER, "N")
    # 1R: from the close to swing low - 0.5 ATR = 99; (106 - 99) / 106.
    assert decision.risk_fraction == pytest.approx(7 / 106)
    assert decide(rising(trend_1d="down"), in_cash(), P, T).action == HOLD
    assert decide(rising(volume_ratio_4h=0.99), in_cash(), P, T).action == HOLD
    assert decide(rising(close_4h=104.0), in_cash(), P, T).action == HOLD
    cooldown = decide(rising(), in_cash(hours=20), P, T)
    assert (cooldown.action, cooldown.reasons[-1]) == (HOLD, "N blocked: cooldown")
    limited = decide(rising(), in_cash(entries=1), P, T)
    assert (limited.action, limited.reasons[-1]) == (HOLD, "N blocked: entry_limit")


def test_a_sleeve_that_never_exited_can_enter() -> None:
    assert decide(rising(), SleeveState(holding=False), P, T).action == ENTER


def test_risk_fraction_needs_a_stop_below_the_close() -> None:
    assert risk_fraction(rising(swing_low_4h=120.0), P) is None
    assert risk_fraction(rising(atr_4h=None), P) is None

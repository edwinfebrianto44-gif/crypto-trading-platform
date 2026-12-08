"""Alert Gate for market alerts (blueprint §7), the parts that apply to alerts #2 and #3.

Order: candle closed (the detectors only see closed candles) -> volatility-normalised threshold and minimum
move (detectors) -> confirmation (higher timeframe for price, price or persistence for volume) -> cooldown
per (asset, kind) with escalation passing -> global hourly push budget -> shadow mode.

Shadow mode (the first two weeks): every candidate is stored with its decision, but only HIGH and EXTREME
are pushed to Telegram. ``SHADOW`` marks alerts that passed every check and would be pushed once shadow mode
ends, so the alert rate of a normal day can be measured before enabling them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.analysis.detectors import (
    PRICE_CONFIRMS_VOLUME_Z,
    RETAINED_SHARE,
    VOLUME_PERSISTS_Z,
    Bar,
)

if TYPE_CHECKING:
    from datetime import datetime

SEVERITY_RANK = {"MODERATE": 1, "HIGH": 2, "EXTREME": 3}
_ONE_LOWER = {"EXTREME": "HIGH", "HIGH": "MODERATE", "MODERATE": "MODERATE"}
COOLDOWN_S = {"MODERATE": 2 * 3600, "HIGH": 30 * 60, "EXTREME": 10 * 60}
SHADOW_PUSHED = frozenset({"HIGH", "EXTREME"})


@dataclass(frozen=True, slots=True)
class Confirmation:
    confirmed: bool
    details: dict[str, Any]


def confirm_price(
    direction: str, prev_close: float, close: float, higher: Bar, higher_tf: str
) -> Confirmation:
    """The confirming candle (see ``confirming_candle``) closes in the same direction, or at least half of the
    base move is still there at its close."""
    sign = 1 if direction == "up" else -1
    same_direction = sign * (higher.close - higher.open) > 0
    move = close - prev_close
    retained = (higher.close - prev_close) / move if move else 0.0
    return Confirmation(
        confirmed=same_direction or retained >= RETAINED_SHARE,
        details={
            "by": "higher_timeframe",
            "timeframe": higher_tf,
            "same_direction": same_direction,
            "retained_share": retained,
            "higher_open": higher.open,
            "higher_close": higher.close,
        },
    )


def confirm_volume_by_price(price_z: float | None) -> Confirmation | None:
    """Confirmed at once when the same candle also moved the price; otherwise wait for the next candle."""
    if price_z is not None and abs(price_z) >= PRICE_CONFIRMS_VOLUME_Z:
        return Confirmation(True, {"by": "price", "price_z": price_z})
    return None


def confirm_volume_by_persistence(next_z: float | None) -> Confirmation:
    return Confirmation(
        confirmed=next_z is not None and next_z >= VOLUME_PERSISTS_Z,
        details={"by": "persistence", "next_z": next_z},
    )


def apply_cross_check(severity: str, checks: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Severity after the cross-source price check (blueprint §4.3) and what to record about it.

    A divergent comparison source lowers the severity one level (MODERATE stays MODERATE, with the note).
    No fresh comparison leaves the severity as it is and notes that no source was available.
    """
    divergent = sorted(source for source, check in checks.items() if check.get("divergent"))
    details: dict[str, Any] = {"sources": checks, "divergent": divergent, "available": bool(checks)}
    if not divergent:
        return severity, details
    lowered = _ONE_LOWER[severity]
    if lowered != severity:
        details["downgraded_from"] = severity
    return lowered, details


@dataclass(frozen=True, slots=True)
class LastPush:
    severity: str
    decided_at: datetime


@dataclass(frozen=True, slots=True)
class GateDecision:
    status: str  # SENT, SHADOW or SUPPRESSED
    reason: str | None = None
    escalation: bool = False


def decide(
    severity: str,
    *,
    now: datetime,
    last: LastPush | None,
    sent_last_hour: int,
    max_push_per_hour: int,
    shadow_mode: bool,
) -> GateDecision:
    escalation = False
    if last is not None:
        in_cooldown = (now - last.decided_at).total_seconds() < COOLDOWN_S[last.severity]
        if in_cooldown:
            if SEVERITY_RANK[severity] <= SEVERITY_RANK[last.severity]:
                return GateDecision("SUPPRESSED", f"cooldown after {last.severity} alert")
            escalation = True
    pushed = not shadow_mode or severity in SHADOW_PUSHED
    if not pushed:
        return GateDecision("SHADOW", escalation=escalation)
    if sent_last_hour >= max_push_per_hour:
        return GateDecision("SUPPRESSED", f"hourly budget of {max_push_per_hour} pushes used", escalation)
    return GateDecision("SENT", escalation=escalation)

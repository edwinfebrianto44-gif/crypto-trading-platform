"""Alert Gate for market alerts (blueprint §7), the parts that apply to alerts #2 and #3.

Order: candle closed (the detectors only see closed candles) -> volatility-normalised threshold and minimum
move (detectors) -> confirmation (higher timeframe for price, price or persistence for volume) -> the same
move already pushed on a lower timeframe -> cooldown per (asset, kind) with escalation passing -> shadow mode
-> global hourly push budget.

Shadow mode (the first two weeks): every candidate is stored with its decision, but only HIGH and EXTREME
are pushed to Telegram. ``SHADOW`` marks alerts that passed every check and would be pushed once shadow mode
ends, so the alert rate of a normal day can be measured before enabling them.

``GATE_VERSION`` is stored in every decided alert's ``confirmation``. 1 (no field): until M4. 2: price moves
need half the move retained at the close of the first higher-timeframe candle closing after the base candle
(R3), a push on a lower timeframe covers the same move (R4), escalation names only a sent push (R8).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from app.analysis.detectors import (
    PRICE_CONFIRMS_VOLUME_Z,
    RETAINED_SHARE,
    VOLUME_PERSISTS_Z,
    Bar,
)

GATE_VERSION: Final = 2
SEVERITY_RANK = {"MODERATE": 1, "HIGH": 2, "EXTREME": 3}
_ONE_LOWER = {"EXTREME": "HIGH", "HIGH": "MODERATE", "MODERATE": "MODERATE"}
COOLDOWN_S = {"MODERATE": 2 * 3600, "HIGH": 30 * 60, "EXTREME": 10 * 60}
SHADOW_PUSHED = frozenset({"HIGH", "EXTREME"})

COVERED_REASON: Final = "same move already alerted on a lower timeframe"
COOLDOWN_REASON: Final = "cooldown after "
BUDGET_REASON: Final = "hourly budget of "
# Suppressions of a confirmed alert by the gate's own rate rules (reason prefixes). With
# ALERT_ORCHESTRATOR_MODE=on the orchestrator applies its own rules instead, so M4b records these alerts too.
RATE_LIMIT_REASONS: Final = (COOLDOWN_REASON, BUDGET_REASON, COVERED_REASON)


@dataclass(frozen=True, slots=True)
class Confirmation:
    confirmed: bool
    details: dict[str, Any]


def confirm_price(
    direction: str, prev_close: float, close: float, higher: Bar, higher_tf: str
) -> Confirmation:
    """At least half of the base move is still there when the confirming candle (``confirming_candle``)
    closes: ``retained = (higher.close - prev_close) / move >= 0.5``.

    ``same_direction`` (the confirming candle closed in the alert direction) is recorded for the message but
    no longer confirms on its own (R3): a candle containing the move closes "in the same direction" whenever a
    sliver of the move survives.
    """
    sign = 1 if direction == "up" else -1
    same_direction = sign * (higher.close - higher.open) > 0
    move = close - prev_close
    retained = (higher.close - prev_close) / move if move else 0.0
    return Confirmation(
        confirmed=retained >= RETAINED_SHARE,
        details={
            "by": "higher_timeframe",
            "timeframe": higher_tf,
            "higher_open_time": datetime.fromtimestamp(higher.open_time / 1000, UTC).isoformat(),
            "same_direction": same_direction,
            "retained_share": retained,
            "min_retained_share": RETAINED_SHARE,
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
    """An earlier alert that passed the gate: ``SENT``, or ``SHADOW`` (held back only by shadow mode)."""

    severity: str
    decided_at: datetime
    status: str = "SENT"
    candle_open_time: datetime | None = None


@dataclass(frozen=True, slots=True)
class GateDecision:
    status: str  # SENT, SHADOW or SUPPRESSED
    reason: str | None = None
    # Passed a cooldown or a lower-timeframe push of the same move because the severity is higher.
    escalation: bool = False
    # Severity of the sent push this one escalates (message "naik dari ..."). None when the earlier push was
    # SHADOW: the user never received it (R8).
    escalated_from: str | None = None


def decide(
    severity: str,
    *,
    now: datetime,
    last: LastPush | None,
    covered: LastPush | None = None,
    sent_last_hour: int,
    max_push_per_hour: int,
    shadow_mode: bool,
) -> GateDecision:
    """Gate decision for a confirmed candidate.

    ``last``: the newest push of this asset and kind (cooldown). ``covered``: the newest push of this asset,
    kind and direction whose candle lies inside the candidate's candle (R4); a 15m or 1h candidate is decided
    45-60 minutes after its candle, past the HIGH and EXTREME cooldowns, so the cooldown alone lets one move
    notify once per timeframe. A SHADOW push starts the cooldown and covers a move like a sent one.
    """
    rank = SEVERITY_RANK[severity]
    passed: list[LastPush] = []
    if covered is not None:
        if rank <= SEVERITY_RANK[covered.severity]:
            return GateDecision("SUPPRESSED", COVERED_REASON)
        passed.append(covered)
    if last is not None and (now - last.decided_at).total_seconds() < COOLDOWN_S[last.severity]:
        if rank <= SEVERITY_RANK[last.severity]:
            return GateDecision("SUPPRESSED", f"{COOLDOWN_REASON}{last.severity} alert")
        passed.append(last)
    escalation = bool(passed)
    sent = [push for push in passed if push.status == "SENT"]
    escalated_from = max(sent, key=lambda push: push.decided_at).severity if sent else None
    pushed = not shadow_mode or severity in SHADOW_PUSHED
    if not pushed:
        return GateDecision("SHADOW", escalation=escalation, escalated_from=escalated_from)
    if sent_last_hour >= max_push_per_hour:
        reason = f"{BUDGET_REASON}{max_push_per_hour} pushes used"
        return GateDecision("SUPPRESSED", reason, escalation, escalated_from)
    return GateDecision("SENT", escalation=escalation, escalated_from=escalated_from)

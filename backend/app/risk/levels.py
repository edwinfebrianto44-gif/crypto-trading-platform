"""Risk level from the 10 answers, overrides and hysteresis (SPEC M4-M11 §B.6, AGENT_DESIGN.md §7.3).

- At least 4 ``unknown`` answers give INSUFFICIENT ("BELUM CUKUP BUKTI"). Otherwise the number of ``yes``
  answers decides: 0-2 NORMAL, 3-4 WATCH, 5-6 ELEVATED, 7-8 HIGH, 9-10 CRITICAL.
- Overrides: a 1h close below Bearish gives at least HIGH; a close below Severe, or a confirmed
  VERY_NEGATIVE item about Ajaib, Indodax or USDT, gives CRITICAL.
- Hysteresis: a higher level applies at once; a lower one only after two consecutive full 1h evaluations
  below the current level, and then one level at a time.

INSUFFICIENT is outside the NORMAL-CRITICAL scale. A level replaces INSUFFICIENT at once (it is the first
evidence); a level is replaced by INSUFFICIENT like a step down, after two consecutive full evaluations
that did not reach it, so a short data gap neither hides nor re-sends a HIGH level.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.risk.checklist import QUESTIONS, CheckAnswer


class RiskLevel(StrEnum):
    """Values equal the names, as stored in ``portfolio_alerts.level``."""

    NORMAL = "NORMAL"
    WATCH = "WATCH"
    ELEVATED = "ELEVATED"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"
    INSUFFICIENT = "INSUFFICIENT"


# The risk scale from low to high; INSUFFICIENT is not on it.
LEVEL_ORDER: tuple[RiskLevel, ...] = (
    RiskLevel.NORMAL,
    RiskLevel.WATCH,
    RiskLevel.ELEVATED,
    RiskLevel.HIGH,
    RiskLevel.CRITICAL,
)
UNKNOWN_LIMIT = 4
# Fewest "yes" answers per level, highest first.
YES_LEVELS: tuple[tuple[int, RiskLevel], ...] = (
    (9, RiskLevel.CRITICAL),
    (7, RiskLevel.HIGH),
    (5, RiskLevel.ELEVATED),
    (3, RiskLevel.WATCH),
    (0, RiskLevel.NORMAL),
)
DOWNGRADE_AFTER = 2  # consecutive full evaluations below the current level before it drops one level


def level_from_answers(answers: Sequence[CheckAnswer]) -> RiskLevel:
    """The level from the counts of the 10 answers. Raises ValueError unless questions 1-10 appear once."""
    if sorted(answer.number for answer in answers) != list(range(1, len(QUESTIONS) + 1)):
        raise ValueError("expected one answer to each of the 10 questions")
    if sum(1 for answer in answers if answer.answer == "unknown") >= UNKNOWN_LIMIT:
        return RiskLevel.INSUFFICIENT
    yes = sum(1 for answer in answers if answer.answer == "yes")
    return next(level for minimum, level in YES_LEVELS if yes >= minimum)


def _rank(level: RiskLevel) -> int:
    """Position on the scale; INSUFFICIENT is below NORMAL for the "at least" overrides."""
    return -1 if level is RiskLevel.INSUFFICIENT else LEVEL_ORDER.index(level)


def apply_overrides(
    level: RiskLevel, *, below_bearish: bool, below_severe: bool, critical_news: bool
) -> RiskLevel:
    """Raise the counted level by the override rules; never lowers it.

    ``below_bearish`` / ``below_severe``: the last closed 1h close (in IDR) is below the Bearish / Severe
    level. They also lift INSUFFICIENT, because a fall through the cut-loss level is evidence on its own;
    the caller therefore passes False for both when the data gate failed (no trustworthy close).
    ``critical_news``: a confirmed VERY_NEGATIVE item about Ajaib, Indodax or USDT; it applies whatever the
    prices are (an exchange hack can be the reason the prices went stale).
    """
    if below_severe or critical_news:
        return RiskLevel.CRITICAL
    if below_bearish and _rank(level) < _rank(RiskLevel.HIGH):
        return RiskLevel.HIGH
    return level


@dataclass(frozen=True, slots=True)
class HysteresisState:
    """Stored in ``bot_state`` key ``risk:state:<portfolio>:<asset>`` by the runner."""

    level: RiskLevel
    below_count: int  # consecutive full evaluations that did not reach ``level``
    since: datetime  # when ``level`` started

    def __post_init__(self) -> None:
        if self.below_count < 0:
            raise ValueError("below_count must not be negative")
        if self.since.utcoffset() is None:
            raise ValueError(f"time {self.since.isoformat()} has no time zone")


def step_hysteresis(
    state: HysteresisState | None, computed: RiskLevel, *, now: datetime, full_evaluation: bool
) -> HysteresisState:
    """The state after one evaluation whose level (after the overrides) is ``computed``.

    - No state yet, or the state is INSUFFICIENT: ``computed`` applies at once.
    - ``computed`` above the current level: it applies at once (also from a light check).
    - ``computed`` equal: the level stays; a full evaluation resets the count.
    - ``computed`` lower or INSUFFICIENT: only full evaluations count (light checks leave the state as it
      is). The second one in a row moves the level one step down, or to INSUFFICIENT when that second
      evaluation is INSUFFICIENT; the count starts again from 0 at the new level.

    ``since`` is the time the current level started. Raises ValueError for a time without a time zone.
    """
    if now.utcoffset() is None:
        raise ValueError(f"time {now.isoformat()} has no time zone")
    if state is None or state.level is RiskLevel.INSUFFICIENT:
        if state is not None and computed is RiskLevel.INSUFFICIENT:
            return state
        return HysteresisState(computed, 0, now)
    current = state.level
    if computed is current:
        return HysteresisState(current, 0, state.since) if full_evaluation else state
    if computed is not RiskLevel.INSUFFICIENT and _rank(computed) > _rank(current):
        return HysteresisState(computed, 0, now)
    if not full_evaluation:
        return state
    count = state.below_count + 1
    if count < DOWNGRADE_AFTER:
        return HysteresisState(current, count, state.since)
    if computed is RiskLevel.INSUFFICIENT:
        return HysteresisState(RiskLevel.INSUFFICIENT, 0, now)
    return HysteresisState(LEVEL_ORDER[_rank(current) - 1], 0, now)

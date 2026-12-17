"""Risk level mapping, overrides and hysteresis (app/risk/levels.py, SPEC M4-M11 §B.6, AGENT_DESIGN §7.3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.risk.checklist import QUESTIONS, CheckAnswer
from app.risk.levels import (
    LEVEL_ORDER,
    HysteresisState,
    RiskLevel,
    apply_overrides,
    level_from_answers,
    step_hysteresis,
)

T0 = datetime(2026, 12, 20, 7, 0, tzinfo=UTC)
NORMAL, WATCH, ELEVATED, HIGH, CRITICAL, INSUFFICIENT = (
    RiskLevel.NORMAL,
    RiskLevel.WATCH,
    RiskLevel.ELEVATED,
    RiskLevel.HIGH,
    RiskLevel.CRITICAL,
    RiskLevel.INSUFFICIENT,
)


def answers(yes: int, unknown: int = 0) -> list[CheckAnswer]:
    kinds = ["yes"] * yes + ["unknown"] * unknown + ["no"] * (10 - yes - unknown)
    return [
        CheckAnswer(number, code, kind, {})  # type: ignore[arg-type]
        for (number, code), kind in zip(enumerate(QUESTIONS, start=1), kinds, strict=True)
    ]


def hours(n: float) -> datetime:
    return T0 + timedelta(hours=n)


def test_values_equal_the_names_as_stored_in_portfolio_alerts() -> None:
    assert [level.value for level in RiskLevel] == [level.name for level in RiskLevel]
    assert LEVEL_ORDER == (NORMAL, WATCH, ELEVATED, HIGH, CRITICAL)


@pytest.mark.parametrize(
    ("yes", "level"),
    [
        (0, NORMAL),
        (1, NORMAL),
        (2, NORMAL),
        (3, WATCH),
        (4, WATCH),
        (5, ELEVATED),
        (6, ELEVATED),
        (7, HIGH),
        (8, HIGH),
        (9, CRITICAL),
        (10, CRITICAL),
    ],
)
def test_level_from_the_number_of_yes_answers(yes: int, level: RiskLevel) -> None:
    assert level_from_answers(answers(yes)) is level


def test_four_unknown_answers_are_insufficient_whatever_the_yes_count() -> None:
    assert level_from_answers(answers(6, unknown=4)) is INSUFFICIENT
    assert level_from_answers(answers(0, unknown=10)) is INSUFFICIENT
    assert level_from_answers(answers(7, unknown=3)) is HIGH
    assert level_from_answers(answers(0, unknown=3)) is NORMAL


def test_the_answers_must_cover_the_ten_questions_once() -> None:
    with pytest.raises(ValueError, match="10 questions"):
        level_from_answers(answers(3)[:9])
    duplicated = answers(3)
    duplicated[9] = duplicated[0]
    with pytest.raises(ValueError, match="10 questions"):
        level_from_answers(duplicated)


def test_a_close_below_bearish_is_at_least_high() -> None:
    for level in (NORMAL, WATCH, ELEVATED, INSUFFICIENT):
        assert apply_overrides(level, below_bearish=True, below_severe=False, critical_news=False) is HIGH
    assert apply_overrides(HIGH, below_bearish=True, below_severe=False, critical_news=False) is HIGH
    assert apply_overrides(CRITICAL, below_bearish=True, below_severe=False, critical_news=False) is CRITICAL


def test_a_close_below_severe_or_critical_exchange_news_is_critical() -> None:
    for level in RiskLevel:
        assert apply_overrides(level, below_bearish=True, below_severe=True, critical_news=False) is CRITICAL
        assert apply_overrides(level, below_bearish=False, below_severe=False, critical_news=True) is CRITICAL


def test_without_an_override_the_level_is_kept() -> None:
    for level in RiskLevel:
        assert apply_overrides(level, below_bearish=False, below_severe=False, critical_news=False) is level


def test_the_first_evaluation_sets_the_level() -> None:
    state = step_hysteresis(None, WATCH, now=T0, full_evaluation=True)
    assert state == HysteresisState(WATCH, 0, T0)
    assert step_hysteresis(None, INSUFFICIENT, now=T0, full_evaluation=False) == HysteresisState(
        INSUFFICIENT, 0, T0
    )


def test_a_higher_level_applies_at_once_also_from_a_light_check() -> None:
    state = HysteresisState(WATCH, 1, T0)
    assert step_hysteresis(state, HIGH, now=hours(1), full_evaluation=True) == HysteresisState(
        HIGH, 0, hours(1)
    )
    light = step_hysteresis(state, CRITICAL, now=hours(0.5), full_evaluation=False)
    assert light == HysteresisState(CRITICAL, 0, hours(0.5))


def test_a_lower_level_needs_two_consecutive_full_evaluations_and_drops_one_level_at_a_time() -> None:
    state = HysteresisState(CRITICAL, 0, T0)
    trail = []
    for hour in range(1, 9):
        state = step_hysteresis(state, NORMAL, now=hours(hour), full_evaluation=True)
        trail.append((state.level, state.below_count, state.since))
    assert trail == [
        (CRITICAL, 1, T0),
        (HIGH, 0, hours(2)),
        (HIGH, 1, hours(2)),
        (ELEVATED, 0, hours(4)),
        (ELEVATED, 1, hours(4)),
        (WATCH, 0, hours(6)),
        (WATCH, 1, hours(6)),
        (NORMAL, 0, hours(8)),
    ]


def test_an_evaluation_at_the_current_level_breaks_the_sequence() -> None:
    state = HysteresisState(HIGH, 0, T0)
    state = step_hysteresis(state, WATCH, now=hours(1), full_evaluation=True)
    assert state.below_count == 1
    state = step_hysteresis(state, HIGH, now=hours(2), full_evaluation=True)
    assert state == HysteresisState(HIGH, 0, T0)
    state = step_hysteresis(state, WATCH, now=hours(3), full_evaluation=True)
    assert state == HysteresisState(HIGH, 1, T0)
    state = step_hysteresis(state, ELEVATED, now=hours(4), full_evaluation=True)
    assert state == HysteresisState(ELEVATED, 0, hours(4))  # one level down, not to the computed one


def test_light_checks_neither_count_nor_reset_the_sequence() -> None:
    state = HysteresisState(HIGH, 0, T0)
    state = step_hysteresis(state, NORMAL, now=hours(1), full_evaluation=True)
    for minute in range(1, 60):
        lower = step_hysteresis(
            state, NORMAL, now=hours(1) + timedelta(minutes=minute), full_evaluation=False
        )
        same = step_hysteresis(state, HIGH, now=hours(1) + timedelta(minutes=minute), full_evaluation=False)
        assert lower == same == HysteresisState(HIGH, 1, T0)
    state = step_hysteresis(state, NORMAL, now=hours(2), full_evaluation=True)
    assert state == HysteresisState(ELEVATED, 0, hours(2))


def test_insufficient_data_replaces_a_level_only_after_two_full_evaluations() -> None:
    state = HysteresisState(HIGH, 0, T0)
    state = step_hysteresis(state, INSUFFICIENT, now=hours(0.2), full_evaluation=False)
    assert state == HysteresisState(HIGH, 0, T0)  # a stale price for a few minutes changes nothing
    state = step_hysteresis(state, INSUFFICIENT, now=hours(1), full_evaluation=True)
    assert state == HysteresisState(HIGH, 1, T0)
    state = step_hysteresis(state, INSUFFICIENT, now=hours(2), full_evaluation=True)
    assert state == HysteresisState(INSUFFICIENT, 0, hours(2))
    assert step_hysteresis(state, INSUFFICIENT, now=hours(3), full_evaluation=True) == state


def test_a_level_replaces_insufficient_at_once() -> None:
    state = HysteresisState(INSUFFICIENT, 0, T0)
    assert step_hysteresis(state, NORMAL, now=hours(1), full_evaluation=True) == HysteresisState(
        NORMAL, 0, hours(1)
    )
    assert step_hysteresis(state, HIGH, now=hours(1), full_evaluation=False) == HysteresisState(
        HIGH, 0, hours(1)
    )


def test_mixed_lower_and_insufficient_evaluations() -> None:
    lower_then_gap = step_hysteresis(HysteresisState(HIGH, 0, T0), WATCH, now=hours(1), full_evaluation=True)
    lower_then_gap = step_hysteresis(lower_then_gap, INSUFFICIENT, now=hours(2), full_evaluation=True)
    assert lower_then_gap == HysteresisState(INSUFFICIENT, 0, hours(2))
    gap_then_lower = step_hysteresis(
        HysteresisState(HIGH, 0, T0), INSUFFICIENT, now=hours(1), full_evaluation=True
    )
    gap_then_lower = step_hysteresis(gap_then_lower, WATCH, now=hours(2), full_evaluation=True)
    assert gap_then_lower == HysteresisState(ELEVATED, 0, hours(2))


def test_times_need_a_zone_and_counts_are_not_negative() -> None:
    with pytest.raises(ValueError, match="time zone"):
        step_hysteresis(None, NORMAL, now=datetime(2026, 12, 20, 7, 0), full_evaluation=True)
    with pytest.raises(ValueError, match="time zone"):
        HysteresisState(NORMAL, 0, datetime(2026, 12, 20, 7, 0))
    with pytest.raises(ValueError, match="negative"):
        HysteresisState(NORMAL, -1, T0)


def test_answers_to_level_with_overrides_and_hysteresis_end_to_end() -> None:
    # 4 yes -> WATCH; the 1h close fell below Bearish -> HIGH at once.
    computed = apply_overrides(
        level_from_answers(answers(4)), below_bearish=True, below_severe=False, critical_news=False
    )
    state = step_hysteresis(HysteresisState(WATCH, 0, T0), computed, now=hours(1), full_evaluation=True)
    assert state == HysteresisState(HIGH, 0, hours(1))
    # The price recovers: 2 yes -> NORMAL twice -> ELEVATED, not NORMAL.
    for hour in (2, 3):
        state = step_hysteresis(state, level_from_answers(answers(2)), now=hours(hour), full_evaluation=True)
    assert state == HysteresisState(ELEVATED, 0, hours(3))

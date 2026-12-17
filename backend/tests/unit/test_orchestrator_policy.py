"""Orchestrator kind policies (SPEC M4 §B.3 kind tables), level ranks and lanes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.notifier.messages import NotificationCategory, NotificationKind, NotificationRequest, Priority
from app.notifier.templates import render
from app.orchestrator.policy import (
    LANE_ORDER,
    LEGACY_KINDS,
    MARKET_LEVEL_RANK,
    NO_RENDERER_KINDS,
    POLICIES,
    RISK_LEVEL_RANK,
    Lane,
    LevelScale,
    Route,
    higher_priority,
    lane_for,
    level_rank,
    policy_for,
)

K = NotificationKind
C = NotificationCategory
P = Priority
H = timedelta(hours=1)
M = timedelta(minutes=1)

# The 32 kinds that existed before M4 with category and priority of the SPEC table.
LEGACY: dict[NotificationKind, tuple[NotificationCategory, Priority | None]] = {
    **{
        kind: (C.SYSTEM, P.P1)
        for kind in (
            K.SERVICE_DOWN,
            K.DATA_SOURCE_DOWN,
            K.DATABASE_DOWN,
            K.BACKUP_FAILED,
            K.BOT_POLLING_BLOCKED,
            K.PAPER_INCIDENT,
        )
    },
    **{
        kind: (C.SYSTEM, P.P3)
        for kind in (
            K.SYSTEM_ONLINE,
            K.SERVICE_RECOVERED,
            K.DATA_SOURCE_RECOVERED,
            K.DATABASE_RECOVERED,
            K.BACKUP_RECOVERED,
            K.BOT_POLLING_RESUMED,
            K.SYSTEM_HEALTH_REPORT,
            K.TEST,
        )
    },
    K.PRICE_MOVEMENT: (C.ANALYSIS, P.P2),
    K.VOLUME_ANOMALY: (C.ANALYSIS, P.P3),
    K.NEWS_DIGEST: (C.NEWS, P.P2),
    **{
        kind: (C.ANALYSIS, P.P2)
        for kind in (K.PAPER_STARTED, K.PAPER_TRADE, K.PAPER_DAILY, K.PAPER_WEEKLY, K.PAPER_CLOSED)
    },
    **{
        kind: (C.REPLY, None)
        for kind in (
            K.REPLY_HELP,
            K.REPLY_STATUS,
            K.REPLY_NOTICE,
            K.REPLY_PORTFOLIO_RECORDED,
            K.REPLY_PORTFOLIO_CONFIRM,
            K.REPLY_PORTFOLIO_DONE,
            K.REPLY_PORTFOLIO_PROBLEM,
            K.REPLY_PORTFOLIO_HISTORY,
            K.REPLY_PORTFOLIO_POSITIONS,
            K.REPLY_PAPER,
        )
    },
}
# New kinds: category, default priority, route, default dedupe window, default expiry.
NEW: dict[NotificationKind, tuple[NotificationCategory, Priority | None, Route, timedelta, timedelta]] = {
    K.DIGEST: (C.ANALYSIS, P.P2, Route.ORCHESTRATED, timedelta(0), 2 * H),
    K.P1_CATCHUP: (C.ANALYSIS, P.P1, Route.ORCHESTRATED, timedelta(0), 2 * H),
    K.REPORT_PORTFOLIO_DAILY: (C.PORTFOLIO, P.P2, Route.SCHEDULED, 24 * H, 6 * H),
    K.REPLY_SAMPLES: (C.REPLY, None, Route.DIRECT, timedelta(0), 15 * M),
    K.MARKET_MOVE: (C.ANALYSIS, P.P2, Route.ORCHESTRATED, 2 * H, 2 * H),
    K.RISK_LEVEL_CHANGED: (C.PORTFOLIO, P.P2, Route.ORCHESTRATED, 2 * H, 2 * H),
    K.RISK_REMINDER: (C.PORTFOLIO, P.P2, Route.ORCHESTRATED, 24 * H, 2 * H),
    K.OPPORTUNITY_REPORT: (C.ANALYSIS, P.P2, Route.ORCHESTRATED, 2 * H, 2 * H),
    K.REPLY_WATCHLIST: (C.REPLY, None, Route.DIRECT, timedelta(0), 15 * M),
    K.NEWS_CRITICAL: (C.NEWS, P.P0, Route.ORCHESTRATED, 6 * H, 6 * H),
    K.NEWS_IMPORTANT: (C.NEWS, P.P2, Route.ORCHESTRATED, 2 * H, 2 * H),
    K.COMMUNITY_SPIKE: (C.NEWS, P.P3, Route.ORCHESTRATED, 24 * H, 24 * H),
    K.REPLY_CHART: (C.REPLY, None, Route.DIRECT, timedelta(0), 15 * M),
}


# --- coverage ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(NotificationKind))
def test_every_notification_kind_has_a_policy(kind: NotificationKind) -> None:
    policy = policy_for(kind)
    assert policy.kind is kind
    assert POLICIES[kind] is policy


def test_policy_table_has_no_extra_entries() -> None:
    assert set(POLICIES) == set(NotificationKind)
    assert set(LEGACY) | set(NEW) == set(NotificationKind)
    assert not set(LEGACY) & set(NEW)


def test_exactly_the_32_existing_kinds_are_legacy() -> None:
    assert len(LEGACY_KINDS) == 32
    assert set(LEGACY) == LEGACY_KINDS


@pytest.mark.parametrize("kind", sorted(LEGACY))
def test_existing_kinds_keep_todays_delivery(kind: NotificationKind) -> None:
    """SPEC §0.1 #2: every existing kind is direct with the pre-M4 expiry rule and event-only dedupe."""
    policy = policy_for(kind)
    assert policy.route is Route.DIRECT
    assert policy.legacy
    assert (policy.category, policy.priority) == LEGACY[kind]
    assert policy.dedupe_window == timedelta(0)
    assert policy.expiry is None


@pytest.mark.parametrize("kind", sorted(NEW))
def test_new_kind_policies_follow_the_spec_table(kind: NotificationKind) -> None:
    category, priority, route, dedupe, expiry = NEW[kind]
    policy = policy_for(kind)
    assert not policy.legacy
    assert (policy.category, policy.priority, policy.route) == (category, priority, route)
    assert policy.dedupe_window == dedupe
    assert policy.expiry == expiry


def test_reply_category_has_no_priority_and_every_other_has_one() -> None:
    """The 0014 CHECK: (category = 'reply') = (priority IS NULL)."""
    for policy in POLICIES.values():
        assert (policy.category is C.REPLY) == (policy.priority is None), policy.kind
        if policy.category is C.REPLY:
            assert policy.route is Route.DIRECT, policy.kind


def test_priority_dependent_windows() -> None:
    risk = policy_for(K.RISK_LEVEL_CHANGED)
    assert risk.dedupe_window_for(P.P0) == 6 * H
    assert risk.dedupe_window_for(P.P1) == 30 * M
    assert risk.dedupe_window_for(P.P2) == 2 * H
    assert risk.expiry_for(P.P0) == 30 * M
    assert risk.expiry_for(P.P1) == 30 * M
    assert risk.expiry_for(P.P2) == 2 * H
    move = policy_for(K.MARKET_MOVE)
    assert move.expiry_for(P.P1) == 30 * M
    assert move.expiry_for(P.P2) == 2 * H
    assert move.dedupe_window_for(P.P1) == move.dedupe_window_for(P.P2) == 2 * H


def test_community_spike_is_never_p0_or_p1() -> None:
    policy = policy_for(K.COMMUNITY_SPIKE)
    assert policy.priority is P.P3
    assert policy.category is C.NEWS


def test_kinds_without_a_renderer_match_the_templates() -> None:
    """WP-TPL §5: no renderer for community_spike and reply_chart. When one is merged into
    ``app.notifier.templates``, this fails until ``has_renderer`` is set for it."""
    assert {K.COMMUNITY_SPIKE, K.REPLY_CHART} == NO_RENDERER_KINDS
    assert all(policy_for(kind).has_renderer for kind in LEGACY_KINDS)
    for kind in NO_RENDERER_KINDS:
        assert not policy_for(kind).has_renderer
        with pytest.raises(KeyError):
            render(NotificationRequest(kind=kind), produced_at=datetime(2026, 12, 17, tzinfo=UTC))


def test_design_templates_are_named_by_letter() -> None:
    letters = {kind: policy_for(kind).template for kind in POLICIES if len(policy_for(kind).template) == 1}
    assert letters == {
        K.OPPORTUNITY_REPORT: "A",
        K.RISK_LEVEL_CHANGED: "B",
        K.REPORT_PORTFOLIO_DAILY: "C",
        K.NEWS_CRITICAL: "D",
        K.SYSTEM_HEALTH_REPORT: "E",
    }
    assert policy_for(K.PRICE_MOVEMENT).template == "price_movement"


def test_policy_for_rejects_a_non_kind() -> None:
    with pytest.raises(KeyError, match="no orchestrator policy"):
        policy_for("nope")  # type: ignore[arg-type]


# --- level ranks ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "rank"), [("MODERATE", 1), ("HIGH", 2), ("EXTREME", 3), (" high ", 2)])
def test_market_level_rank(value: str, rank: int) -> None:
    assert level_rank(value) == rank
    assert level_rank(value, scale=LevelScale.MARKET) == rank


@pytest.mark.parametrize(
    ("value", "rank"), [("NORMAL", 0), ("WATCH", 1), ("ELEVATED", 2), ("HIGH", 3), ("CRITICAL", 4)]
)
def test_risk_level_rank(value: str, rank: int) -> None:
    assert level_rank(value, scale=LevelScale.RISK) == rank


def test_level_ranks_are_ordered() -> None:
    assert sorted(MARKET_LEVEL_RANK, key=MARKET_LEVEL_RANK.__getitem__) == ["MODERATE", "HIGH", "EXTREME"]
    assert sorted(RISK_LEVEL_RANK, key=RISK_LEVEL_RANK.__getitem__) == [
        "NORMAL",
        "WATCH",
        "ELEVATED",
        "HIGH",
        "CRITICAL",
    ]


@pytest.mark.parametrize(
    ("value", "scale"),
    [
        ("WATCH", LevelScale.MARKET),
        ("NORMAL", LevelScale.MARKET),
        ("EXTREME", LevelScale.RISK),
        ("INSUFFICIENT", LevelScale.RISK),
        ("", LevelScale.MARKET),
    ],
)
def test_unknown_level_is_rejected(value: str, scale: LevelScale) -> None:
    with pytest.raises(ValueError, match="unknown"):
        level_rank(value, scale=scale)


def test_risk_names_need_the_risk_scale() -> None:
    """HIGH exists on both scales; only the explicit risk scale gives the risk rank."""
    assert level_rank("HIGH") == 2
    assert level_rank("HIGH", scale=LevelScale.RISK) == 3
    with pytest.raises(ValueError, match="market level"):
        level_rank("CRITICAL")


# --- lanes and priorities ------------------------------------------------------------------------------


def test_lanes() -> None:
    assert lane_for(C.REPLY, None) is Lane.REPLY
    assert lane_for(C.SYSTEM, P.P0) is Lane.P0
    assert lane_for(C.ANALYSIS, P.P2) is Lane.P2
    assert lane_for(C.NEWS, P.P3) is Lane.P3
    assert LANE_ORDER == (Lane.P0, Lane.REPLY, Lane.P1, Lane.P2, Lane.P3)
    with pytest.raises(ValueError, match="needs a priority"):
        lane_for(C.ANALYSIS, None)


def test_higher_priority() -> None:
    assert higher_priority(P.P2, P.P1) is P.P1
    assert higher_priority(P.P0, P.P1) is P.P0
    assert higher_priority(P.P3, P.P3) is P.P3

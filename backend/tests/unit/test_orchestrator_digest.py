"""Release plans for held rows (SPEC M4 §B.3 release loop): group merges, P1 catch-up, digest, expiry."""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from typing import Any

import pytest

from app.core.timefmt import WIB
from app.notifier.contracts import CatchupData
from app.notifier.messages import NotificationKind, NotificationRequest, Priority
from app.notifier.templates import render
from app.orchestrator.digest import (
    CATCHUP_LISTED,
    DIGEST_SHORT_MAX,
    HeldItem,
    ReleasePlan,
    merge_member_data,
    plan_release,
)
from app.orchestrator.state import OrchestratorConfig

K = NotificationKind
P = Priority
S = timedelta(seconds=1)
M = timedelta(minutes=1)
H = timedelta(hours=1)
CONFIG = OrchestratorConfig(
    quiet=(time(23, 0), time(6, 0)),
    p1_max_per_hour=6,
    p2_max_per_hour=4,
    push_kinds=frozenset(),
    settle=15 * S,
    correlation={P.P1: 300 * S, P.P2: 3600 * S},
    volume_to_digest=False,
)
TICK = datetime(2026, 12, 21, 11, 0, tzinfo=WIB)


def held(
    kind: NotificationKind = K.MARKET_MOVE,
    priority: Priority = P.P2,
    reason: str = "digest",
    *,
    at: datetime = TICK - 30 * M,
    expires_at: datetime | None = None,
    group_key: str | None = None,
    level_rank: int | None = None,
    data: dict[str, Any] | None = None,
) -> HeldItem:
    return HeldItem(
        id=uuid.uuid4(),
        kind=kind,
        priority=priority,
        reason=reason,
        requested_at=at,
        expires_at=at + 2 * H if expires_at is None else expires_at,
        group_key=group_key,
        level_rank=level_rank,
        data=data if data is not None else {"at": at.isoformat()},
    )


def p1(reason: str = "settle", **fields: Any) -> HeldItem:
    return held(K.MARKET_MOVE, P.P1, reason, **fields)


def plan(items: list[HeldItem], *, now: datetime = TICK, sent: int = 0) -> list[ReleasePlan]:
    return plan_release(items, now=now, sent_p1_last_hour=sent, config=CONFIG)


def entry_ids(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["id"] for entry in entries]


# --- digest --------------------------------------------------------------------------------------------


def test_due_p2_rows_form_one_silent_digest() -> None:
    items = [held(at=TICK - i * M, group_key=f"move:A{i}:up", level_rank=1) for i in range(1, 7)]
    plans = plan(items)
    assert len(plans) == 1
    digest = plans[0]
    assert (digest.kind, digest.priority, digest.silent, digest.composite) == (K.DIGEST, P.P2, True, True)
    assert digest.leader is None
    assert set(digest.members) == {item.id for item in items}
    assert digest.expired == ()
    data = digest.data
    assert set(data) == {"since", "until", "full", "short", "remaining"}
    assert data["since"] == (TICK - 6 * M).isoformat()
    assert data["until"] == TICK.isoformat()
    assert (len(data["full"]), len(data["short"]), data["remaining"]) == (4, 2, 0)
    first = data["full"][0]
    assert set(first) == {"id", "kind", "priority", "requested_at", "level_rank", "group_key", "data"}
    assert (first["kind"], first["priority"], first["data"]) == ("market_move", "P2", items[-1].data)


def test_digest_lists_risk_then_opportunities_then_news_then_moves() -> None:
    move_low = held(K.MARKET_MOVE, level_rank=1, at=TICK - 50 * M)
    move_high = held(K.MARKET_MOVE, level_rank=3, at=TICK - 10 * M)
    news = held(K.NEWS_IMPORTANT, level_rank=1)
    opportunity = held(K.OPPORTUNITY_REPORT)
    watch = held(K.RISK_LEVEL_CHANGED, level_rank=1, at=TICK - 5 * M)
    elevated = held(K.RISK_LEVEL_CHANGED, level_rank=2, at=TICK - 4 * M)
    reminder = held(K.RISK_REMINDER)
    digest = plan([move_low, move_high, news, opportunity, watch, elevated, reminder])[0]
    expected = [elevated, watch, reminder, opportunity, news, move_high, move_low]
    assert entry_ids(digest.data["full"] + digest.data["short"]) == [str(item.id) for item in expected]
    assert digest.members == tuple(item.id for item in expected)


def test_digest_counts_what_does_not_fit() -> None:
    items = [held(at=TICK - i * M) for i in range(1, 30)]
    digest = plan(items)[0]
    data = digest.data
    assert (len(data["full"]), len(data["short"]), data["remaining"]) == (4, DIGEST_SHORT_MAX, 29 - 4 - 20)
    assert len(digest.members) == 29


def test_expired_rows_ride_on_the_digest() -> None:
    fresh = held()
    stale = held(at=TICK - 3 * H)
    digest = plan([fresh, stale])[0]
    assert digest.members == (fresh.id,)
    assert digest.expired == (stale.id,)


def test_only_expired_rows_give_a_plan_without_members() -> None:
    stale = held(at=TICK - 3 * H)
    plans = plan([stale])
    assert [(p.kind, p.members, p.expired) for p in plans] == [(K.DIGEST, (), (stale.id,))]


def test_no_digest_during_quiet_hours() -> None:
    """Rows due before the night (a release delayed past 23:00) wait for the morning digest."""
    night = datetime(2026, 12, 22, 2, 0, tzinfo=WIB)
    due = held(at=night - 3 * H + 5 * M, expires_at=night + 5 * H)
    stale = held(at=night - 3 * H, expires_at=night - M)
    plans = plan([due, stale], now=night)
    assert [(p.kind, p.members, p.expired) for p in plans] == [(K.DIGEST, (), (stale.id,))]
    morning = datetime(2026, 12, 22, 6, 0, tzinfo=WIB)
    assert plan([due], now=morning)[0].members == (due.id,)


def test_report_c_is_its_own_message_not_a_digest_line() -> None:
    report = held(K.REPORT_PORTFOLIO_DAILY, reason="quiet", data={"report_date": "2026-12-21"})
    line = held()
    plans = plan([report, line])
    assert [(p.kind, p.composite) for p in plans] == [(K.REPORT_PORTFOLIO_DAILY, False), (K.DIGEST, True)]
    assert plans[0].leader == report.id
    assert plans[0].data == {"report_date": "2026-12-21"}
    assert report.id not in plans[1].members


# --- P0 / P1 groups ------------------------------------------------------------------------------------


def test_p1_group_is_one_message_led_by_the_strongest_member() -> None:
    def member(level: int, minutes: int) -> HeldItem:
        data = {"asset": "BTC", "direction": "up", "held": True, "members": [{"alert_id": f"a{level}"}]}
        return p1(at=TICK - minutes * M, group_key="move:BTC:up", level_rank=level, data=data)

    low, top, mid = member(1, 3), member(3, 2), member(2, 1)
    other = held(K.RISK_LEVEL_CHANGED, P.P1, "settle", group_key="risk:ETH", level_rank=3, at=TICK - M)
    plans = plan([low, top, mid, other])
    assert len(plans) == 2
    group = plans[0]
    assert (group.kind, group.priority, group.silent, group.composite) == (K.MARKET_MOVE, P.P1, False, False)
    assert group.leader == top.id
    assert group.members == (top.id, mid.id, low.id)
    assert group.data["members"] == [{"alert_id": "a3"}, {"alert_id": "a2"}, {"alert_id": "a1"}]
    assert (group.data["asset"], group.data["held"]) == ("BTC", True)
    assert plans[1].members == (other.id,)
    assert plans[1].data == other.data


def test_p0_is_released_whatever_the_p1_budget() -> None:
    critical = held(K.NEWS_CRITICAL, P.P0, "settle", group_key="news:1")
    waiting = held(K.RISK_LEVEL_CHANGED, P.P1, "settle", group_key="risk:ETH")
    plans = plan([critical, waiting], sent=6)
    assert [(p.kind, p.priority, p.members) for p in plans] == [(K.NEWS_CRITICAL, P.P0, (critical.id,))]


def test_p1_waits_while_the_budget_is_used() -> None:
    items = [p1("settle", group_key="move:SOL:up"), p1("budget", group_key="move:XRP:up")]
    assert plan(items, sent=6) == []
    assert plan(items, sent=9) == []


def test_budget_held_rows_become_one_catchup_when_a_slot_frees() -> None:
    waiting = [p1("budget", at=TICK - (40 - i) * M, group_key=f"move:A{i}:up") for i in range(12)]
    plans = plan(list(reversed(waiting)), sent=5)
    assert len(plans) == 1
    catchup = plans[0]
    assert (catchup.kind, catchup.priority, catchup.silent, catchup.composite) == (
        K.P1_CATCHUP,
        P.P1,
        False,
        True,
    )
    assert catchup.members == tuple(item.id for item in waiting)  # oldest first
    data = catchup.data
    assert set(data) == set(CatchupData.__required_keys__)  # items, remaining, max_per_hour
    assert entry_ids(data["items"]) == [str(item.id) for item in waiting[:CATCHUP_LISTED]]
    assert data["items"][0]["requested_at"] == waiting[0].requested_at.isoformat()
    assert data["remaining"] == 12 - CATCHUP_LISTED
    assert data["max_per_hour"] == 6


def test_a_released_catchup_renders_its_items() -> None:
    # Data as the producers write it (RiskAlertData / MarketMoveData keys the summary line reads).
    risk = {
        "portfolio": "utama",
        "asset": "ETH",
        "level": "HIGH",
        "previous_level": "ELEVATED",
        "evaluated_at": (TICK - 40 * M).isoformat(),
        "counts": {"yes": 6, "no": 3, "unknown": 1},
    }
    quarter = {
        "alert_id": "a-15m",
        "kind": "price_movement",
        "timeframe": "15m",
        "severity": "HIGH",
        "candle_open_time": (TICK - 45 * M).isoformat(),
        "metrics": {"pair": "SOLUSDT", "exchange": "binance", "move_pct": -3.2, "z": -5.1},
    }
    move = {"asset": "SOL", "direction": "down", "held": False, "members": [quarter]}
    waiting = [
        held(K.RISK_LEVEL_CHANGED, P.P1, "budget", at=TICK - 40 * M, group_key="risk:ETH", data=risk),
        held(K.MARKET_MOVE, P.P1, "budget", at=TICK - 30 * M, group_key="move:SOL:down", data=move),
        *(p1("budget", at=TICK - (20 - i) * M, group_key=f"move:A{i}:up") for i in range(CATCHUP_LISTED)),
    ]
    [catchup] = plan(waiting, sent=5)
    assert catchup.kind == K.P1_CATCHUP
    text = render(NotificationRequest(kind=catchup.kind, data=catchup.data), produced_at=TICK)
    lines = text.splitlines()
    assert lines[0] == "⏳ <b>PESAN P1 TERTUNDA</b> · 12 pesan ditahan karena batas 6/jam"
    assert lines[1].startswith("• 10:20 WIB · ETH HIGH RISK")
    assert lines[2].startswith("• 10:30 WIB · SOL 15m ")
    assert "3,2%" in lines[2]
    assert sum(line.startswith("• ") for line in lines) == CATCHUP_LISTED
    assert "… dan 2 pesan lain" in lines
    assert "Tidak ada pesan tertunda." not in text


def test_one_held_p1_also_becomes_a_catchup() -> None:
    waiting = held(K.RISK_LEVEL_CHANGED, P.P1, "budget", group_key="risk:ETH")
    assert [(p.kind, p.members) for p in plan([waiting])] == [(K.P1_CATCHUP, (waiting.id,))]


def test_the_catchup_takes_the_last_free_slot() -> None:
    old_waiting = [p1("budget", at=TICK - (50 - i) * M) for i in range(3)]
    first = p1(at=TICK - 20 * S, group_key="move:SOL:up")
    second = p1(at=TICK - 10 * S, group_key="move:XRP:up")
    plans = plan([second, first, *old_waiting], sent=4)  # two slots
    assert [p.kind for p in plans] == [K.P1_CATCHUP, K.MARKET_MOVE]
    assert plans[0].members == (*(item.id for item in old_waiting), second.id)
    assert plans[1].members == (first.id,)


def test_more_groups_than_slots_fold_into_a_catchup() -> None:
    groups = [p1(at=TICK - (30 - i) * S, group_key=f"move:{i}:up") for i in range(3)]
    plans = plan(groups, sent=4)
    assert [p.kind for p in plans] == [K.MARKET_MOVE, K.P1_CATCHUP]
    assert plans[0].members == (groups[0].id,)
    assert plans[1].members == (groups[1].id, groups[2].id)
    # Enough slots: one message per group, no catch-up.
    assert [p.kind for p in plan(groups, sent=3)] == [K.MARKET_MOVE] * 3


def test_expired_p1_rows_are_marked_even_without_budget() -> None:
    stale = p1("budget", at=TICK - H, expires_at=TICK - M)
    plans = plan([stale], sent=6)
    assert [(p.kind, p.members, p.expired) for p in plans] == [(K.P1_CATCHUP, (), (stale.id,))]


# --- lanes and robustness ------------------------------------------------------------------------------


def test_plans_come_in_lane_order() -> None:
    p2 = held()
    first_p1 = held(K.RISK_LEVEL_CHANGED, P.P1, "settle", group_key="risk:ETH", at=TICK - 50 * M)
    p0 = held(K.NEWS_CRITICAL, P.P0, "settle", group_key="news:1", at=TICK - M)
    assert [p.priority for p in plan([p2, first_p1, p0])] == [P.P0, P.P1, P.P2]


def test_p3_rows_are_never_sent() -> None:
    stray = held(K.COMMUNITY_SPIKE, P.P3, "digest")
    line = held()
    plans = plan([stray, line])
    assert [(p.kind, p.members, p.expired) for p in plans] == [(K.DIGEST, (line.id,), (stray.id,))]


def test_empty_input_and_naive_now() -> None:
    assert plan([]) == []
    with pytest.raises(ValueError, match="timezone-aware"):
        plan_release([], now=datetime(2026, 12, 21, 11), sent_p1_last_hour=0, config=CONFIG)


# --- merging -------------------------------------------------------------------------------------------


def test_merge_member_data() -> None:
    assert merge_member_data([]) == {}
    single = {"asset": "BTC", "members": [{"alert_id": "a"}]}
    merged = merge_member_data([single])
    assert merged == single
    assert merged is not single
    second = {"asset": "BTC", "members": [{"alert_id": "b"}, {"alert_id": "c"}]}
    moves = merge_member_data([single, second, {"asset": "BTC", "x": 1}])
    assert moves["members"] == [
        {"alert_id": "a"},
        {"alert_id": "b"},
        {"alert_id": "c"},
        {"asset": "BTC", "x": 1},
    ]
    assert moves["asset"] == "BTC"
    risk = merge_member_data([{"level": "HIGH"}, {"level": "WATCH", "members": "not a list"}])
    assert risk == {"level": "HIGH", "members": [{"level": "HIGH"}, {"level": "WATCH"}]}

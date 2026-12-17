"""Replay of alerts and legacy notifications through the orchestrator (SPEC M4 §B.3 notify-replay)."""

from __future__ import annotations

import random
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest

from app.core.timefmt import WIB
from app.notifier.messages import NotificationKind, NotificationRequest, Priority, Severity
from app.orchestrator.decide import Action, Reason
from app.orchestrator.policy import LEGACY_KINDS
from app.orchestrator.replay import (
    COUNTERS,
    REPLAY_NAMESPACE,
    ReplayEvent,
    events_from_alert_rows,
    events_from_notification_rows,
    simulate,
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
    push_kinds=frozenset(kind for kind in NotificationKind if kind not in LEGACY_KINDS),
    settle=15 * S,
    correlation={P.P1: 300 * S, P.P2: 3600 * S},
    volume_to_digest=False,
)
HOLDINGS = frozenset({"BTC", "ETH"})


def wib(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=WIB)


def alert_row(**overrides: Any) -> dict[str, Any]:
    opened = overrides.pop("opened", wib(21, 10))
    row: dict[str, Any] = {
        "id": uuid.uuid4(),
        "kind": "price_movement",
        "asset": "BTC",
        "timeframe": "5m",
        "candle_open_time": opened,
        "direction": "up",
        "severity": "HIGH",
        "status": "SENT",
        "suppression_reason": None,
        "decided_at": opened + 15 * M,
        "created_at": opened + 5 * M,
        "metrics": {"z": 4.2},
        "confirmation": {"by": "higher_timeframe"},
    }
    row.update(overrides)
    return row


def move_event(
    asset: str, at: datetime, *, direction: str = "up", level: int = 2, minutes: int = 5
) -> ReplayEvent:
    """A market_move request as M4b mode on publishes it (HIGH: not shadow)."""
    opened = at - 15 * M
    request = NotificationRequest(
        kind=K.MARKET_MOVE,
        data={"asset": asset, "direction": direction, "held": False, "members": []},
        dedupe_key=f"alert:{uuid.uuid4()}",
        group_key=f"move:{asset}:{direction}",
        span_start=opened,
        span_end=opened + minutes * M,
        level_rank=level,
        holding_asset=asset,
        shadow=False,
    )
    return ReplayEvent(at=at, event_id=uuid.uuid4(), request=request)


def event(kind: NotificationKind, at: datetime, **fields: Any) -> ReplayEvent:
    return ReplayEvent(at=at, event_id=uuid.uuid4(), request=NotificationRequest(kind=kind, **fields))


def total(result_days: dict[date, dict[str, int]], key: str) -> int:
    return sum(counts.get(key, 0) for counts in result_days.values())


def decision_of(result: Any, target: ReplayEvent) -> Any:
    return dict(result.decisions)[target.event_id]


# --- rebuilding requests -------------------------------------------------------------------------------


def test_alert_rows_that_passed_confirmation_are_replayed() -> None:
    kept = [
        alert_row(status="SENT"),
        alert_row(status="SHADOW", severity="MODERATE"),
        alert_row(status="SUPPRESSED", suppression_reason="cooldown after HIGH alert"),
        alert_row(status="SUPPRESSED", suppression_reason="hourly budget of 6 pushes used"),
        # Gate version 2 (R4); mode "on" leaves it to the orchestrator's span rule.
        alert_row(status="SUPPRESSED", suppression_reason="same move already alerted on a lower timeframe"),
    ]
    dropped = [
        alert_row(status="SUPPRESSED", suppression_reason="not confirmed"),
        alert_row(status="SUPPRESSED", suppression_reason="confirmation candle not received"),
        alert_row(status="PENDING", decided_at=None),
        alert_row(kind="something_else"),
    ]
    events = events_from_alert_rows([*dropped, *kept])
    assert {e.event_id for e in events} == {
        uuid.uuid5(REPLAY_NAMESPACE, f"alert:{row['id']}") for row in kept
    }


def test_alert_events_look_like_the_m4b_publisher() -> None:
    opened = wib(21, 10)
    price = alert_row(opened=opened, timeframe="15m", severity="HIGH")
    volume = alert_row(opened=opened, kind="volume_anomaly", severity="EXTREME", direction="down")
    moderate = alert_row(opened=opened, severity="MODERATE", status="SHADOW")
    events = {e.event_id: e for e in events_from_alert_rows([price, volume, moderate])}
    first = events[uuid.uuid5(REPLAY_NAMESPACE, f"alert:{price['id']}")]
    request = first.request
    assert first.at == opened + 15 * M
    assert request.kind is K.MARKET_MOVE
    assert request.severity is Severity.CRITICAL
    assert request.priority is None  # the policy decides: P2, P1 when held
    assert request.dedupe_key == f"alert:{price['id']}"
    assert request.group_key == "move:BTC:up"
    assert (request.span_start, request.span_end) == (opened, opened + 15 * M)
    assert (request.level_rank, request.holding_asset, request.shadow) == (2, "BTC", False)
    assert request.data["asset"] == "BTC"
    assert request.data["members"][0]["alert_id"] == str(price["id"])
    assert request.data["members"][0]["metrics"] == {"z": 4.2}
    second = events[uuid.uuid5(REPLAY_NAMESPACE, f"alert:{volume['id']}")].request
    assert (second.priority, second.level_rank, second.group_key) == (P.P3, 3, "move:BTC:down")
    third = events[uuid.uuid5(REPLAY_NAMESPACE, f"alert:{moderate['id']}")].request
    assert (third.shadow, third.severity, third.level_rank) == (True, Severity.WARNING, 1)
    # Without the shadow floor (ALERT_SHADOW_MODE=false) MODERATE pushes too.
    assert events_from_alert_rows([moderate], shadow_floor=False)[0].request.shadow is False


def test_alert_rows_accept_iso_strings_and_reject_naive_times() -> None:
    opened = wib(21, 10)
    row = alert_row(
        candle_open_time=opened.isoformat(), decided_at=(opened + 15 * M).isoformat(), id=str(uuid.uuid4())
    )
    assert events_from_alert_rows([row])[0].request.span_start == opened
    with pytest.raises(ValueError, match="timezone-aware"):
        events_from_alert_rows([alert_row(decided_at=datetime(2026, 12, 21, 10))])
    with pytest.raises(ValueError, match="severity"):
        events_from_alert_rows([alert_row(severity="HUGE")])


def test_notification_rows_give_the_legacy_direct_requests() -> None:
    at = wib(21, 9)
    rows = [
        {"outbox_event_id": uuid.uuid4(), "kind": "service_down", "severity": "CRITICAL", "requested_at": at},
        {"outbox_event_id": str(uuid.uuid4()), "kind": "reply_help", "severity": None, "requested_at": at},
        {
            "outbox_event_id": uuid.uuid4(),
            "kind": "price_movement",
            "severity": "WARNING",
            "requested_at": at,
        },
        {"outbox_event_id": uuid.uuid4(), "kind": "volume_anomaly", "severity": "INFO", "requested_at": at},
        {"outbox_event_id": uuid.uuid4(), "kind": "market_move", "severity": "INFO", "requested_at": at},
        {"outbox_event_id": uuid.uuid4(), "kind": "retired_kind", "severity": "INFO", "requested_at": at},
    ]
    events = events_from_notification_rows(rows)
    got = {e.event_id: (e.request.kind, e.request.severity, e.at) for e in events}
    assert got == {
        uuid.UUID(str(rows[0]["outbox_event_id"])): (K.SERVICE_DOWN, Severity.CRITICAL, at),
        uuid.UUID(str(rows[1]["outbox_event_id"])): (K.REPLY_HELP, Severity.INFO, at),
    }


# --- simulation: criteria of §B.3 ----------------------------------------------------------------------


def test_one_move_on_5m_15m_and_1h_is_one_message() -> None:
    """Criterion a4 in the replay: held asset (P1) and not held (P2, one digest line)."""
    for asset, holdings in (("BTC", HOLDINGS), ("SOL", frozenset())):
        opened = wib(21, 10)
        rows = [
            alert_row(asset=asset, opened=opened, timeframe="5m", decided_at=opened + 15 * M),
            alert_row(asset=asset, opened=opened, timeframe="15m", decided_at=opened + H),
            alert_row(asset=asset, opened=opened, timeframe="1h", decided_at=opened + 2 * H),
        ]
        result = simulate(events_from_alert_rows(rows), config=CONFIG, holdings=holdings)
        day = result.per_day[date(2026, 12, 21)]
        assert day["requests"] == 3
        assert day["aggregated"] == 2
        if holdings:
            assert (day["push_total"], day["push_P1"], day["orchestrated_p1"]) == (1, 1, 1)
        else:
            assert (day["push_total"], day["digest"], day["digest_items"]) == (1, 1, 1)


def test_seventh_orchestrated_p1_is_held_then_sent_as_one_catchup() -> None:
    assets = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE"]
    events = [move_event(asset, wib(21, 10, 5 * i)) for i, asset in enumerate(assets)]
    result = simulate(events, config=CONFIG, holdings=frozenset(assets))
    seventh = decision_of(result, events[-1])
    assert (seventh.action, seventh.reason) == (Action.HOLD, Reason.BUDGET)
    assert seventh.deliver_after == wib(21, 11, 0, 15)  # the first message (10:00:15) leaves the hour
    day = result.per_day[date(2026, 12, 21)]
    assert (day["orchestrated_p1"], day["p1_catchup"], day["catchup_items"]) == (7, 1, 1)
    assert result.max_p1_per_hour <= 6


def test_p0_at_night_with_the_budget_used_is_sent_at_once() -> None:
    held_moves = [
        move_event(asset, wib(22, 1, 2 * i))
        for i, asset in enumerate(["BTC", "ETH", "SOL", "BNB", "XRP", "ADA"])
    ]
    critical = event(K.NEWS_CRITICAL, wib(22, 2), dedupe_key="news:5", group_key="news:5", level_rank=3)
    result = simulate(
        [*held_moves, critical], config=CONFIG, holdings=frozenset({"BTC", "ETH", "SOL", "BNB", "XRP", "ADA"})
    )
    assert decision_of(result, critical).action is Action.SEND
    assert result.per_day[date(2026, 12, 22)]["push_P0"] == 1


def test_p2_at_2330_is_in_the_0600_digest() -> None:
    late = move_event("SOL", wib(21, 23, 30))
    result = simulate([late], config=CONFIG, holdings=frozenset())
    decision = decision_of(result, late)
    assert (decision.action, decision.reason, decision.deliver_after) == (
        Action.HOLD,
        Reason.QUIET,
        wib(22, 6),
    )
    assert result.per_day[date(2026, 12, 21)]["push_total"] == 0
    morning = result.per_day[date(2026, 12, 22)]
    assert (morning["digest"], morning["digest_items"], morning["push_P2"], morning["expired"]) == (
        1,
        1,
        1,
        0,
    )


def test_reply_at_night_is_sent_at_once() -> None:
    reply = event(K.REPLY_PORTFOLIO_CONFIRM, wib(22, 2), expires_at=wib(22, 2, 15))
    result = simulate([reply], config=CONFIG, holdings=HOLDINGS)
    assert decision_of(result, reply).action is Action.SEND
    assert result.per_day[date(2026, 12, 22)]["push_reply"] == 1


def test_queued_p2_past_its_expiry_expires() -> None:
    opportunity = event(
        K.OPPORTUNITY_REPORT, wib(21, 10, 20), group_key="opp:SOL", expires_at=wib(21, 10, 50)
    )
    result = simulate([opportunity], config=CONFIG, holdings=frozenset())
    assert decision_of(result, opportunity).reason == Reason.DIGEST
    day = result.per_day[date(2026, 12, 21)]
    assert (day["held"], day["expired"], day["digest"], day["push_total"]) == (1, 1, 0, 0)


def test_shadow_moderate_then_high_gives_no_escalation() -> None:
    """R8 through the replay: the MODERATE shadow never reached the user."""
    opened = wib(21, 10)
    rows = [
        alert_row(opened=opened, severity="MODERATE", status="SHADOW", decided_at=opened + 15 * M),
        alert_row(opened=opened + 5 * M, severity="HIGH", decided_at=opened + 20 * M),
    ]
    events = events_from_alert_rows(rows)
    result = simulate(events, config=CONFIG, holdings=HOLDINGS)
    first, second = (dict(result.decisions)[e.event_id] for e in events)
    assert (first.action, first.reason) == (Action.SUPPRESS, Reason.SHADOW)
    assert (second.action, second.escalated_from) == (Action.HOLD, None)


def test_escalation_after_a_sent_move() -> None:
    opened = wib(21, 10)
    rows = [
        alert_row(opened=opened, severity="HIGH", decided_at=opened + 15 * M),
        alert_row(opened=opened + 5 * M, severity="EXTREME", decided_at=opened + 17 * M),
    ]
    events = events_from_alert_rows(rows)
    result = simulate(events, config=CONFIG, holdings=HOLDINGS)
    second = dict(result.decisions)[events[1].event_id]
    assert second.escalated_from == 2
    assert result.per_day[date(2026, 12, 21)]["push_P1"] == 2


def test_volume_anomaly_is_evidence_inside_the_queued_price_message() -> None:
    opened = wib(21, 10)
    rows = [
        alert_row(asset="SOL", opened=opened, decided_at=opened + 15 * M),
        alert_row(asset="SOL", opened=opened, kind="volume_anomaly", decided_at=opened + 16 * M),
        alert_row(asset="ADA", opened=opened, kind="volume_anomaly", decided_at=opened + 16 * M),
    ]
    result = simulate(events_from_alert_rows(rows), config=CONFIG, holdings=frozenset())
    reasons = sorted(str(d.reason) for _, d in result.decisions)
    assert reasons == ["digest", "evidence", "report_only"]
    day = result.per_day[date(2026, 12, 21)]
    assert (day["digest"], day["digest_items"], day["suppressed_report_only"]) == (1, 1, 1)


def test_kill_switch_replays_the_pre_m4_path() -> None:
    config = replace(CONFIG, enabled=False)
    events = [
        event(K.SERVICE_DOWN, wib(21, 2)),
        event(K.PAPER_DAILY, wib(21, 7, 5)),
        move_event("BTC", wib(21, 10)),
        event(K.REPLY_SAMPLES, wib(21, 11)),
    ]
    result = simulate(events, config=config, holdings=HOLDINGS)
    actions = [(d.action, d.reason) for _, d in result.decisions]
    assert actions == [
        (Action.SEND, None),
        (Action.SEND, None),
        (Action.SUPPRESS, Reason.ORCHESTRATOR_DISABLED),
        (Action.SEND, None),
    ]


def test_seven_day_burst_keeps_orchestrated_p1_within_the_hourly_budget() -> None:
    """Criterion a10: 20 held-asset moves per hour for 7 days, plus P2 moves and P0 news."""
    rng = random.Random(42)
    held_assets = [f"H{i:02d}" for i in range(12)]
    other_assets = [f"N{i:02d}" for i in range(6)]
    start = wib(19, 7)
    events: list[ReplayEvent] = []
    for minute in range(0, 7 * 24 * 60, 3):
        at = start + minute * M + rng.randrange(0, 60) * S
        events.append(move_event(rng.choice(held_assets), at, direction=rng.choice(["up", "down"])))
        if minute % 15 == 0:
            events.append(move_event(rng.choice(other_assets), at + 7 * S, level=rng.choice([1, 2, 3])))
        if minute % 360 == 0:
            events.append(event(K.NEWS_CRITICAL, at + 11 * S, level_rank=3, group_key=f"news:{minute}"))
    result = simulate(events, config=CONFIG, holdings=frozenset(held_assets))
    assert result.max_p1_per_hour <= 6
    assert total(result.per_day, "p1_catchup") > 0
    assert total(result.per_day, "push_P0") == 7 * 4
    for counts in result.per_day.values():
        assert counts["push_P2"] == counts["digest"]  # P2 only through the digest
    days = sorted(result.per_day)
    assert days[0] == date(2026, 12, 19)
    assert all(set(COUNTERS) <= set(counts) for counts in result.per_day.values())


def test_replay_is_deterministic() -> None:
    rng = random.Random(7)
    events: list[ReplayEvent] = []
    for i in range(300):
        at = wib(21, 0) + i * 4 * M
        if i % 3 == 0:
            events.append(move_event(rng.choice(["BTC", "ETH", "SOL"]), at, level=rng.choice([1, 2, 3])))
        elif i % 3 == 1:
            risk = event(
                K.RISK_LEVEL_CHANGED,
                at,
                priority=rng.choice([P.P1, P.P2]),
                group_key="risk:ETH",
                level_rank=rng.randrange(1, 4),
                holding_asset="ETH",
            )
            events.append(risk)
        else:
            events.append(event(rng.choice([K.SERVICE_DOWN, K.REPLY_STATUS, K.NEWS_IMPORTANT]), at))
    first = simulate(events, config=CONFIG, holdings=HOLDINGS)
    shuffled = events[:]
    rng.shuffle(shuffled)
    assert simulate(shuffled, config=CONFIG, holdings=HOLDINGS) == first
    assert simulate(events, config=CONFIG, holdings=HOLDINGS) == first
    assert len(first.decisions) == 300


def test_counts_use_the_wib_calendar_day_and_redeliveries_count_once() -> None:
    at = datetime(2026, 12, 21, 18, 0, tzinfo=UTC)  # 01:00 WIB on the 22nd
    reply = event(K.REPLY_HELP, at)
    result = simulate([reply, reply], config=CONFIG, holdings=frozenset())
    assert list(result.per_day) == [date(2026, 12, 22)]
    day = result.per_day[date(2026, 12, 22)]
    assert (day["requests"], day["push_reply"], day["redelivered"]) == (1, 1, 1)
    assert len(result.decisions) == 1


def test_simulate_input_checks() -> None:
    assert simulate([], config=CONFIG, holdings=frozenset()).per_day == {}
    with pytest.raises(ValueError, match="step"):
        simulate([], config=CONFIG, holdings=frozenset(), step=timedelta(0))
    naive = ReplayEvent(
        at=datetime(2026, 12, 21, 10), event_id=uuid.uuid4(), request=NotificationRequest(kind=K.TEST)
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        simulate([naive], config=CONFIG, holdings=frozenset())

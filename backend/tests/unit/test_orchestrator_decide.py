"""Orchestrator decisions (SPEC M4 §B.3 decision order): one test group per rule."""

from __future__ import annotations

import random
import uuid
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from types import MappingProxyType
from typing import Any

import pytest

from app.core.config import NotifierSettings
from app.core.timefmt import WIB
from app.notifier.messages import (
    InlineButton,
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Priority,
)
from app.orchestrator import policy as policy_module
from app.orchestrator.decide import Action, Decision, Reason, budget_free_at, classify, decide
from app.orchestrator.policy import LEGACY_KINDS, NO_RENDERER_KINDS, POLICIES, Lane, Route, policy_for
from app.orchestrator.state import Classified, OrchestratorConfig, OrchestratorState, Row

K = NotificationKind
P = Priority
S = timedelta(seconds=1)
M = timedelta(minutes=1)
H = timedelta(hours=1)
NEW_KINDS = frozenset(kind for kind in NotificationKind if kind not in LEGACY_KINDS)
REPLY_KINDS = frozenset(
    kind for kind, policy in POLICIES.items() if policy.category is NotificationCategory.REPLY
)
CONFIG = OrchestratorConfig(
    quiet=(time(23, 0), time(6, 0)),
    p1_max_per_hour=6,
    p2_max_per_hour=4,
    push_kinds=NEW_KINDS,
    settle=15 * S,
    correlation={P.P1: 300 * S, P.P2: 3600 * S},
    volume_to_digest=False,
)


def wib(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=WIB)


NOW = wib(21, 10, 20)  # Monday 10:20 WIB, outside quiet hours
NIGHT = wib(22, 2)  # 02:00 WIB


def request(kind: NotificationKind, **fields: Any) -> NotificationRequest:
    return NotificationRequest(kind=kind, **fields)


def item(
    kind: NotificationKind,
    *,
    at: datetime = NOW,
    holdings: frozenset[str] = frozenset(),
    event_id: uuid.UUID | None = None,
    **fields: Any,
) -> Classified:
    return classify(
        request(kind, **fields), event_id=event_id or uuid.uuid4(), requested_at=at, holdings=holdings
    )


def row(
    *,
    status: str = "sent",
    priority: Priority | None = P.P2,
    kind: str = "market_move",
    dedupe_key: str | None = None,
    group_key: str | None = None,
    span: tuple[datetime, datetime] | None = None,
    level_rank: int | None = None,
    requested_at: datetime = NOW - 10 * M,
    sent_at: datetime | None = None,
    reason: str | None = None,
    legacy: bool = False,
) -> Row:
    if sent_at is None and status == "sent":
        sent_at = requested_at
    return Row(
        id=uuid.uuid4(),
        kind=kind,
        priority=priority,
        status=status,
        suppressed_reason=reason,
        dedupe_key=dedupe_key or f"event:{uuid.uuid4()}",
        group_key=group_key,
        span=span,
        level_rank=level_rank,
        requested_at=requested_at,
        sent_at=sent_at,
        deliver_after=None,
        legacy=legacy,
    )


@pytest.fixture
def renderers(monkeypatch: pytest.MonkeyPatch) -> None:
    """As if the renderers of NO_RENDERER_KINDS were merged: the rules after that step then apply to them."""
    patched = {kind: replace(policy, has_renderer=True) for kind, policy in POLICIES.items()}
    monkeypatch.setattr(policy_module, "POLICIES", MappingProxyType(patched))


def state(*rows: Row, holdings: frozenset[str] = frozenset()) -> OrchestratorState:
    ordered = sorted(rows, key=lambda r: r.requested_at, reverse=True)
    return OrchestratorState(recent=tuple(ordered), holdings=holdings)


def run(
    target: Classified, *rows: Row, now: datetime = NOW, config: OrchestratorConfig = CONFIG, **kw: Any
) -> Decision:
    return decide(target, state(*rows, **kw), now=now, config=config)


def full_budget(now: datetime = NOW) -> list[Row]:
    """Six orchestrated P1 messages sent in the hour before ``now``, oldest 50 minutes ago."""
    return [row(priority=P.P1, requested_at=now - (50 - 5 * i) * M) for i in range(6)]


def move(asset: str = "BTC", direction: str = "up", **fields: Any) -> dict[str, Any]:
    """Fields of a market_move request like the M4b publisher."""
    alert = fields.pop("alert", uuid.uuid4())
    return {
        "dedupe_key": f"alert:{alert}",
        "group_key": f"move:{asset}:{direction}",
        "holding_asset": asset,
        "level_rank": 2,
        "data": {
            "asset": asset,
            "direction": direction,
            "held": False,
            "members": [{"alert_id": str(alert)}],
        },
        **fields,
    }


def risk(asset: str = "ETH", *, level: int, priority: Priority, **fields: Any) -> dict[str, Any]:
    return {
        "priority": priority,
        "dedupe_key": f"risk:utama:{asset}:{level}",
        "group_key": f"risk:{asset}",
        "holding_asset": asset,
        "level_rank": level,
        **fields,
    }


# --- classify ------------------------------------------------------------------------------------------


def test_classify_takes_defaults_from_the_policy() -> None:
    event_id = uuid.uuid4()
    got = classify(request(K.MARKET_MOVE), event_id=event_id, requested_at=NOW, holdings=frozenset())
    assert got.priority is P.P2
    assert got.category is NotificationCategory.ANALYSIS
    assert got.lane is Lane.P2
    assert got.route is Route.ORCHESTRATED
    assert got.dedupe_key == f"event:{event_id}"
    assert got.expires_at == NOW + 2 * H
    assert not got.producer_expiry
    assert not got.held
    assert got.span is None
    assert got.shadow is None


def test_classify_keeps_producer_fields() -> None:
    start = wib(21, 10)
    got = item(
        K.RISK_LEVEL_CHANGED,
        **risk(level=4, priority=P.P0),
        span_start=start,
        span_end=start + H,
        expires_at=NOW + 5 * M,
        shadow=False,
        silent=True,
    )
    assert (got.priority, got.lane, got.level_rank) == (P.P0, Lane.P0, 4)
    assert (got.dedupe_key, got.group_key) == ("risk:utama:ETH:4", "risk:ETH")
    assert got.span == (start, start + H)
    assert got.expires_at == NOW + 5 * M
    assert got.producer_expiry
    assert got.shadow is False
    assert got.silent


def test_classify_reply_has_no_priority() -> None:
    got = item(K.REPLY_HELP, priority=P.P1, category=NotificationCategory.SYSTEM)
    assert got.priority is None
    assert got.category is NotificationCategory.REPLY
    assert got.lane is Lane.REPLY
    assert got.route is Route.DIRECT


def test_classify_raises_market_moves_of_held_assets() -> None:
    held = item(K.MARKET_MOVE, holdings=frozenset({"BTC"}), **move("BTC"))
    assert held.held
    assert held.priority is P.P1
    assert held.lane is Lane.P1
    assert held.expires_at == NOW + 30 * M
    other = item(K.MARKET_MOVE, holdings=frozenset({"ETH"}), **move("BTC"))
    assert not other.held
    assert other.priority is P.P2


def test_classify_legacy_price_movement_is_p1_when_an_alert_asset_is_held() -> None:
    data = {"alerts": [{"asset": "ETH"}, {"asset": "SOL"}, "junk"]}
    assert item(K.PRICE_MOVEMENT, data=data, holdings=frozenset({"SOL"})).priority is P.P1
    assert item(K.PRICE_MOVEMENT, data=data, holdings=frozenset({"BTC"})).priority is P.P2
    assert item(K.PRICE_MOVEMENT, data={"alerts": "x"}, holdings=frozenset({"BTC"})).priority is P.P2
    # Volume anomalies stay P3 (report only), held or not.
    assert item(K.VOLUME_ANOMALY, data=data, holdings=frozenset({"SOL"})).priority is P.P3


def test_classify_digest_is_silent_and_naive_times_are_rejected() -> None:
    assert item(K.DIGEST).silent
    assert not item(K.MARKET_MOVE).silent
    with pytest.raises(ValueError, match="timezone-aware"):
        classify(
            request(K.TEST), event_id=uuid.uuid4(), requested_at=datetime(2026, 12, 21), holdings=frozenset()
        )


def test_config_from_settings() -> None:
    settings = NotifierSettings(
        orchestrator_enabled=False,
        quiet_hours_wib="22:30-06:15",
        p1_max_per_hour=5,
        p2_max_per_hour=3,
        digest_interval_s=1800,
        settle_s=20,
        p1_correlation_s=240,
        p2_correlation_s=1800,
        push_kinds="market_move,risk_level_changed",
        volume_to_digest=True,
    )
    config = OrchestratorConfig.from_settings(settings)
    assert config.quiet == (time(22, 30), time(6, 15))
    assert (config.p1_max_per_hour, config.p2_max_per_hour) == (5, 3)
    assert config.push_kinds == {K.MARKET_MOVE, K.RISK_LEVEL_CHANGED}
    assert config.settle == 20 * S
    assert dict(config.correlation) == {P.P1: 240 * S, P.P2: 1800 * S}
    assert config.volume_to_digest
    assert not config.enabled
    assert config.digest_interval == 30 * M


# --- direct kinds (unchanged delivery) -----------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(LEGACY_KINDS))
def test_every_legacy_kind_is_sent_at_once(kind: NotificationKind) -> None:
    """At 02:00 WIB, with the P1 budget used and NOTIFY_PUSH_KINDS empty: still sent, never held."""
    target = item(kind, at=NIGHT)
    got = run(target, *full_budget(NIGHT), now=NIGHT, config=replace(CONFIG, push_kinds=frozenset()))
    assert got.action is Action.SEND
    assert got.reason is None
    assert got.deliver_after is None
    assert got.priority == policy_for(kind).priority
    assert got.expires_at is None


def test_direct_kinds_skip_dedupe_and_correlation() -> None:
    sent = row(dedupe_key="alert:x", group_key="move:BTC:up", priority=P.P2, legacy=True)
    target = item(K.PRICE_MOVEMENT, dedupe_key="alert:x", group_key="move:BTC:up")
    assert run(target, sent).action is Action.SEND


def test_volume_anomaly_goes_to_report_c_with_volume_to_digest() -> None:
    target = item(K.VOLUME_ANOMALY)
    assert run(target).action is Action.SEND
    got = run(target, config=replace(CONFIG, volume_to_digest=True))
    assert (got.action, got.reason, got.priority) == (Action.SUPPRESS, Reason.REPORT_ONLY, P.P3)


def test_direct_request_past_its_expiry_expires() -> None:
    target = item(K.PAPER_TRADE, expires_at=NOW - S)
    assert run(target).action is Action.EXPIRE
    assert run(item(K.PAPER_TRADE, expires_at=NOW)).action is Action.SEND


def test_shadow_flag_on_direct_kinds() -> None:
    assert run(item(K.PAPER_DAILY, shadow=True)).reason == Reason.SHADOW
    assert run(item(K.PAPER_DAILY, shadow=False)).action is Action.SEND
    # Replies are never shadow.
    assert run(item(K.REPLY_STATUS, shadow=True)).action is Action.SEND
    assert run(item(K.REPLY_SAMPLES, shadow=True)).action is Action.SEND


@pytest.mark.usefixtures("renderers")
def test_replies_are_never_held() -> None:
    """A reply at 02:00 WIB with buttons, budget used, push kinds empty: sent at once without priority."""
    buttons = [[InlineButton(text="Batalkan", data="undo:1"), InlineButton(text="Konfirmasi", data="ok:1")]]
    config = replace(CONFIG, push_kinds=frozenset())
    for kind in sorted(REPLY_KINDS):
        target = item(kind, at=NIGHT, buttons=buttons, expires_at=NIGHT + 15 * M)
        got = run(target, *full_budget(NIGHT), now=NIGHT, config=config)
        assert (got.action, got.priority, got.deliver_after) == (Action.SEND, None, None), kind


def test_new_replies_expire_after_15_minutes_by_default() -> None:
    target = item(K.REPLY_WATCHLIST)
    assert target.expires_at == NOW + 15 * M
    assert run(target, now=NOW + 15 * M + S).action is Action.EXPIRE


# --- kill switch ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(NotificationKind))
def test_kill_switch(kind: NotificationKind) -> None:
    config = replace(CONFIG, enabled=False)
    got = run(item(kind, at=NIGHT, shadow=False), *full_budget(NIGHT), now=NIGHT, config=config)
    if kind in NO_RENDERER_KINDS:
        assert (got.action, got.reason) == (Action.SUPPRESS, Reason.NO_RENDERER)
    elif kind in LEGACY_KINDS or kind in REPLY_KINDS:
        assert got.action is Action.SEND
    else:
        assert (got.action, got.reason) == (Action.SUPPRESS, Reason.ORCHESTRATOR_DISABLED)


# --- 1. shadow -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(NEW_KINDS - REPLY_KINDS - NO_RENDERER_KINDS))
def test_new_kinds_are_shadow_until_listed_in_push_kinds(kind: NotificationKind) -> None:
    got = run(item(kind), config=replace(CONFIG, push_kinds=frozenset()))
    assert (got.action, got.reason) == (Action.SUPPRESS, Reason.SHADOW)
    assert got.priority == policy_for(kind).priority


# --- 0. kinds without a renderer -----------------------------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("kind", sorted(NO_RENDERER_KINDS))
def test_kinds_without_a_renderer_are_never_sent(kind: NotificationKind, enabled: bool) -> None:
    """WP-TPL §5: community_spike (M10) and reply_chart (M11) have no renderer: stored, never rendered or
    sent, whatever the kill switch, NOTIFY_PUSH_KINDS, shadow flag, priority or group history."""
    config = replace(CONFIG, enabled=enabled, push_kinds=frozenset(NotificationKind))
    queued = row(status="queued", priority=P.P2, group_key="community:BTC", reason="digest")
    for shadow in (None, False, True):
        for priority in (None, P.P0, P.P1):
            target = item(kind, shadow=shadow, priority=priority, group_key="community:BTC")
            for history in ((), (queued,)):
                got = run(target, *history, config=config)
                assert (got.action, got.reason) == (Action.SUPPRESS, Reason.NO_RENDERER)
                assert got.deliver_after is None
                assert got.aggregated_into is None


def test_community_spike_stays_p3_whatever_the_producer_sets() -> None:
    """Never pushed (SPEC M10 row), also once a renderer exists; other kinds keep the producer priority."""
    for priority in P:
        assert item(K.COMMUNITY_SPIKE, priority=priority).priority is P.P3
    assert item(K.NEWS_IMPORTANT, priority=P.P1).priority is P.P1
    assert item(K.MARKET_MOVE, priority=P.P3, **move()).priority is P.P3  # volume evidence


def test_shadow_flag_overrides_push_kinds() -> None:
    listed = replace(CONFIG, push_kinds=frozenset({K.MARKET_MOVE}))
    unlisted = replace(CONFIG, push_kinds=frozenset())
    assert run(item(K.MARKET_MOVE, **move()), config=listed).reason != Reason.SHADOW
    assert run(item(K.MARKET_MOVE, shadow=True, **move()), config=listed).reason == Reason.SHADOW
    # shadow=False: a producer replacing a legacy push (market_move in mode on).
    assert run(item(K.MARKET_MOVE, shadow=False, **move()), config=unlisted).reason != Reason.SHADOW
    assert run(item(K.NEWS_CRITICAL), config=unlisted).reason == Reason.SHADOW


def test_shadow_comes_before_everything_else() -> None:
    target = item(K.MARKET_MOVE, expires_at=NOW - H, shadow=True, **move())
    assert run(target).reason == Reason.SHADOW


# --- 2. expiry -----------------------------------------------------------------------------------------


def test_expired_request() -> None:
    target = item(K.NEWS_IMPORTANT, at=NOW - 3 * H)
    got = run(target)
    assert (got.action, got.reason, got.expires_at) == (Action.EXPIRE, Reason.EXPIRED, NOW - H)
    assert run(item(K.NEWS_IMPORTANT, at=NOW - 2 * H)).action is Action.HOLD  # exactly at expiry: not yet


# --- 3. dedupe -----------------------------------------------------------------------------------------

DEDUPE_CASES = [
    (K.MARKET_MOVE, None, 2 * H),
    (K.RISK_LEVEL_CHANGED, P.P0, 6 * H),
    (K.RISK_LEVEL_CHANGED, P.P1, 30 * M),
    (K.RISK_LEVEL_CHANGED, P.P2, 2 * H),
    (K.RISK_REMINDER, None, 24 * H),
    (K.REPORT_PORTFOLIO_DAILY, None, 24 * H),
    (K.OPPORTUNITY_REPORT, None, 2 * H),
    (K.NEWS_CRITICAL, None, 6 * H),
    (K.NEWS_IMPORTANT, None, 2 * H),
    (K.COMMUNITY_SPIKE, None, 24 * H),
]


@pytest.mark.usefixtures("renderers")
@pytest.mark.parametrize(("kind", "priority", "window"), DEDUPE_CASES)
def test_dedupe_window_per_kind(kind: NotificationKind, priority: Priority | None, window: timedelta) -> None:
    fields: dict[str, Any] = {"dedupe_key": "key:1", "level_rank": 1}
    if priority is not None:
        fields["priority"] = priority
    target = item(kind, **fields)
    inside = row(dedupe_key="key:1", level_rank=1, requested_at=NOW - window + S)
    edge = row(dedupe_key="key:1", level_rank=1, requested_at=NOW - window)
    got = run(target, inside)
    assert (got.action, got.reason) == (Action.SUPPRESS, Reason.DUPLICATE)
    assert run(target, edge).reason != Reason.DUPLICATE


@pytest.mark.parametrize(
    ("status", "duplicate"),
    [
        ("sent", True),
        ("queued", True),
        ("aggregated", True),
        ("suppressed", False),
        ("expired", False),
        ("failed", False),
        ("pending", False),
    ],
)
def test_dedupe_counts_sent_queued_and_aggregated_rows(status: str, duplicate: bool) -> None:
    target = item(K.MARKET_MOVE, **move(alert="a1"))
    other = row(status=status, dedupe_key=target.dedupe_key, requested_at=NOW - 5 * M)
    assert (run(target, other).reason == Reason.DUPLICATE) is duplicate


def test_same_event_twice_is_one_message() -> None:
    event_id = uuid.uuid4()
    first = item(K.NEWS_CRITICAL, event_id=event_id)
    assert run(first).action is Action.SEND
    sent = row(dedupe_key=first.dedupe_key, priority=P.P0, requested_at=NOW - S, kind="news_critical")
    assert run(item(K.NEWS_CRITICAL, event_id=event_id), sent).reason == Reason.DUPLICATE


def test_a_higher_level_passes_dedupe_as_escalation() -> None:
    """risk P1: 30 min per (asset, kind) unless escalation."""
    sent = row(
        dedupe_key="risk:utama:ETH", group_key="risk:ETH", level_rank=2, priority=P.P1, requested_at=NOW - M
    )
    higher = item(K.RISK_LEVEL_CHANGED, **{**risk(level=3, priority=P.P1), "dedupe_key": "risk:utama:ETH"})
    same = item(K.RISK_LEVEL_CHANGED, **{**risk(level=2, priority=P.P1), "dedupe_key": "risk:utama:ETH"})
    got = run(higher, sent, holdings=frozenset({"ETH"}))
    assert got.action is Action.HOLD
    assert got.escalated_from == 2
    assert run(same, sent).reason == Reason.DUPLICATE


# --- 4. P3 ---------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("renderers")
def test_p3_is_report_only() -> None:
    assert run(item(K.COMMUNITY_SPIKE, group_key="community:BTC")).reason == Reason.REPORT_ONLY
    evidence = item(K.MARKET_MOVE, **move(priority=P.P3, level_rank=1))
    assert run(evidence).reason == Reason.REPORT_ONLY
    sent = row(group_key="move:BTC:up", requested_at=NOW - M)
    got = run(evidence, sent)
    assert (got.action, got.reason, got.priority) == (Action.SUPPRESS, Reason.REPORT_ONLY, P.P3)


def test_p3_is_aggregated_into_a_queued_message_of_its_group() -> None:
    """A volume anomaly inside a price message."""
    queued = row(status="queued", priority=P.P2, group_key="move:BTC:up", reason="digest")
    queued_p3 = row(status="queued", priority=P.P3, group_key="move:BTC:up", reason="digest")
    other_group = row(status="queued", priority=P.P2, group_key="move:ETH:up", reason="digest")
    evidence = item(K.MARKET_MOVE, **move(priority=P.P3, level_rank=1))
    got = run(evidence, queued, queued_p3, other_group)
    assert (got.action, got.reason, got.aggregated_into) == (Action.AGGREGATE, Reason.EVIDENCE, queued.id)
    assert got.priority is P.P3
    assert run(evidence, queued_p3).reason == Reason.REPORT_ONLY


# --- 5. holdings ---------------------------------------------------------------------------------------


def test_market_move_of_a_held_asset_is_p1() -> None:
    not_held = run(item(K.MARKET_MOVE, **move("SOL")), holdings=frozenset({"BTC"}))
    assert (not_held.priority, not_held.reason) == (P.P2, Reason.DIGEST)
    # Holdings of the state count even when classify had none.
    held = run(item(K.MARKET_MOVE, **move("BTC")), holdings=frozenset({"BTC"}))
    assert (held.action, held.priority, held.reason) == (Action.HOLD, P.P1, Reason.SETTLE)
    assert held.expires_at == NOW + 30 * M
    # Other kinds keep their priority.
    opportunity = run(item(K.OPPORTUNITY_REPORT, holding_asset="BTC"), holdings=frozenset({"BTC"}))
    assert opportunity.priority is P.P2


# --- 6. correlation ------------------------------------------------------------------------------------


def test_high_risk_absorbs_the_queued_watch_of_its_group() -> None:
    """A HIGH risk alert never waits for the digest of an earlier WATCH."""
    watch = row(status="queued", priority=P.P2, group_key="risk:ETH", level_rank=1, reason="digest")
    high = item(K.RISK_LEVEL_CHANGED, holdings=frozenset({"ETH"}), **risk(level=3, priority=P.P1))
    got = run(high, watch)
    assert got.action is Action.HOLD
    assert (got.reason, got.priority) == (Reason.SETTLE, P.P1)
    assert got.absorbs == (watch.id,)
    assert got.escalated_from is None  # the WATCH never reached the user


def test_weaker_item_joins_the_queued_row() -> None:
    queued = row(status="queued", priority=P.P1, group_key="move:BTC:up", level_rank=2, reason="settle")
    for level in (1, 2):
        sibling = item(K.MARKET_MOVE, holdings=frozenset({"BTC"}), **move(level_rank=level))
        got = run(sibling, queued)
        assert (got.action, got.reason, got.aggregated_into) == (
            Action.AGGREGATE,
            Reason.GROUP_QUEUED,
            queued.id,
        )
        assert got.priority is P.P1


def test_higher_level_absorbs_but_never_lowers_the_priority() -> None:
    queued = row(status="queued", priority=P.P1, group_key="move:BTC:up", level_rank=1, reason="settle")
    stronger = item(K.MARKET_MOVE, **move(level_rank=3))  # not held: P2 on its own
    got = run(stronger, queued)
    assert got.absorbs == (queued.id,)
    assert (got.priority, got.reason) == (P.P1, Reason.SETTLE)


@pytest.mark.parametrize(("priority", "window"), [(P.P1, 300 * S), (P.P2, 3600 * S)])
def test_correlation_window_after_a_sent_message(priority: Priority, window: timedelta) -> None:
    holdings = frozenset({"BTC"}) if priority is P.P1 else frozenset()
    target = item(K.MARKET_MOVE, holdings=holdings, **move(level_rank=2))
    inside = row(group_key="move:BTC:up", priority=priority, level_rank=2, requested_at=NOW - window + S)
    outside = row(group_key="move:BTC:up", priority=priority, level_rank=2, requested_at=NOW - window)
    got = run(target, inside, holdings=holdings)
    assert (got.action, got.reason, got.aggregated_into) == (Action.AGGREGATE, Reason.GROUP_SENT, inside.id)
    assert run(target, outside, holdings=holdings).action is Action.HOLD


def test_window_counts_from_the_send_time() -> None:
    sent = row(group_key="move:BTC:up", level_rank=2, requested_at=NOW - 2 * H, sent_at=NOW - 10 * M)
    assert run(item(K.MARKET_MOVE, **move()), sent).reason == Reason.GROUP_SENT


def test_lower_timeframe_candle_inside_the_span_is_the_same_move() -> None:
    """R4: a 4h candle containing a 5m candle already sent, long after the correlation window."""
    base = wib(21, 4)
    sent = row(
        group_key="move:BTC:up",
        level_rank=2,
        span=(base, base + 5 * M),
        requested_at=base + 15 * M,
    )
    four_hours = item(K.MARKET_MOVE, at=base + 4 * H, span_start=base, span_end=base + 4 * H, **move())
    got = run(four_hours, sent, now=base + 4 * H)
    assert (got.action, got.reason, got.aggregated_into) == (Action.AGGREGATE, Reason.GROUP_SENT, sent.id)
    earlier = replace(sent, span=(base - 5 * M, base))
    assert run(four_hours, earlier, now=base + 4 * H).action is Action.HOLD


def test_one_move_on_5m_15m_and_1h_is_one_message() -> None:
    """Criterion a4: the confirmations arrive at 10:15, 11:00 and 12:00 WIB; only the first is sent."""
    base = wib(21, 10)
    holdings = frozenset({"BTC"})
    first = item(
        K.MARKET_MOVE, at=base + 15 * M, holdings=holdings, span_start=base, span_end=base + 5 * M, **move()
    )
    decision = run(first, now=base + 15 * M, holdings=holdings)
    assert (decision.action, decision.priority) == (Action.HOLD, P.P1)
    sent = row(
        priority=P.P1,
        group_key=first.group_key,
        level_rank=2,
        span=first.span,
        requested_at=first.requested_at,
        sent_at=first.requested_at + 15 * S,
    )
    second = item(
        K.MARKET_MOVE, at=base + H, holdings=holdings, span_start=base, span_end=base + 15 * M, **move()
    )
    decision = run(second, sent, now=base + H, holdings=holdings)
    assert (decision.action, decision.aggregated_into) == (Action.AGGREGATE, sent.id)
    joined = row(
        status="aggregated",
        priority=P.P1,
        group_key=first.group_key,
        level_rank=2,
        span=second.span,
        requested_at=second.requested_at,
    )
    third = item(
        K.MARKET_MOVE, at=base + 2 * H, holdings=holdings, span_start=base, span_end=base + H, **move()
    )
    decision = run(third, sent, joined, now=base + 2 * H, holdings=holdings)
    assert (decision.action, decision.aggregated_into) == (Action.AGGREGATE, sent.id)


def test_escalation_continues_and_records_the_sent_level() -> None:
    sent = row(group_key="move:BTC:up", level_rank=1, requested_at=NOW - 5 * M)
    got = run(item(K.MARKET_MOVE, **move(level_rank=3)), sent)
    assert (got.action, got.reason, got.escalated_from) == (Action.HOLD, Reason.DIGEST, 1)


def test_escalation_is_against_the_last_sent_message_only() -> None:
    """R8: a shadow MODERATE followed by a HIGH gives no "naik dari"."""
    shadow = row(
        status="suppressed", reason="shadow", group_key="move:BTC:up", level_rank=1, requested_at=NOW - M
    )
    got = run(item(K.MARKET_MOVE, **move(level_rank=2)), shadow)
    assert (got.action, got.escalated_from) == (Action.HOLD, None)
    # A row aggregated into a sent message (a digest line) did reach the user.
    in_digest = row(
        status="aggregated",
        group_key="move:BTC:up",
        level_rank=1,
        requested_at=NOW - 30 * M,
        sent_at=NOW - 20 * M,
    )
    assert run(item(K.MARKET_MOVE, **move(level_rank=2)), in_digest).escalated_from == 1
    # A row aggregated into a message that was never sent did not.
    unsent = replace(in_digest, sent_at=None)
    assert run(item(K.MARKET_MOVE, **move(level_rank=2)), unsent).escalated_from is None
    # The newest delivered row is the reference, not the highest one.
    old_high = row(group_key="move:BTC:up", level_rank=3, requested_at=NOW - 40 * M)
    new_low = row(group_key="move:BTC:up", level_rank=1, requested_at=NOW - 10 * M)
    assert run(item(K.MARKET_MOVE, **move(level_rank=2)), old_high, new_low).escalated_from == 1


def test_p0_absorbs_queued_rows_and_is_never_aggregated() -> None:
    """News confirmation escalates once: the queued unconfirmed P2 joins the P0, which is sent at once."""
    cluster = {"dedupe_key": "news:7:p0", "group_key": "news:7"}
    queued = row(status="queued", priority=P.P2, group_key="news:7", level_rank=1, reason="digest")
    got = run(item(K.NEWS_CRITICAL, level_rank=3, **cluster), queued)
    assert (got.action, got.absorbs, got.priority) == (Action.SEND, (queued.id,), P.P0)
    sent_p2 = row(group_key="news:7", level_rank=1, requested_at=NOW - 20 * M)
    got = run(item(K.NEWS_CRITICAL, level_rank=3, **cluster), sent_p2)
    assert (got.action, got.escalated_from) == (Action.SEND, 1)
    sent_p0 = row(group_key="news:7", level_rank=3, priority=P.P0, requested_at=NOW - M)
    got = run(item(K.NEWS_CRITICAL, level_rank=3, dedupe_key="news:7:b", group_key="news:7"), sent_p0)
    assert (got.action, got.escalated_from) == (Action.SEND, None)


# --- 7. quiet hours ------------------------------------------------------------------------------------


def test_p2_in_quiet_hours_waits_for_the_0600_digest() -> None:
    at = wib(21, 23, 30)
    got = run(item(K.MARKET_MOVE, at=at, **move()), now=at)
    assert (got.action, got.reason, got.deliver_after) == (Action.HOLD, Reason.QUIET, wib(22, 6))
    # The lifetime restarts at the release, so the move is still in the 06:00 digest.
    assert got.expires_at == wib(22, 8)


def test_p2_after_the_last_digest_of_the_day_waits_for_0600() -> None:
    at = wib(21, 22, 30)
    got = run(item(K.NEWS_IMPORTANT, at=at), now=at)
    assert (got.reason, got.deliver_after, got.expires_at) == (Reason.QUIET, wib(22, 6), wib(22, 8))
    early = wib(21, 21, 30)
    got = run(item(K.NEWS_IMPORTANT, at=early), now=early)
    assert (got.reason, got.deliver_after, got.expires_at) == (Reason.DIGEST, wib(21, 22), early + 2 * H)


def test_producer_expiry_is_not_extended_by_quiet_hours() -> None:
    """An opportunity that ends at 03:00 WIB is not shown in the 06:00 digest."""
    until = wib(22, 3)
    got = run(item(K.OPPORTUNITY_REPORT, at=NIGHT - H, expires_at=until), now=NIGHT - H)
    assert (got.reason, got.deliver_after, got.expires_at) == (Reason.QUIET, wib(22, 6), until)


def test_p1_in_quiet_hours_waits_unless_held_or_system() -> None:
    target = item(K.NEWS_IMPORTANT, at=NIGHT, priority=P.P1, group_key="news:9")
    got = run(target, now=NIGHT)
    assert (got.action, got.reason, got.deliver_after, got.priority) == (
        Action.HOLD,
        Reason.QUIET,
        wib(22, 6),
        P.P1,
    )
    held = item(K.RISK_LEVEL_CHANGED, at=NIGHT, holdings=frozenset({"ETH"}), **risk(level=3, priority=P.P1))
    assert run(held, now=NIGHT).reason == Reason.SETTLE
    system = replace(target, category=NotificationCategory.SYSTEM)
    assert run(system, now=NIGHT).reason == Reason.SETTLE


def test_p0_is_never_held() -> None:
    """P0 at 02:00 WIB with the P1 budget used: sent at once, group or not."""
    for fields in ({}, {"group_key": "news:1", "dedupe_key": "news:1"}):
        got = run(item(K.NEWS_CRITICAL, at=NIGHT, **fields), *full_budget(NIGHT), now=NIGHT)
        assert (got.action, got.deliver_after, got.priority) == (Action.SEND, None, P.P0)
    critical = item(K.RISK_LEVEL_CHANGED, at=NIGHT, **risk(level=4, priority=P.P0))
    assert run(critical, *full_budget(NIGHT), now=NIGHT).action is Action.SEND


# --- 8. budget -----------------------------------------------------------------------------------------


def test_seventh_orchestrated_p1_in_an_hour_is_held_for_the_catchup() -> None:
    rows = full_budget()
    target = item(K.MARKET_MOVE, holdings=frozenset({"BTC"}), **move())
    got = run(target, *rows, holdings=frozenset({"BTC"}))
    assert (got.action, got.reason, got.priority) == (Action.HOLD, Reason.BUDGET, P.P1)
    assert got.deliver_after == NOW - 50 * M + H  # when the oldest message leaves the hour
    assert got.expires_at == got.deliver_after + 30 * M
    assert run(target, *rows[1:], holdings=frozenset({"BTC"})).reason == Reason.SETTLE


def test_budget_counts_only_orchestrated_p1_sent_in_the_last_hour() -> None:
    target = item(K.MARKET_MOVE, holdings=frozenset({"BTC"}), **move())
    not_counted = [
        *(
            row(priority=P.P1, legacy=True, kind="service_down", requested_at=NOW - i * M)
            for i in range(1, 4)
        ),
        *(row(priority=P.P0, kind="news_critical", requested_at=NOW - i * M) for i in range(4, 8)),
        *(row(priority=P.P2, requested_at=NOW - i * M) for i in range(8, 12)),
        *(row(priority=P.P1, requested_at=NOW - H - i * M) for i in range(0, 6)),
        row(priority=P.P1, status="aggregated", requested_at=NOW - M, sent_at=NOW - M),
        row(priority=P.P1, status="queued", reason="budget", requested_at=NOW - M),
    ]
    assert run(target, *not_counted, holdings=frozenset({"BTC"})).reason == Reason.SETTLE
    counted = [*full_budget()[:5], row(priority=P.P1, kind="p1_catchup", requested_at=NOW - 2 * M)]
    assert run(target, *counted, holdings=frozenset({"BTC"})).reason == Reason.BUDGET


def test_groups_still_settling_use_the_budget() -> None:
    rows = full_budget()[:5]
    settling = row(
        status="queued", priority=P.P1, group_key="risk:SOL", reason="settle", requested_at=NOW - 5 * S
    )
    sibling = replace(settling, id=uuid.uuid4())
    target = item(K.MARKET_MOVE, holdings=frozenset({"BTC"}), **move())
    got = run(target, *rows, settling, sibling, holdings=frozenset({"BTC"}))
    assert got.reason == Reason.BUDGET
    assert got.deliver_after == NOW - 50 * M + H


def test_budget_slot_inside_quiet_hours_waits_for_their_end_unless_exempt() -> None:
    """Budget used at 22:50 WIB, the oldest P1 leaves the hour at 23:00: a P1 without quiet-hours exception is
    held until 06:00, a held asset's P1 only until the slot frees."""
    at = wib(21, 22, 50)
    rows = full_budget(at)
    got = run(item(K.NEWS_IMPORTANT, at=at, priority=P.P1), *rows, now=at)
    assert (got.action, got.reason, got.deliver_after) == (Action.HOLD, Reason.BUDGET, wib(22, 6))
    assert got.expires_at == wib(22, 8)  # the lifetime restarts at the release
    holdings = frozenset({"BTC"})
    held = item(K.MARKET_MOVE, at=at, holdings=holdings, **move())
    got = run(held, *rows, now=at, holdings=holdings)
    assert (got.action, got.reason, got.deliver_after) == (Action.HOLD, Reason.BUDGET, wib(21, 23))
    system = replace(item(K.NEWS_IMPORTANT, at=at, priority=P.P1), category=NotificationCategory.SYSTEM)
    assert run(system, *rows, now=at).deliver_after == wib(21, 23)


def test_budget_free_at() -> None:
    sent = [row(priority=P.P1, requested_at=NOW - m * M) for m in (55, 40, 30)]
    assert budget_free_at(sent, now=NOW, limit=4) is None
    assert budget_free_at(sent, now=NOW, limit=3) == NOW + 5 * M
    assert budget_free_at(sent, now=NOW, limit=2) == NOW + 20 * M
    assert budget_free_at(sent, now=NOW, limit=1, exclude=[sent[0].id, sent[1].id]) == NOW + 30 * M
    with pytest.raises(ValueError, match="limit"):
        budget_free_at(sent, now=NOW, limit=0)


# --- 9. route ------------------------------------------------------------------------------------------


def test_p2_waits_for_the_next_digest_tick() -> None:
    got = run(item(K.OPPORTUNITY_REPORT, group_key="opp:SOL"))
    assert (got.action, got.reason, got.deliver_after) == (Action.HOLD, Reason.DIGEST, wib(21, 11))
    assert got.expires_at == NOW + 2 * H


def test_report_c_is_its_own_scheduled_message() -> None:
    at = wib(21, 7, 10)
    got = run(item(K.REPORT_PORTFOLIO_DAILY, at=at, dedupe_key="report_c:2026-12-21"), now=at)
    assert (got.action, got.priority, got.expires_at) == (Action.SEND, P.P2, at + 6 * H)


def test_p1_of_a_group_settles_and_p1_without_group_is_sent() -> None:
    target = item(K.RISK_LEVEL_CHANGED, holdings=frozenset({"ETH"}), **risk(level=3, priority=P.P1))
    got = run(target)
    assert (got.action, got.reason, got.deliver_after) == (Action.HOLD, Reason.SETTLE, NOW + 15 * S)
    assert got.expires_at == NOW + 30 * M  # a settle hold does not extend the lifetime
    alone = item(K.RISK_LEVEL_CHANGED, priority=P.P1)
    assert run(alone).action is Action.SEND
    assert run(target, config=replace(CONFIG, settle=timedelta(0))).action is Action.SEND


def test_decision_fields_match_the_action() -> None:
    queued = row(status="queued", priority=P.P2, group_key="move:BTC:up", level_rank=2, reason="digest")
    cases = [
        run(item(K.MARKET_MOVE, **move())),
        run(item(K.MARKET_MOVE, **move()), queued),
        run(item(K.MARKET_MOVE, shadow=True, **move())),
        run(item(K.NEWS_CRITICAL)),
        run(item(K.NEWS_CRITICAL, at=NOW - 7 * H)),
    ]
    assert [decision.action for decision in cases] == [
        Action.HOLD,
        Action.AGGREGATE,
        Action.SUPPRESS,
        Action.SEND,
        Action.EXPIRE,
    ]
    for decision in cases:
        assert (decision.deliver_after is not None) == (decision.action is Action.HOLD)
        assert (decision.aggregated_into is not None) == (decision.action is Action.AGGREGATE)
        assert decision.reason is not None or decision.action is Action.SEND


def test_rows_with_string_status_and_priority_from_the_database() -> None:
    plain = row(status="queued", group_key="risk:ETH", level_rank=1, reason="digest")
    plain = replace(plain, priority="P2")  # type: ignore[arg-type]
    high = item(K.RISK_LEVEL_CHANGED, holdings=frozenset({"ETH"}), **risk(level=3, priority=P.P1))
    assert run(high, plain).absorbs == (plain.id,)


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        decide(item(K.TEST), state(), now=datetime(2026, 12, 21, 10), config=CONFIG)


def test_utc_inputs_give_the_same_decision() -> None:
    at = NIGHT.astimezone(UTC)
    got = run(item(K.MARKET_MOVE, at=at, **move()), now=at)
    assert (got.reason, got.deliver_after) == (Reason.QUIET, wib(22, 6))


# --- properties ----------------------------------------------------------------------------------------


def test_community_spike_is_never_pushed() -> None:
    """M10: whatever the configuration and history, community_spike is never sent or queued, never P0/P1."""
    rng = random.Random(20261219)
    statuses = ["sent", "queued", "aggregated", "suppressed", "expired"]
    for _ in range(400):
        now = NOW + timedelta(minutes=rng.randrange(0, 24 * 60))
        config = replace(
            CONFIG,
            push_kinds=frozenset(rng.sample(sorted(NEW_KINDS), rng.randrange(0, len(NEW_KINDS) + 1))),
            enabled=rng.random() < 0.8,
            volume_to_digest=rng.random() < 0.5,
        )
        rows = [
            row(
                status=rng.choice(statuses),
                priority=rng.choice([P.P0, P.P1, P.P2, P.P3]),
                group_key=rng.choice(["community:BTC", "move:BTC:up", None]),
                dedupe_key=rng.choice(["community:BTC:1", None]),
                level_rank=rng.choice([None, 0, 1, 3]),
                requested_at=now - timedelta(minutes=rng.randrange(1, 600)),
                reason=rng.choice(["digest", "settle", "budget", None]),
            )
            for _ in range(rng.randrange(0, 8))
        ]
        target = item(
            K.COMMUNITY_SPIKE,
            at=now - timedelta(minutes=rng.randrange(0, 30)),
            priority=rng.choice([None, P.P0, P.P1, P.P2, P.P3]),
            shadow=rng.choice([None, True, False]),
            group_key=rng.choice(["community:BTC", None]),
            dedupe_key=rng.choice(["community:BTC:1", None]),
            level_rank=rng.choice([None, 1, 5]),
            holding_asset=rng.choice([None, "BTC"]),
        )
        got = run(target, *rows, now=now, config=config, holdings=frozenset({"BTC"}))
        assert got.action not in (Action.SEND, Action.HOLD)
        assert got.priority is P.P3

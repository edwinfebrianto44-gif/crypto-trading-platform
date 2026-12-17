"""One decision per notification request (SPEC M4 §B.3 decision order, AGENT_DESIGN §10).

Kinds without a renderer (``policy.NO_RENDERER_KINDS``) are suppressed first (``no_renderer``), whatever the
route, kill switch, shadow flag or ``NOTIFY_PUSH_KINDS``. Direct kinds (the 32 legacy kinds and every command
reply) are sent at once, exactly as before M4. Orchestrated kinds go through, in this order:

1. shadow: ``request.shadow`` is True, or None while the kind is not in ``NOTIFY_PUSH_KINDS``;
2. expiry: ``now > expires_at``;
3. dedupe: a sent, queued or aggregated row with the same ``dedupe_key`` within the kind's window (an item
   with a higher ``level_rank`` than that row escalates and passes);
4. P3: report only, or evidence aggregated into a queued P0-P2 row of its group;
5. holdings: a market move of a held asset is raised P2 -> P1;
6. correlation (``group_key``): a stronger item (higher priority or ``level_rank``) absorbs the queued row of
   its group and keeps the higher priority, a weaker one joins it. Without a queued row, the newest delivered
   row of the group sent within the correlation window, or whose span lies inside the item's span (R4),
   absorbs the item unless the item escalates past its level (R8: only delivered rows count, never shadow
   or queued ones). P0 absorbs queued rows but is never aggregated into a delivered row;
7. quiet hours: P2 waits for the first digest tick after the window, P1 for its end unless the asset is held
   or the category is ``system``; P0 continues;
8. budget: orchestrated P1 messages sent in the last hour plus groups still settling reach
   ``p1_max_per_hour`` -> held until a slot frees (released as ``p1_catchup``), or until the end of quiet
   hours when the slot frees inside them and the item has no quiet-hours exception; P0 is never budgeted;
9. route: P2 to the next digest tick, scheduled P2 (report C) at once; a P1 with a group settles for
   ``settle`` so siblings join it; everything else, P0 included, is sent at once. P0 is never held.

Holds for quiet hours and budget restart the policy lifetime at ``deliver_after`` (a P2 from 23:30 is still
in the 06:00 digest); an ``expires_at`` set by the producer is never extended.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from app.notifier.messages import NotificationCategory, NotificationKind, NotificationRequest, Priority
from app.orchestrator.policy import (
    HOLDING_UPGRADE_KINDS,
    PRIORITY_RANK,
    KindPolicy,
    Route,
    higher_priority,
    lane_for,
    policy_for,
)
from app.orchestrator.quiet import (
    in_quiet_hours,
    next_digest_tick,
    next_quiet_start,
    quiet_end,
    require_aware,
)
from app.orchestrator.state import Classified, OrchestratorConfig, OrchestratorState, Row, RowStatus

if TYPE_CHECKING:
    import uuid

# Orchestrated P1 messages count against p1_max_per_hour for this long after they were sent.
BUDGET_WINDOW: Final = timedelta(hours=1)
_DEDUPE_STATUSES: Final = frozenset({RowStatus.SENT, RowStatus.QUEUED, RowStatus.AGGREGATED})


class Action(StrEnum):
    SEND = "send"
    HOLD = "hold"
    AGGREGATE = "aggregate"
    SUPPRESS = "suppress"
    EXPIRE = "expire"


class Reason(StrEnum):
    """Reason codes stored in ``notifications.suppressed_reason``."""

    # suppress / expire
    NO_RENDERER = "no_renderer"
    SHADOW = "shadow"
    ORCHESTRATOR_DISABLED = "orchestrator_disabled"
    DUPLICATE = "duplicate"
    REPORT_ONLY = "report_only"
    EXPIRED = "expired"
    # aggregate: P3 evidence in a queued row; joined a queued row (merged at release); absorbed by a
    # delivered row of the group (not sent again)
    EVIDENCE = "evidence"
    GROUP_QUEUED = "group_queued"
    GROUP_SENT = "group_sent"
    # hold
    QUIET = "quiet"
    BUDGET = "budget"
    DIGEST = "digest"
    SETTLE = "settle"


@dataclass(frozen=True, slots=True)
class Decision:
    action: Action
    reason: str | None
    deliver_after: datetime | None  # HOLD only
    aggregated_into: uuid.UUID | None  # AGGREGATE only
    priority: Priority | None  # effective priority to store; None only for replies
    escalated_from: int | None  # level_rank of the delivered row this item escalates (template "naik dari")
    # Queued rows of the group that become aggregated into this item; it carries their content.
    absorbs: tuple[uuid.UUID, ...] = ()
    # Expiry to store: Classified.expires_at, or later after a hold for quiet hours or budget.
    expires_at: datetime | None = None


def classify(
    request: NotificationRequest, *, event_id: uuid.UUID, requested_at: datetime, holdings: frozenset[str]
) -> Classified:
    """Map a v1 or v2 request onto its kind policy. ``requested_at`` is the envelope's ``produced_at``."""
    require_aware(requested_at, "requested_at")
    policy = policy_for(request.kind)
    category = policy.category
    priority = None if category == NotificationCategory.REPLY else request.priority or policy.priority
    if policy.priority == Priority.P3 and not policy.legacy:
        priority = Priority.P3  # never pushed (community_spike): a producer priority cannot raise it
    held = request.holding_asset is not None and request.holding_asset in holdings
    if not held and request.kind == NotificationKind.PRICE_MOVEMENT:
        held = not _alert_assets(request.data).isdisjoint(holdings)
    if held and priority == Priority.P2 and request.kind in HOLDING_UPGRADE_KINDS:
        priority = Priority.P1
    span = None
    if request.span_start is not None and request.span_end is not None:
        span = (request.span_start, request.span_end)
    return Classified(
        event_id=event_id,
        kind=request.kind,
        category=category,
        priority=priority,
        lane=lane_for(category, priority),
        route=policy.route,
        dedupe_key=request.dedupe_key or f"event:{event_id}",
        group_key=request.group_key,
        span=span,
        level_rank=request.level_rank,
        requested_at=requested_at,
        expires_at=request.expires_at or _lifetime_end(policy, priority, requested_at),
        holding_asset=request.holding_asset,
        held=held,
        shadow=request.shadow,
        silent=request.silent or request.kind == NotificationKind.DIGEST,
        producer_expiry=request.expires_at is not None,
    )


def decide(
    item: Classified, state: OrchestratorState, *, now: datetime, config: OrchestratorConfig
) -> Decision:
    """The decision for ``item`` at ``now``. ``state.recent`` must not contain the item's own row."""
    require_aware(now, "now")
    policy = policy_for(item.kind)
    reply = item.category == NotificationCategory.REPLY
    expired = item.expires_at is not None and now > item.expires_at
    if not policy.has_renderer:
        # Nothing can render it (no shadow text either): stored only, even with the kill switch.
        return _final(Action.SUPPRESS, Reason.NO_RENDERER, item)
    if not config.enabled:
        # Kill switch: legacy kinds take the pre-M4 path; command replies are never suppressed.
        if not (policy.legacy or reply):
            return _final(Action.SUPPRESS, Reason.ORCHESTRATOR_DISABLED, item)
        return _final(Action.EXPIRE, Reason.EXPIRED, item) if expired else _final(Action.SEND, None, item)
    if item.route == Route.DIRECT:
        return _direct(item, expired=expired, reply=reply, config=config)

    # 1-2. shadow, expiry
    if item.shadow is True or (item.shadow is None and item.kind not in config.push_kinds):
        return _final(Action.SUPPRESS, Reason.SHADOW, item)
    if expired:
        return _final(Action.EXPIRE, Reason.EXPIRED, item)
    priority = item.priority
    if priority is None:
        raise ValueError(f"orchestrated kind {item.kind.value} needs a priority")
    # 3. dedupe
    if _is_duplicate(item, policy.dedupe_window_for(priority), state.recent):
        return _final(Action.SUPPRESS, Reason.DUPLICATE, item)
    group = [row for row in state.recent if item.group_key is not None and row.group_key == item.group_key]
    queued = [row for row in group if row.status == RowStatus.QUEUED and _rank(row.priority) > 0]
    # 4. P3
    if priority == Priority.P3:
        if queued:
            return _final(Action.AGGREGATE, Reason.EVIDENCE, item, into=_strongest(queued).id)
        return _final(Action.SUPPRESS, Reason.REPORT_ONLY, item)
    # 5. holdings
    held = item.held or (item.holding_asset is not None and item.holding_asset in state.holdings)
    if held and priority == Priority.P2 and item.kind in HOLDING_UPGRADE_KINDS:
        priority = Priority.P1
    # 6. correlation
    absorbs: tuple[uuid.UUID, ...] = ()
    escalated_from: int | None = None
    if item.group_key is not None:
        if queued:
            target = _strongest(queued)
            if not _outranks(priority, item.level_rank, target):
                return _final(Action.AGGREGATE, Reason.GROUP_QUEUED, item, priority=priority, into=target.id)
            absorbs = tuple(row.id for row in queued)
            for row in queued:
                if row.priority is not None:
                    priority = higher_priority(priority, Priority(row.priority))
            escalated_from = _escalation(item, _reference(item, priority, group, config))
        else:
            reference = _reference(item, priority, group, config)
            escalated_from = _escalation(item, reference)
            if reference is not None and escalated_from is None and priority != Priority.P0:
                return _final(Action.AGGREGATE, Reason.GROUP_SENT, item, priority=priority, into=reference.id)
    out = _Outcome(item, policy, priority, escalated_from, absorbs)
    # P1 of a held asset or of category system is pushed during quiet hours.
    quiet_exempt = held or item.category == NotificationCategory.SYSTEM
    # 7. quiet hours
    if in_quiet_hours(now, config.quiet):
        if priority == Priority.P2:
            tick = next_digest_tick(
                quiet_end(now, config.quiet), config.quiet, interval=config.digest_interval
            )
            return out.hold(tick, Reason.QUIET)
        if priority == Priority.P1 and not quiet_exempt:
            return out.hold(quiet_end(now, config.quiet), Reason.QUIET)
    # 8. budget
    if priority == Priority.P1:
        free_at = budget_free_at(state.recent, now=now, limit=config.p1_max_per_hour, exclude=absorbs)
        if free_at is not None:
            if not quiet_exempt:
                # A slot that frees at 23:20 must not push a P1 without exception into the night.
                free_at = quiet_end(free_at, config.quiet)
            return out.hold(free_at, Reason.BUDGET)
    # 9. route
    if priority == Priority.P2:
        if item.route == Route.SCHEDULED:
            return out.send()
        tick = next_digest_tick(now, config.quiet, interval=config.digest_interval)
        # The ticks inside quiet hours are skipped: a P2 at 22:30 waits for 06:00 like one at 23:30.
        overnight = next_quiet_start(now, config.quiet) < tick
        return out.hold(tick, Reason.QUIET if overnight else Reason.DIGEST)
    if priority == Priority.P1 and item.group_key is not None and config.settle > timedelta(0):
        return out.hold(now + config.settle, Reason.SETTLE)
    return out.send()


def budget_free_at(
    recent: Iterable[Row], *, now: datetime, limit: int, exclude: Iterable[uuid.UUID] = ()
) -> datetime | None:
    """None while an orchestrated P1 message may go out at ``now``; otherwise the time a slot frees.

    Counted: orchestrated P1 rows sent within ``BUDGET_WINDOW`` before ``now`` (catch-ups included; direct
    system P1 and P0 are not), plus queued P1 groups still settling, which go out within seconds.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    skip = set(exclude)
    sent: list[datetime] = []
    settling: set[str] = set()
    single = 0
    for row in recent:
        if row.priority != Priority.P1 or row.legacy or row.id in skip:
            continue
        if row.status == RowStatus.SENT and row.sent_at is not None and now - row.sent_at < BUDGET_WINDOW:
            sent.append(row.sent_at)
        elif row.status == RowStatus.QUEUED and row.suppressed_reason == Reason.SETTLE:
            if row.group_key is None:
                single += 1
            else:
                settling.add(row.group_key)
    in_flight = len(settling) + single
    used = len(sent) + in_flight
    if used < limit:
        return None
    # A slot frees when the (used - limit + 1)-th oldest message leaves the window; settling groups count
    # as sent now.
    times = sorted([*sent, *([now] * in_flight)])
    return max(now, times[used - limit] + BUDGET_WINDOW)


# --- helpers ---------------------------------------------------------------------------------------------


class _Outcome:
    """Decisions after the correlation step: effective priority, escalation and absorbed rows fixed."""

    __slots__ = ("_absorbs", "_escalated_from", "_item", "_policy", "_priority")

    def __init__(
        self,
        item: Classified,
        policy: KindPolicy,
        priority: Priority,
        escalated_from: int | None,
        absorbs: tuple[uuid.UUID, ...],
    ) -> None:
        self._item = item
        self._policy = policy
        self._priority = priority
        self._escalated_from = escalated_from
        self._absorbs = absorbs

    def send(self) -> Decision:
        return self._decision(Action.SEND, None, None)

    def hold(self, deliver_after: datetime, reason: Reason) -> Decision:
        restart = reason in (Reason.QUIET, Reason.BUDGET)
        return self._decision(Action.HOLD, reason, deliver_after, restart=restart)

    def _decision(
        self, action: Action, reason: Reason | None, deliver_after: datetime | None, *, restart: bool = False
    ) -> Decision:
        return Decision(
            action=action,
            reason=reason,
            deliver_after=deliver_after,
            aggregated_into=None,
            priority=self._priority,
            escalated_from=self._escalated_from,
            absorbs=self._absorbs,
            expires_at=self._expiry(deliver_after if restart else None),
        )

    def _expiry(self, restart: datetime | None) -> datetime | None:
        """The lifetime of the effective priority from the request, or from ``restart`` when that is later."""
        item = self._item
        if item.producer_expiry:
            return item.expires_at
        end = _lifetime_end(self._policy, self._priority, item.requested_at)
        if end is None:
            return item.expires_at
        later = _lifetime_end(self._policy, self._priority, restart) if restart is not None else None
        return end if later is None else max(end, later)


def _direct(item: Classified, *, expired: bool, reply: bool, config: OrchestratorConfig) -> Decision:
    """Pre-M4 delivery: no dedupe beyond the event ID, no quiet hours, budget or digest."""
    if item.shadow is True and not reply:
        return _final(Action.SUPPRESS, Reason.SHADOW, item)
    if expired:
        return _final(Action.EXPIRE, Reason.EXPIRED, item)
    if item.kind == NotificationKind.VOLUME_ANOMALY and config.volume_to_digest:
        return _final(Action.SUPPRESS, Reason.REPORT_ONLY, item)
    return _final(Action.SEND, None, item)


def _final(
    action: Action,
    reason: Reason | None,
    item: Classified,
    *,
    priority: Priority | None = None,
    into: uuid.UUID | None = None,
) -> Decision:
    return Decision(
        action=action,
        reason=reason,
        deliver_after=None,
        aggregated_into=into,
        priority=item.priority if priority is None else priority,
        escalated_from=None,
        expires_at=item.expires_at,
    )


def _lifetime_end(policy: KindPolicy, priority: Priority | None, start: datetime) -> datetime | None:
    lifetime = policy.expiry_for(priority)
    return None if lifetime is None else start + lifetime


def _rank(priority: str | None) -> int:
    return -1 if priority is None else PRIORITY_RANK[priority]


def _is_duplicate(item: Classified, window: timedelta, recent: Sequence[Row]) -> bool:
    if window <= timedelta(0):
        return False
    for row in recent:
        if row.dedupe_key != item.dedupe_key or row.status not in _DEDUPE_STATUSES:
            continue
        if item.requested_at - row.requested_at >= window:
            continue
        if item.level_rank is not None and row.level_rank is not None and item.level_rank > row.level_rank:
            continue  # escalation; the correlation step decides
        return True
    return False


def _strongest(rows: Sequence[Row]) -> Row:
    return max(
        rows,
        key=lambda row: (
            _rank(row.priority),
            -1 if row.level_rank is None else row.level_rank,
            row.requested_at,
        ),
    )


def _outranks(priority: Priority, level: int | None, target: Row) -> bool:
    if PRIORITY_RANK[priority] > _rank(target.priority):
        return True
    return level is not None and target.level_rank is not None and level > target.level_rank


def _reference(
    item: Classified, priority: Priority, group: Sequence[Row], config: OrchestratorConfig
) -> Row | None:
    """The newest delivered row of the group sent within the correlation window, or whose span lies inside
    the item's span (R4: a higher-timeframe candle containing a lower-timeframe candle already sent). P0 has
    no window of its own and uses the longest one, only to find the level it escalates from."""
    window = config.correlation.get(priority)
    if window is None and priority == Priority.P0:
        window = max(config.correlation.values(), default=None)
    delivered = sorted(
        (row for row in group if row.delivered), key=lambda row: row.sent_at or row.requested_at, reverse=True
    )
    for row in delivered:
        moment = row.sent_at or row.requested_at
        if (window is not None and item.requested_at - moment < window) or _contains(item.span, row.span):
            return row
    return None


def _contains(outer: tuple[datetime, datetime] | None, inner: tuple[datetime, datetime] | None) -> bool:
    if outer is None or inner is None:
        return False
    return outer[0] <= inner[0] and inner[1] <= outer[1]


def _escalation(item: Classified, reference: Row | None) -> int | None:
    if reference is None or item.level_rank is None or reference.level_rank is None:
        return None
    return reference.level_rank if item.level_rank > reference.level_rank else None


def _alert_assets(data: Mapping[str, Any]) -> frozenset[str]:
    """Assets of a legacy ``price_movement`` message (``data.alerts[*].asset``)."""
    alerts = data.get("alerts")
    if not isinstance(alerts, list):
        return frozenset()
    return frozenset(
        alert["asset"] for alert in alerts if isinstance(alert, dict) and isinstance(alert.get("asset"), str)
    )

"""Replay of notification requests through the orchestrator (CLI ``notify-replay``, SPEC M4 §B.3).

``events_from_alert_rows`` rebuilds the ``market_move`` requests that M4b mode ``on`` publishes for ``alerts``
rows that passed confirmation; ``events_from_notification_rows`` rebuilds the direct requests of legacy kinds
from ``notifications`` rows. ``simulate`` runs ``classify`` and ``decide`` per event and ``plan_release`` on a
release clock of ``step`` (ticks aligned to the Unix epoch) over an in-memory ``notifications`` table, then
counts per WIB day. Same events in any order -> same result.

Counters per day: ``requests``; ``push_total`` and ``push_P0`` ... ``push_P3``, ``push_reply`` (Telegram
messages, direct ones included, digests and catch-ups by their priority); ``orchestrated_p1`` (messages under
the P1 budget); ``digest``, ``p1_catchup`` (messages) and ``digest_items``, ``catchup_items`` (rows shown in
them); ``held``; ``aggregated`` (rows merged into another row or message); ``expired``; ``suppressed`` and
``suppressed_<reason>``; ``redelivered`` (an event ID seen before, ignored like the unique outbox ID does).
"""

from __future__ import annotations

import re
import uuid
from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from app.core.timefmt import WIB
from app.market.timeframes import Timeframe
from app.notifier.messages import NotificationKind, NotificationRequest, Priority, Severity
from app.orchestrator.decide import Action, Decision, classify, decide
from app.orchestrator.digest import HeldItem, ReleasePlan, merge_member_data, plan_release
from app.orchestrator.policy import LevelScale, level_rank, policy_for
from app.orchestrator.quiet import require_aware
from app.orchestrator.state import Classified, OrchestratorConfig, OrchestratorState, Row, RowStatus

REPLAY_NAMESPACE: Final = uuid.UUID("2f0e6c9a-5d7b-4c4e-8f61-3b9d2a7e5c10")
# Held rows are flushed for this long after the last event; every orchestrated kind expires well before.
FLUSH_HORIZON: Final = timedelta(days=2)
RECENT_WINDOW: Final = timedelta(hours=24)
COUNTERS: Final = (
    "requests",
    "push_total",
    "push_P0",
    "push_P1",
    "push_P2",
    "push_P3",
    "push_reply",
    "orchestrated_p1",
    "digest",
    "digest_items",
    "p1_catchup",
    "catchup_items",
    "held",
    "aggregated",
    "expired",
    "suppressed",
    "redelivered",
)
_ALERT_KINDS: Final = frozenset({"price_movement", "volume_anomaly"})
# The gate's suppressions of a confirmed alert that mode "on" leaves to the orchestrator: cooldown, hourly
# budget and (gate version 2, R4) a move already alerted on a lower timeframe (decide's span rule).
_GATE_ONLY_REASONS: Final = ("cooldown", "hourly budget", "same move already alerted on a lower timeframe")
_SEVERITY: Final = {"MODERATE": Severity.WARNING, "HIGH": Severity.CRITICAL, "EXTREME": Severity.CRITICAL}
_ASSET: Final = re.compile(r"[A-Z0-9]{2,15}")
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_BUDGET_WINDOW: Final = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class ReplayEvent:
    at: datetime  # when the request was published (envelope produced_at)
    event_id: uuid.UUID
    request: NotificationRequest


@dataclass(frozen=True, slots=True)
class ReplayResult:
    per_day: dict[date, dict[str, int]]  # WIB calendar day -> counters (module docstring)
    max_p1_per_hour: int  # orchestrated P1 messages in the busiest WIB clock hour
    decisions: tuple[tuple[uuid.UUID, Decision], ...]  # per event, in processing order


def events_from_alert_rows(
    rows: Sequence[Mapping[str, Any]], *, shadow_floor: bool = True
) -> list[ReplayEvent]:
    """``market_move`` requests for ``alerts`` rows that passed confirmation: status SENT or SHADOW, or
    SUPPRESSED by the gate's cooldown, budget or lower-timeframe cover only. Like M4b mode ``on``:
    ``dedupe_key=alert:<id>``, ``group_key=move:<asset>:<direction>``, span = the candle, ``level_rank``
    MODERATE 1 / HIGH 2 / EXTREME 3, ``holding_asset`` = the asset; price moves keep the policy priority (P2,
    P1 when held), volume anomalies get P3 in the same group (evidence of a queued price message).
    ``shadow_floor`` mirrors ``ALERT_SHADOW_MODE=true``: MODERATE alerts are shadow, HIGH and EXTREME push."""
    events: list[ReplayEvent] = []
    for row in rows:
        kind = str(row.get("kind"))
        if kind not in _ALERT_KINDS or not _confirmed(row):
            continue
        alert_id = uuid.UUID(str(row["id"]))
        asset, direction, severity = str(row["asset"]), str(row["direction"]), str(row["severity"]).upper()
        if severity not in _SEVERITY:
            raise ValueError(f"alert {alert_id}: unknown severity {severity!r}")
        timeframe = Timeframe(str(row["timeframe"]))
        opened = _moment(row["candle_open_time"], "candle_open_time")
        member = {
            "alert_id": str(alert_id),
            "kind": kind,
            "asset": asset,
            "direction": direction,
            "timeframe": timeframe.value,
            "candle_open_time": opened.isoformat(),
            "severity": severity,
            "metrics": _mapping(row.get("metrics")),
            "confirmation": _mapping(row.get("confirmation")),
        }
        request = NotificationRequest(
            kind=NotificationKind.MARKET_MOVE,
            severity=_SEVERITY[severity],
            data={"asset": asset, "direction": direction, "held": False, "members": [member]},
            priority=Priority.P3 if kind == "volume_anomaly" else None,
            dedupe_key=f"alert:{alert_id}",
            group_key=f"move:{asset}:{direction}",
            span_start=opened,
            span_end=opened + timedelta(milliseconds=timeframe.duration_ms),
            level_rank=level_rank(severity, scale=LevelScale.MARKET),
            holding_asset=asset if _ASSET.fullmatch(asset) else None,
            shadow=shadow_floor and severity == "MODERATE",
        )
        at = _moment(row.get("decided_at") or row.get("created_at"), "decided_at")
        events.append(
            ReplayEvent(at=at, event_id=uuid.uuid5(REPLAY_NAMESPACE, f"alert:{alert_id}"), request=request)
        )
    return sorted(events, key=_event_order)


def events_from_notification_rows(rows: Sequence[Mapping[str, Any]]) -> list[ReplayEvent]:
    """Direct requests of legacy kinds from ``notifications`` rows (``outbox_event_id``, ``kind``,
    ``severity``, ``requested_at``). Market alert kinds are skipped (``events_from_alert_rows`` replaces
    them), and so are new kinds: their producers are replayed instead (M4b shadow ``market_move`` rows)."""
    events: list[ReplayEvent] = []
    known = {kind.value for kind in NotificationKind}
    for row in rows:
        name = str(row.get("kind"))
        if name not in known or name in _ALERT_KINDS or not policy_for(NotificationKind(name)).legacy:
            continue
        request = NotificationRequest(
            kind=NotificationKind(name), severity=Severity(str(row.get("severity") or "INFO"))
        )
        at = _moment(row["requested_at"], "requested_at")
        events.append(ReplayEvent(at=at, event_id=uuid.UUID(str(row["outbox_event_id"])), request=request))
    return sorted(events, key=_event_order)


def simulate(
    events: Sequence[ReplayEvent],
    *,
    config: OrchestratorConfig,
    holdings: frozenset[str],
    step: timedelta = timedelta(seconds=15),
) -> ReplayResult:
    """Run the events through the orchestrator with a release pass every ``step``."""
    if step <= timedelta(0):
        raise ValueError("step must be positive")
    for event in events:
        require_aware(event.at, "event time")
    simulation = _Simulation(config, holdings, step)
    ordered = sorted(events, key=_event_order)
    for event in ordered:
        simulation.run_until(event.at)
        simulation.process(event)
    if ordered:
        simulation.run_until(ordered[-1].at + FLUSH_HORIZON)
    return simulation.result()


# --- simulation ------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Record:
    row: Row
    kind: NotificationKind
    expires_at: datetime | None
    data: Mapping[str, Any]
    seq: int  # insertion order; requested_at never decreases along it
    # Rows aggregated into this one at decision time; they reach the user with it.
    children: list[uuid.UUID] = field(default_factory=list)


class _Simulation:
    """In-memory ``notifications`` table plus the release clock.

    ``decide`` reads only rows with the item's dedupe key, rows of its group, orchestrated P1 messages of the
    last hour and queued rows, so the simulation passes exactly those (of the last 24 h) as ``recent``; the
    decision is the same as with every row of the last 24 h.
    """

    def __init__(self, config: OrchestratorConfig, holdings: frozenset[str], step: timedelta) -> None:
        self._config = config
        self._holdings = holdings
        self._step = step
        self._records: dict[uuid.UUID, _Record] = {}
        self._by_dedupe: dict[str, deque[uuid.UUID]] = {}
        self._by_group: dict[str, deque[uuid.UUID]] = {}
        self._queued: set[uuid.UUID] = set()
        self._p1_sends: list[datetime] = []  # orchestrated P1 messages, in send order
        self._p1_rows: list[uuid.UUID] = []  # their rows, parallel to _p1_sends
        self._per_day: dict[date, dict[str, int]] = {}
        self._p1_hours: Counter[tuple[date, int]] = Counter()
        self._decisions: list[tuple[uuid.UUID, Decision]] = []
        self._cursor: datetime | None = None  # earliest release tick not run yet

    def result(self) -> ReplayResult:
        return ReplayResult(
            per_day={day: dict(counts) for day, counts in sorted(self._per_day.items())},
            max_p1_per_hour=max(self._p1_hours.values(), default=0),
            decisions=tuple(self._decisions),
        )

    # --- events

    def process(self, event: ReplayEvent) -> None:
        now = event.at
        if event.event_id in self._records:
            self._count(now, "redelivered")
            return
        item = classify(event.request, event_id=event.event_id, requested_at=now, holdings=self._holdings)
        state = OrchestratorState(recent=self._recent(item, now), holdings=self._holdings)
        decision = decide(item, state, now=now, config=self._config)
        self._decisions.append((event.event_id, decision))
        legacy = policy_for(item.kind).legacy
        status = {
            Action.SEND: RowStatus.SENT,
            Action.HOLD: RowStatus.QUEUED,
            Action.AGGREGATE: RowStatus.AGGREGATED,
            Action.SUPPRESS: RowStatus.SUPPRESSED,
            Action.EXPIRE: RowStatus.EXPIRED,
        }[decision.action]
        row = Row(
            id=event.event_id,
            kind=item.kind.value,
            priority=decision.priority,
            status=status,
            suppressed_reason=decision.reason,
            dedupe_key=item.dedupe_key,
            group_key=item.group_key,
            span=item.span,
            level_rank=item.level_rank,
            requested_at=now,
            sent_at=now if decision.action == Action.SEND else None,
            deliver_after=decision.deliver_after,
            legacy=legacy,
        )
        self._add(row, kind=item.kind, expires_at=decision.expires_at, data=event.request.data)
        self._count(now, "requests")
        if decision.action == Action.SEND:
            self._push(now, decision.priority, row.id, orchestrated=not legacy)
        elif decision.action == Action.HOLD:
            self._queued.add(event.event_id)
            self._count(now, "held")
        elif decision.action == Action.AGGREGATE and decision.aggregated_into is not None:
            self._records[decision.aggregated_into].children.append(event.event_id)
            self._count(now, "aggregated")
        elif decision.action == Action.SUPPRESS:
            self._count(now, "suppressed")
            self._count(now, f"suppressed_{decision.reason}")
        elif decision.action == Action.EXPIRE:
            self._count(now, "expired")
        for absorbed in decision.absorbs:
            self._update(absorbed, status=RowStatus.AGGREGATED)
            self._queued.discard(absorbed)
            self._records[event.event_id].children.append(absorbed)
            self._count(now, "aggregated")

    def _recent(self, item: Classified, now: datetime) -> tuple[Row, ...]:
        """The rows of the last 24 h that ``decide`` reads for ``item``, newest first."""
        cutoff = now - RECENT_WINDOW
        ids = set(self._queued)
        ids.update(self._keyed(self._by_dedupe, item.dedupe_key, cutoff))
        if item.group_key is not None:
            ids.update(self._keyed(self._by_group, item.group_key, cutoff))
        ids.update(self._p1_rows[bisect_right(self._p1_sends, now - _BUDGET_WINDOW) :])
        records = [self._records[row_id] for row_id in ids]
        records = [record for record in records if record.row.requested_at >= cutoff]
        records.sort(key=lambda record: (record.row.requested_at, record.seq), reverse=True)
        return tuple(record.row for record in records)

    def _keyed(self, index: dict[str, deque[uuid.UUID]], key: str, cutoff: datetime) -> deque[uuid.UUID]:
        rows = index.get(key, deque())
        while rows and self._records[rows[0]].row.requested_at < cutoff:
            rows.popleft()
        return rows

    # --- release loop

    def run_until(self, limit: datetime) -> None:
        while self._queued:
            due_at = min(self._records[row_id].row.deliver_after or limit for row_id in self._queued)
            start = due_at if self._cursor is None else max(due_at, self._cursor)
            tick = _EPOCH + -(-(start - _EPOCH) // self._step) * self._step
            if tick > limit:
                return
            self._release(tick)
            self._cursor = tick + self._step

    def _release(self, now: datetime) -> None:
        due = sorted(
            (
                self._held(row_id)
                for row_id in self._queued
                if (self._records[row_id].row.deliver_after or now) <= now
            ),
            key=lambda item: (item.requested_at, str(item.id)),
        )
        if not due:
            return
        sent = len(self._p1_sends) - bisect_right(self._p1_sends, now - _BUDGET_WINDOW)
        for plan in plan_release(due, now=now, sent_p1_last_hour=sent, config=self._config):
            self._apply(plan, now)

    def _held(self, row_id: uuid.UUID) -> HeldItem:
        record = self._records[row_id]
        row = record.row
        children = [self._records[child].data for child in record.children]
        return HeldItem(
            id=row.id,
            kind=record.kind,
            priority=Priority(row.priority or Priority.P2),
            reason=row.suppressed_reason or "",
            requested_at=row.requested_at,
            expires_at=record.expires_at,
            group_key=row.group_key,
            level_rank=row.level_rank,
            data=merge_member_data([record.data, *children]),
        )

    def _apply(self, plan: ReleasePlan, now: datetime) -> None:
        if plan.members:
            if plan.composite:
                members = ",".join(str(member) for member in plan.members)
                composite_id = uuid.uuid5(REPLAY_NAMESPACE, f"{plan.kind.value}:{now.isoformat()}:{members}")
                row = Row(
                    id=composite_id,
                    kind=plan.kind.value,
                    priority=plan.priority,
                    status=RowStatus.SENT,
                    suppressed_reason=None,
                    dedupe_key=f"event:{composite_id}",
                    group_key=None,
                    span=None,
                    level_rank=None,
                    requested_at=now,
                    sent_at=now,
                    deliver_after=None,
                    legacy=False,
                )
                self._add(row, kind=plan.kind, expires_at=None, data=plan.data)
                self._count(now, plan.kind.value)
                items = "digest_items" if plan.kind == NotificationKind.DIGEST else "catchup_items"
                for member in plan.members:
                    self._deliver(member, now, status=RowStatus.AGGREGATED)
                    self._count(now, items)
                sent_row = composite_id
            else:
                sent_row, *others = plan.members
                self._deliver(sent_row, now, status=RowStatus.SENT)
                for other in others:
                    self._deliver(other, now, status=RowStatus.AGGREGATED)
                    self._count(now, "aggregated")
            self._push(now, plan.priority, sent_row, orchestrated=True)
        for expired in plan.expired:
            self._update(expired, status=RowStatus.EXPIRED)
            self._queued.discard(expired)
            self._count(now, "expired")

    def _deliver(self, row_id: uuid.UUID, now: datetime, *, status: RowStatus) -> None:
        """Mark a row sent (or aggregated into a sent message) and every row merged into it delivered."""
        self._update(row_id, status=status, sent_at=now)
        self._queued.discard(row_id)
        pending = list(self._records[row_id].children)
        while pending:
            child = self._records[pending.pop()]
            if child.row.status == RowStatus.AGGREGATED and child.row.sent_at is None:
                child.row = replace(child.row, sent_at=now)
                pending.extend(child.children)

    # --- bookkeeping

    def _add(
        self, row: Row, *, kind: NotificationKind, expires_at: datetime | None, data: Mapping[str, Any]
    ) -> None:
        self._records[row.id] = _Record(
            row=row, kind=kind, expires_at=expires_at, data=data, seq=len(self._records)
        )
        if row.dedupe_key is not None:
            self._by_dedupe.setdefault(row.dedupe_key, deque()).append(row.id)
        if row.group_key is not None:
            self._by_group.setdefault(row.group_key, deque()).append(row.id)

    def _update(self, row_id: uuid.UUID, *, status: RowStatus, sent_at: datetime | None = None) -> None:
        record = self._records[row_id]
        record.row = replace(record.row, status=status, sent_at=sent_at or record.row.sent_at)

    def _push(
        self, now: datetime, priority: Priority | None, row_id: uuid.UUID, *, orchestrated: bool
    ) -> None:
        """Count one Telegram message; ``row_id`` is the row that was sent."""
        self._count(now, "push_total")
        self._count(now, "push_reply" if priority is None else f"push_{priority}")
        if orchestrated and priority == Priority.P1:
            local = now.astimezone(WIB)
            self._count(now, "orchestrated_p1")
            self._p1_hours[(local.date(), local.hour)] += 1
            self._p1_sends.append(now)
            self._p1_rows.append(row_id)

    def _count(self, moment: datetime, key: str) -> None:
        day = moment.astimezone(WIB).date()
        counts = self._per_day.setdefault(day, dict.fromkeys(COUNTERS, 0))
        counts[key] = counts.get(key, 0) + 1


# --- row parsing -----------------------------------------------------------------------------------------


def _event_order(event: ReplayEvent) -> tuple[datetime, str]:
    return (event.at, str(event.event_id))


def _confirmed(row: Mapping[str, Any]) -> bool:
    status = str(row.get("status"))
    if status in ("SENT", "SHADOW"):
        return True
    reason = str(row.get("suppression_reason") or "")
    return status == "SUPPRESSED" and reason.startswith(_GATE_ONLY_REASONS)


def _moment(value: Any, name: str) -> datetime:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        moment = datetime.fromisoformat(value)
    else:
        raise ValueError(f"{name}: expected a datetime or an ISO 8601 string, got {value!r}")
    require_aware(moment, name)
    return moment


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}

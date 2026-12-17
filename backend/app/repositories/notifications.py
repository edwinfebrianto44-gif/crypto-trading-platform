"""Notification history persistence, and the orchestrator's held queue (migration 0014)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.models import Notification
from app.notifier.messages import NotificationKind, Priority
from app.orchestrator.decide import BUDGET_WINDOW, Action, Decision, Reason
from app.orchestrator.policy import POLICIES
from app.orchestrator.state import OrchestratorState, Row, RowStatus

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.orchestrator.state import Classified

_MAX_ERROR_LENGTH = 1000
# Rows older than this never matter for a decision: the longest dedupe window is 24 h.
STATE_LOOKBACK: Final = timedelta(hours=24)
# pg_advisory_xact_lock key shared by decisions and release plans, so a queued row is never taken by the
# release loop while a new request is being aggregated into it.
ORCHESTRATOR_LOCK_KEY: Final = 0x4D34_4F52  # "M4OR"
_ORCHESTRATED_KINDS: Final = tuple(kind.value for kind, policy in POLICIES.items() if not policy.legacy)
_STATUS_FOR_ACTION: Final = {
    Action.SEND: RowStatus.PENDING,
    Action.HOLD: RowStatus.QUEUED,
    Action.AGGREGATE: RowStatus.AGGREGATED,
    Action.SUPPRESS: RowStatus.SUPPRESSED,
    Action.EXPIRE: RowStatus.EXPIRED,
}


@dataclass(frozen=True, slots=True)
class NotificationRecord:
    id: uuid.UUID
    status: str
    attempts: int


@dataclass(frozen=True, slots=True)
class ClaimedRow:
    """The row of an outbox message after ``claim_classified``; ``created`` is False on redelivery."""

    id: uuid.UUID
    status: str
    attempts: int
    created: bool
    text: str
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class HeldRow:
    """A due ``queued`` row with the data of the rows aggregated into it (oldest first)."""

    id: uuid.UUID
    kind: str
    priority: str | None
    reason: str | None
    requested_at: datetime
    expires_at: datetime | None
    group_key: str | None
    level_rank: int | None
    data: dict[str, Any]
    member_data: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class OutgoingRow:
    """A row the release loop has to send (status ``pending``)."""

    id: uuid.UUID
    kind: str
    text: str
    silent: bool
    buttons: list[Any]
    reply_to_message_id: int | None
    expires_at: datetime | None
    attempts: int


async def claim_notification(
    session: AsyncSession,
    *,
    outbox_event_id: uuid.UUID,
    producer: str,
    kind: str,
    severity: str,
    chat_id: int,
    text: str,
    requested_at: datetime,
) -> NotificationRecord:
    """Insert the pending row for an outbox message, or return the existing row on redelivery."""
    inserted = (
        await session.execute(
            insert(Notification)
            .values(
                outbox_event_id=outbox_event_id,
                producer=producer,
                kind=kind,
                severity=severity,
                chat_id=chat_id,
                text=text,
                status="pending",
                requested_at=requested_at,
            )
            .on_conflict_do_nothing(index_elements=[Notification.outbox_event_id])
            .returning(Notification.id, Notification.status, Notification.attempts)
        )
    ).one_or_none()
    if inserted is None:
        inserted = (
            await session.execute(
                select(Notification.id, Notification.status, Notification.attempts).where(
                    Notification.outbox_event_id == outbox_event_id
                )
            )
        ).one()
    return NotificationRecord(id=inserted.id, status=inserted.status, attempts=inserted.attempts)


async def start_attempt(session: AsyncSession, notification_id: uuid.UUID) -> int:
    """Count one delivery cycle and return the new total."""
    return (
        await session.execute(
            update(Notification)
            .where(Notification.id == notification_id)
            .values(attempts=Notification.attempts + 1)
            .returning(Notification.attempts)
        )
    ).scalar_one()


async def mark_sent(
    session: AsyncSession, notification_id: uuid.UUID, telegram_message_id: int, *, at: datetime | None = None
) -> None:
    """``at``: the sending clock's time (orchestrated rows are compared with it); default database time."""
    await session.execute(
        update(Notification)
        .where(Notification.id == notification_id)
        .values(
            status="sent",
            telegram_message_id=telegram_message_id,
            sent_at=func.now() if at is None else at,
            error=None,
        )
    )


async def mark_unsent(session: AsyncSession, notification_id: uuid.UUID, *, status: str, error: str) -> None:
    """Record a failed attempt. ``status`` is "pending" (will retry), "failed" or "expired" (final)."""
    await session.execute(
        update(Notification)
        .where(Notification.id == notification_id)
        .values(status=status, error=error[:_MAX_ERROR_LENGTH])
    )


async def count_by_status_since(session: AsyncSession, since: datetime) -> dict[str, int]:
    rows = (
        await session.execute(
            select(Notification.status, func.count())
            .where(Notification.requested_at >= since)
            .group_by(Notification.status)
        )
    ).all()
    return {status: int(count) for status, count in rows}


# --- orchestrator (M4) -----------------------------------------------------------------------------------


async def lock_orchestrator(session: AsyncSession) -> None:
    """Serialise decisions and release plans until the end of the current transaction."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ORCHESTRATOR_LOCK_KEY})


async def claim_classified(
    session: AsyncSession,
    *,
    item: Classified,
    producer: str,
    severity: str,
    chat_id: int,
    text: str,
    template: str,
    template_version: int,
    data: Mapping[str, Any],
    buttons: Sequence[Any],
    reply_to_message_id: int | None,
) -> ClaimedRow:
    """Insert the ``pending`` row of a classified request, or return the existing row on redelivery.

    The decision is applied afterwards (``apply_decision``) in the same transaction, so a row exists only
    together with its decision."""
    columns = (
        Notification.id,
        Notification.status,
        Notification.attempts,
        Notification.text,
        Notification.expires_at,
    )
    span_start, span_end = item.span if item.span is not None else (None, None)
    inserted = (
        await session.execute(
            insert(Notification)
            .values(
                outbox_event_id=item.event_id,
                producer=producer,
                kind=item.kind.value,
                severity=severity,
                chat_id=chat_id,
                text=text,
                status=RowStatus.PENDING.value,
                requested_at=item.requested_at,
                priority=None if item.priority is None else item.priority.value,
                category=item.category.value,
                dedupe_key=item.dedupe_key,
                group_key=item.group_key,
                span_start=span_start,
                span_end=span_end,
                level_rank=item.level_rank,
                expires_at=item.expires_at,
                template=template,
                template_version=template_version,
                data=dict(data),
                buttons=list(buttons),
                silent=item.silent,
                reply_to_message_id=reply_to_message_id,
            )
            .on_conflict_do_nothing(index_elements=[Notification.outbox_event_id])
            .returning(*columns)
        )
    ).one_or_none()
    created = inserted is not None
    if inserted is None:
        inserted = (
            await session.execute(select(*columns).where(Notification.outbox_event_id == item.event_id))
        ).one()
    return ClaimedRow(
        id=inserted.id,
        status=inserted.status,
        attempts=inserted.attempts,
        created=created,
        text=inserted.text,
        expires_at=inserted.expires_at,
    )


def _is_legacy(kind: str) -> bool:
    try:
        return POLICIES[NotificationKind(kind)].legacy
    except (KeyError, ValueError):
        return True


async def load_state(
    session: AsyncSession, item: Classified, *, now: datetime, holdings: frozenset[str]
) -> OrchestratorState:
    """Rows of the last 24 h sharing the item's dedupe or group key, plus the rows that count against the
    P1 budget (orchestrated P1 sent within the last hour, P1 still settling); newest first, without the
    item's own row."""
    budget = and_(
        Notification.priority == Priority.P1.value,
        Notification.kind.in_(_ORCHESTRATED_KINDS),
        or_(
            and_(Notification.status == RowStatus.SENT.value, Notification.sent_at >= now - BUDGET_WINDOW),
            and_(
                Notification.status == RowStatus.QUEUED.value,
                Notification.suppressed_reason == Reason.SETTLE.value,
            ),
        ),
    )
    related = [Notification.dedupe_key == item.dedupe_key, budget]
    if item.group_key is not None:
        related.append(Notification.group_key == item.group_key)
    query = (
        select(Notification)
        .where(
            Notification.outbox_event_id != item.event_id,
            Notification.requested_at >= now - STATE_LOOKBACK,
            or_(*related),
        )
        .order_by(Notification.requested_at.desc())
    )
    rows = (await session.execute(query)).scalars().all()
    return OrchestratorState(recent=tuple(_row(row) for row in rows), holdings=holdings)


def _row(row: Notification) -> Row:
    span = None
    if row.span_start is not None and row.span_end is not None:
        span = (row.span_start, row.span_end)
    return Row(
        id=row.id,
        kind=row.kind,
        priority=None if row.priority is None else Priority(row.priority),
        status=row.status,
        suppressed_reason=row.suppressed_reason,
        dedupe_key=row.dedupe_key,
        group_key=row.group_key,
        span=span,
        level_rank=row.level_rank,
        requested_at=row.requested_at,
        sent_at=row.sent_at,
        deliver_after=row.deliver_after,
        legacy=_is_legacy(row.kind),
    )


async def member_data(session: AsyncSession, ids: Iterable[uuid.UUID]) -> list[dict[str, Any]]:
    """Data of ``ids`` (oldest first), each followed by the data of the rows aggregated into it."""
    wanted = list(ids)
    if not wanted:
        return []
    rows = (
        await session.execute(
            select(Notification.id, Notification.aggregated_into, Notification.data)
            .where(or_(Notification.id.in_(wanted), Notification.aggregated_into.in_(wanted)))
            .order_by(Notification.requested_at, Notification.id)
        )
    ).all()
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.id in wanted:
            out.append(dict(row.data))
            out.extend(dict(m.data) for m in rows if m.aggregated_into == row.id and m.id not in wanted)
    return out


async def apply_decision(
    session: AsyncSession,
    notification_id: uuid.UUID,
    decision: Decision,
    *,
    data: Mapping[str, Any] | None = None,
    text: str | None = None,
) -> str:
    """Store ``decision`` on the claimed row; returns the new status (``pending`` = send now)."""
    status = _STATUS_FOR_ACTION[decision.action]
    values: dict[str, Any] = {
        "status": status.value,
        "priority": None if decision.priority is None else decision.priority.value,
        "expires_at": decision.expires_at,
        "suppressed_reason": None if decision.reason is None else str(decision.reason),
        "deliver_after": decision.deliver_after,
        "aggregated_into": decision.aggregated_into,
    }
    if decision.action == Action.EXPIRE:
        values["error"] = "expired before delivery"
    if data is not None:
        values["data"] = dict(data)
    if text is not None:
        values["text"] = text
    await session.execute(update(Notification).where(Notification.id == notification_id).values(**values))
    if decision.absorbs:
        await mark_members(session, decision.absorbs, into=notification_id)
    return status.value


async def mark_members(session: AsyncSession, ids: Iterable[uuid.UUID], *, into: uuid.UUID) -> None:
    """Aggregate ``ids`` into ``into``. Rows already aggregated into one of them move to ``into`` as well,
    so a message's members are always one level deep."""
    members = [member for member in ids if member != into]
    if not members:
        return
    await session.execute(
        update(Notification)
        .where(Notification.id.in_(members))
        .values(status=RowStatus.AGGREGATED.value, aggregated_into=into, deliver_after=None)
    )
    await session.execute(
        update(Notification).where(Notification.aggregated_into.in_(members)).values(aggregated_into=into)
    )


async def mark_members_delivered(session: AsyncSession, notification_id: uuid.UUID, *, at: datetime) -> None:
    """Rows aggregated into a sent message reached the user inside it (``state.Row.delivered``)."""
    await session.execute(
        update(Notification)
        .where(
            Notification.aggregated_into == notification_id,
            Notification.status == RowStatus.AGGREGATED.value,
            Notification.sent_at.is_(None),
        )
        .values(sent_at=at)
    )


async def mark_expired(session: AsyncSession, ids: Iterable[uuid.UUID], *, error: str) -> None:
    wanted = list(ids)
    if wanted:
        await session.execute(
            update(Notification)
            .where(Notification.id.in_(wanted))
            .values(status=RowStatus.EXPIRED.value, error=error[:_MAX_ERROR_LENGTH])
        )


async def due_held(session: AsyncSession, *, now: datetime) -> list[HeldRow]:
    """``queued`` rows with ``deliver_after <= now``, locked for this transaction, oldest first."""
    rows = (
        (
            await session.execute(
                select(Notification)
                .where(Notification.status == RowStatus.QUEUED.value, Notification.deliver_after <= now)
                .order_by(Notification.requested_at, Notification.id)
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    ids = [row.id for row in rows]
    members = (
        await session.execute(
            select(Notification.aggregated_into, Notification.data)
            .where(Notification.aggregated_into.in_(ids), Notification.status == RowStatus.AGGREGATED.value)
            .order_by(Notification.requested_at, Notification.id)
        )
    ).all()
    by_parent: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for parent, data in members:
        by_parent.setdefault(parent, []).append(dict(data))
    return [
        HeldRow(
            id=row.id,
            kind=row.kind,
            priority=row.priority,
            reason=row.suppressed_reason,
            requested_at=row.requested_at,
            expires_at=row.expires_at,
            group_key=row.group_key,
            level_rank=row.level_rank,
            data=dict(row.data),
            member_data=tuple(by_parent.get(row.id, [])),
        )
        for row in rows
    ]


async def sent_p1_last_hour(session: AsyncSession, *, now: datetime) -> int:
    """Orchestrated P1 messages (catch-ups included, direct system P1 not) sent in the hour before ``now``."""
    return (
        await session.execute(
            select(func.count()).where(
                Notification.status == RowStatus.SENT.value,
                Notification.priority == Priority.P1.value,
                Notification.kind.in_(_ORCHESTRATED_KINDS),
                Notification.sent_at >= now - BUDGET_WINDOW,
            )
        )
    ).scalar_one()


async def insert_composite(
    session: AsyncSession,
    *,
    outbox_event_id: uuid.UUID,
    kind: NotificationKind,
    priority: Priority,
    chat_id: int,
    text: str,
    data: Mapping[str, Any],
    silent: bool,
    template: str,
    template_version: int,
    now: datetime,
    producer: str,
) -> uuid.UUID:
    """A ``digest`` or ``p1_catchup`` row built by the release loop, ``pending`` until sent."""
    return (
        await session.execute(
            insert(Notification)
            .values(
                outbox_event_id=outbox_event_id,
                producer=producer,
                kind=kind.value,
                severity="INFO",
                chat_id=chat_id,
                text=text,
                status=RowStatus.PENDING.value,
                requested_at=now,
                priority=priority.value,
                category="analysis",
                dedupe_key=f"event:{outbox_event_id}",
                template=template,
                template_version=template_version,
                data=dict(data),
                silent=silent,
                deliver_after=now,
            )
            .returning(Notification.id)
        )
    ).scalar_one()


async def release_leader(
    session: AsyncSession, notification_id: uuid.UUID, *, text: str, data: Mapping[str, Any]
) -> None:
    """A queued row that is sent itself (group leader): ``pending`` with the merged data and text."""
    await session.execute(
        update(Notification)
        .where(Notification.id == notification_id)
        .values(status=RowStatus.PENDING.value, text=text, data=dict(data))
    )


async def released_unsent(session: AsyncSession) -> list[OutgoingRow]:
    """Rows released by the release loop and not sent yet (crash or Telegram failure), oldest first.

    Only the release loop sets ``deliver_after`` on a ``pending`` row; requests delivered at once keep it
    NULL and are retried by the outbox stream instead."""
    rows = (
        (
            await session.execute(
                select(Notification)
                .where(Notification.status == RowStatus.PENDING.value)
                .where(Notification.deliver_after.is_not(None))
                .order_by(Notification.deliver_after, Notification.requested_at, Notification.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        OutgoingRow(
            id=row.id,
            kind=row.kind,
            text=row.text,
            silent=row.silent,
            buttons=list(row.buttons),
            reply_to_message_id=row.reply_to_message_id,
            expires_at=row.expires_at,
            attempts=row.attempts,
        )
        for row in rows
    ]

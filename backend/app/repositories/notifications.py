"""Notification history persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models import Notification

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

_MAX_ERROR_LENGTH = 1000


@dataclass(frozen=True, slots=True)
class NotificationRecord:
    id: uuid.UUID
    status: str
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


async def mark_sent(session: AsyncSession, notification_id: uuid.UUID, telegram_message_id: int) -> None:
    await session.execute(
        update(Notification)
        .where(Notification.id == notification_id)
        .values(status="sent", telegram_message_id=telegram_message_id, sent_at=func.now(), error=None)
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

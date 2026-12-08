"""System event and job-run persistence."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from app.models import JobRun, system_events
from app.models.system import EVENT_LEVELS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.events import EventEnvelope


def event_level(envelope: EventEnvelope) -> str:
    level = str(envelope.payload.get("level", "INFO")).upper()
    return level if level in EVENT_LEVELS else "INFO"


async def insert_system_event(session: AsyncSession, envelope: EventEnvelope) -> bool:
    """Store an event once. Returns False when the event was already stored (redelivery)."""
    stmt = (
        insert(system_events)
        .values(
            ts=envelope.produced_at,
            event_id=envelope.event_id,
            service=envelope.producer,
            level=event_level(envelope),
            event=envelope.type,
            details=envelope.payload,
        )
        .on_conflict_do_nothing(index_elements=["event_id", "ts"])
        .returning(system_events.c.event_id)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def start_job_run(
    session: AsyncSession, *, service: str, job: str, details: dict[str, Any]
) -> uuid.UUID:
    stmt = (
        insert(JobRun)
        .values(service=service, job=job, status="running", details=details)
        .returning(JobRun.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def finish_job_run(
    session: AsyncSession, job_run_id: uuid.UUID, *, succeeded: bool, details: dict[str, Any]
) -> None:
    await session.execute(
        update(JobRun)
        .where(JobRun.id == job_run_id)
        .values(status="succeeded" if succeeded else "failed", finished_at=func.now(), details=details)
    )

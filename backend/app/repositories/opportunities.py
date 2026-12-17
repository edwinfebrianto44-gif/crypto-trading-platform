"""``opportunities`` rows (M8, SPEC §B.7 "Scanner"): insert once per signal, read open ones, close them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models import Opportunity, signal_outcomes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

OPEN = "open"
CLOSED_STATUSES = ("expired", "invalidated", "reached_level")


async def insert_opportunity(session: AsyncSession, values: dict[str, Any]) -> uuid.UUID | None:
    """Insert one row; None when the signal already has one (``uq_opportunities_signal``)."""
    stmt = (
        insert(Opportunity)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_opportunities_signal")
        .returning(Opportunity.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def open_opportunities(
    session: AsyncSession, *, market_id: int | None = None, timeframe: str | None = None, lock: bool = False
) -> list[Opportunity]:
    """Open rows, oldest expiry first (``ix_opportunities_status_expires_at``)."""
    stmt = select(Opportunity).where(Opportunity.status == OPEN)
    if market_id is not None:
        stmt = stmt.where(Opportunity.market_id == market_id)
    if timeframe is not None:
        stmt = stmt.where(Opportunity.timeframe == timeframe)
    stmt = stmt.order_by(Opportunity.expires_at, Opportunity.id)
    if lock:
        stmt = stmt.with_for_update(skip_locked=True)
    return list((await session.execute(stmt)).scalars())


async def close_opportunity(
    session: AsyncSession,
    opportunity_id: uuid.UUID,
    *,
    status: str,
    closed_at: datetime,
    evidence: dict[str, Any],
) -> bool:
    """Move an open row to ``status``; False when it was not open any more."""
    if status not in CLOSED_STATUSES:
        raise ValueError(f"status must be one of {', '.join(CLOSED_STATUSES)}")
    result = await session.execute(
        update(Opportunity)
        .where(Opportunity.id == opportunity_id, Opportunity.status == OPEN)
        .values(status=status, closed_at=closed_at, evidence=evidence)
    )
    return bool(getattr(result, "rowcount", 0))


async def live_net_returns(
    session: AsyncSession,
    *,
    name: str,
    timeframe: str,
    detector_version: int,
    cost_model: str = "ajaib_assumed_v1",
) -> list[float]:
    """Net returns of the live outcomes of a setup (``signal_outcomes``) at its shortest stored horizon, for
    ``app.research.outcomes.degraded``."""
    conditions = (
        signal_outcomes.c.name == name,
        signal_outcomes.c.timeframe == timeframe,
        signal_outcomes.c.detector_version == detector_version,
        signal_outcomes.c.cost_model == cost_model,
    )
    horizon = await session.scalar(select(func.min(signal_outcomes.c.horizon)).where(*conditions))
    if horizon is None:
        return []
    rows = await session.execute(
        select(signal_outcomes.c.ret_net).where(*conditions, signal_outcomes.c.horizon == horizon)
    )
    return [float(value) for value in rows.scalars()]


async def recent_opportunities(session: AsyncSession, *, since: datetime) -> list[Opportunity]:
    stmt = select(Opportunity).where(Opportunity.created_at >= since).order_by(Opportunity.created_at)
    return list((await session.execute(stmt)).scalars())

"""Database access for paper trading. Inserts are idempotent (unique keys, ON CONFLICT DO NOTHING), so a
restart in the middle of a step never doubles a decision, a fill or a mark."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import Text, cast, func, select
from sqlalchemy.dialects.postgresql import insert

from app.models import PaperAccount, PaperDecision, PaperEquity, PaperEvent, PaperFill, PaperRun
from app.paper.accounts import Fill

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

ACTIVE = ("frozen", "running")


async def active_run(session: AsyncSession, *, kind: str = "forward") -> PaperRun | None:
    query = (
        select(PaperRun)
        .where(PaperRun.kind == kind, PaperRun.status.in_(ACTIVE))
        .order_by(PaperRun.created_at.desc())
        .limit(1)
    )
    return (await session.execute(query)).scalar_one_or_none()


async def run_by_code(session: AsyncSession, code: str) -> PaperRun | None:
    return (await session.execute(select(PaperRun).where(PaperRun.code == code))).scalar_one_or_none()


async def latest_run(session: AsyncSession, *, kind: str = "forward") -> PaperRun | None:
    query = select(PaperRun).where(PaperRun.kind == kind).order_by(PaperRun.created_at.desc()).limit(1)
    return (await session.execute(query)).scalar_one_or_none()


async def accounts(session: AsyncSession, run_id: uuid.UUID) -> list[PaperAccount]:
    query = (
        select(PaperAccount)
        .where(PaperAccount.run_id == run_id)
        .order_by(PaperAccount.created_at, PaperAccount.code)
    )
    return list((await session.execute(query)).scalars())


async def add_event(
    session: AsyncSession,
    run_id: uuid.UUID,
    kind: str,
    *,
    at: datetime,
    details: dict[str, Any] | None = None,
    approved_by: str | None = None,
) -> PaperEvent:
    event = PaperEvent(run_id=run_id, kind=kind, at=at, details=details or {}, approved_by=approved_by)
    session.add(event)
    await session.flush()
    return event


async def events(session: AsyncSession, run_id: uuid.UUID, *, kind: str | None = None) -> list[PaperEvent]:
    query = select(PaperEvent).where(PaperEvent.run_id == run_id)
    if kind is not None:
        query = query.where(PaperEvent.kind == kind)
    return list((await session.execute(query.order_by(PaperEvent.at, PaperEvent.id))).scalars())


async def last_decision_time(session: AsyncSession, account_id: uuid.UUID, asset: str) -> datetime | None:
    value: datetime | None = (
        await session.execute(
            select(func.max(PaperDecision.decision_time)).where(
                PaperDecision.account_id == account_id, PaperDecision.asset == asset
            )
        )
    ).scalar_one()
    return value


async def insert_decision(session: AsyncSession, **values: Any) -> bool:
    """False when this (account, asset, decision time) was decided before."""
    stmt = (
        insert(PaperDecision)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_paper_decisions_account_id_asset_decision_time")
    )
    result = await session.execute(stmt)
    return bool(getattr(result, "rowcount", 0))


async def pending_fills(session: AsyncSession, run_id: uuid.UUID) -> list[PaperDecision]:
    """Enter/exit decisions without a fill and without a cancellation, oldest first."""
    filled = select(PaperFill.decision_id).where(PaperFill.run_id == run_id)
    decision_id = PaperEvent.details["decision_id"].astext
    cancelled = select(decision_id).where(
        PaperEvent.run_id == run_id, PaperEvent.kind == "fill_cancelled", decision_id.is_not(None)
    )
    query = (
        select(PaperDecision)
        .where(
            PaperDecision.run_id == run_id,
            PaperDecision.action.in_(("enter", "exit")),
            PaperDecision.id.not_in(filled),
            cast(PaperDecision.id, Text).not_in(cancelled),
        )
        .order_by(PaperDecision.decision_time, PaperDecision.asset)
    )
    return list((await session.execute(query)).scalars())


async def has_pending_fill(
    session: AsyncSession, run_id: uuid.UUID, account_id: uuid.UUID, asset: str
) -> bool:
    return any(d.account_id == account_id and d.asset == asset for d in await pending_fills(session, run_id))


async def fills(
    session: AsyncSession, account_id: uuid.UUID, *, asset: str | None = None, before: datetime | None = None
) -> list[PaperFill]:
    query = select(PaperFill).where(PaperFill.account_id == account_id)
    if asset is not None:
        query = query.where(PaperFill.asset == asset)
    if before is not None:
        query = query.where(PaperFill.fill_time < before)
    return list((await session.execute(query.order_by(PaperFill.fill_time, PaperFill.created_at))).scalars())


async def run_fills(session: AsyncSession, run_id: uuid.UUID) -> list[PaperFill]:
    query = (
        select(PaperFill)
        .where(PaperFill.run_id == run_id)
        .order_by(PaperFill.fill_time, PaperFill.created_at)
    )
    return list((await session.execute(query)).scalars())


async def decision_times_of(session: AsyncSession, rows: list[PaperFill]) -> dict[uuid.UUID, datetime]:
    """Decision time of each fill's decision (the 24-hour rules count from decisions)."""
    ids = [r.decision_id for r in rows]
    if not ids:
        return {}
    query = select(PaperDecision.id, PaperDecision.decision_time).where(PaperDecision.id.in_(ids))
    return {r.id: r.decision_time for r in (await session.execute(query)).all()}


def as_fill(row: PaperFill) -> Fill:
    return Fill(
        side=row.side,
        quantity=row.quantity,
        mid_price_idr=row.mid_price_idr,
        fill_price_idr=row.fill_price_idr,
        gross_idr=row.gross_idr,
        fee_idr=row.fee_idr,
        tax_idr=row.tax_idr,
        slippage_idr=row.slippage_idr,
        cash_idr=row.cash_idr,
    )


async def last_equity_time(session: AsyncSession, account_id: uuid.UUID) -> datetime | None:
    value: datetime | None = (
        await session.execute(select(func.max(PaperEquity.ts)).where(PaperEquity.account_id == account_id))
    ).scalar_one()
    return value


async def insert_equity(session: AsyncSession, **values: Any) -> bool:
    stmt = insert(PaperEquity).values(**values).on_conflict_do_nothing(index_elements=["account_id", "ts"])
    result = await session.execute(stmt)
    return bool(getattr(result, "rowcount", 0))


async def equity(session: AsyncSession, account_id: uuid.UUID) -> list[PaperEquity]:
    query = select(PaperEquity).where(PaperEquity.account_id == account_id).order_by(PaperEquity.ts)
    return list((await session.execute(query)).scalars())


async def decisions(
    session: AsyncSession,
    run_id: uuid.UUID,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    account_id: uuid.UUID | None = None,
) -> list[PaperDecision]:
    query = select(PaperDecision).where(PaperDecision.run_id == run_id)
    if since is not None:
        query = query.where(PaperDecision.decision_time >= since)
    if until is not None:
        query = query.where(PaperDecision.decision_time < until)
    if account_id is not None:
        query = query.where(PaperDecision.account_id == account_id)
    return list(
        (await session.execute(query.order_by(PaperDecision.decision_time, PaperDecision.asset))).scalars()
    )


def sleeve_cash(account: PaperAccount, asset: str) -> Decimal:
    return Decimal(str(account.sleeves[asset]))

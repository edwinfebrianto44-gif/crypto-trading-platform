"""Persistence of the Gemini call audit ``llm_calls`` (migration 0019, SPEC §B.8 M9).

One row per HTTP request plus one per call the budget refused; the daily budget is counted from it, so it
survives Redis restarts. Rows hold counts and status only, never prompt text or the key.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, insert, select

from app.llm.budget import NOT_COUNTED_STATUSES, utc_day_start
from app.models.llm import LLM_ERROR_MAX_CHARS, llm_calls

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.llm.schemas import LlmCallRecord


@dataclass(frozen=True, slots=True)
class UsageRow:
    """Calls of one UTC day, purpose and status."""

    day: date
    purpose: str
    status: str
    calls: int
    items: int
    prompt_tokens: int
    output_tokens: int


async def insert_call(session: AsyncSession, record: LlmCallRecord) -> int:
    """Store one call; returns its ``id`` (kept as ``news_items.llm_call_id``)."""
    error = record.error[:LLM_ERROR_MAX_CHARS] if record.error is not None else None
    call_id = await session.scalar(
        insert(llm_calls)
        .values(
            called_at=record.called_at,
            purpose=record.purpose,
            model=record.model,
            items=record.items,
            prompt_tokens=record.prompt_tokens,
            output_tokens=record.output_tokens,
            status=record.status,
            latency_ms=record.latency_ms,
            error=error,
        )
        .returning(llm_calls.c.id)
    )
    return int(call_id or 0)


async def count_today(session: AsyncSession, *, now: datetime) -> int:
    """Requests sent since 00:00 UTC of ``now``'s day (refused calls are not requests): ``LlmBudget``'s
    ``count_today``."""
    count = await session.scalar(
        select(func.count())
        .select_from(llm_calls)
        .where(
            llm_calls.c.called_at >= utc_day_start(now),
            llm_calls.c.status.not_in(sorted(NOT_COUNTED_STATUSES)),
        )
    )
    return int(count or 0)


async def usage(session: AsyncSession, *, now: datetime, days: int) -> list[UsageRow]:
    """Calls per UTC day, purpose and status for the last ``days`` UTC days (today included), oldest first."""
    since = utc_day_start(now) - timedelta(days=max(days, 1) - 1)
    day = func.date(func.timezone("UTC", llm_calls.c.called_at)).label("day")
    rows = (
        await session.execute(
            select(
                day,
                llm_calls.c.purpose,
                llm_calls.c.status,
                func.count().label("calls"),
                # c["items"]: c.items is the ColumnCollection method.
                func.coalesce(func.sum(llm_calls.c["items"]), 0).label("items"),
                func.coalesce(func.sum(llm_calls.c.prompt_tokens), 0).label("prompt_tokens"),
                func.coalesce(func.sum(llm_calls.c.output_tokens), 0).label("output_tokens"),
            )
            .where(llm_calls.c.called_at >= since)
            .group_by(day, llm_calls.c.purpose, llm_calls.c.status)
            .order_by(day, llm_calls.c.purpose, llm_calls.c.status)
        )
    ).all()
    return [
        UsageRow(
            day=r.day,
            purpose=r.purpose,
            status=r.status,
            calls=int(r.calls),
            items=int(r.items),
            prompt_tokens=int(r.prompt_tokens),
            output_tokens=int(r.output_tokens),
        )
        for r in rows
    ]

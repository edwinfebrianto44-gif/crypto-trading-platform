"""Queries for market alerts: candle windows for the detectors and alert rows for the gate."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.analysis.detectors import BASELINE_WEEKS, Bar, baseline_window_ms
from app.analysis.gate import LastPush
from app.market.timeframes import WEEK_MS
from app.models import Alert
from app.models.market import candles
from app.repositories.market import dt_to_ms, ms_to_dt

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.market.timeframes import Timeframe

PUSHED_STATUSES = ("SENT", "SHADOW")


def _bar(row: Any) -> Bar:
    return Bar(open_time=dt_to_ms(row.open_time), open=row.open, close=row.close, volume=row.volume)


async def recent_bars(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, until_ms: int, count: int
) -> list[Bar]:
    """The ``count`` newest candles with ``open_time <= until_ms``, oldest first."""
    rows = (
        await session.execute(
            select(candles.c.open_time, candles.c.open, candles.c.close, candles.c.volume)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time <= ms_to_dt(until_ms),
            )
            .order_by(candles.c.open_time.desc())
            .limit(count)
        )
    ).all()
    return [_bar(r) for r in reversed(rows)]


async def bar_at(
    session: AsyncSession, market_id: int, timeframe: Timeframe, open_time_ms: int
) -> Bar | None:
    row = (
        await session.execute(
            select(candles.c.open_time, candles.c.open, candles.c.close, candles.c.volume).where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time == ms_to_dt(open_time_ms),
            )
        )
    ).one_or_none()
    return _bar(row) if row is not None else None


async def volume_baseline(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, at_ms: int, weeks: int = BASELINE_WEEKS
) -> list[float]:
    """Volumes of earlier candles at the same time of week (+- the baseline window) over ``weeks`` weeks.

    The current week's neighbourhood is excluded, so the candle under test never sits in its own baseline.
    """
    window = baseline_window_ms(timeframe)
    # ``pos`` is how far before ``at`` each candle sits within the week; near 0 or near a full week means
    # the same time of week.
    stmt = text(
        """
        WITH c AS (
          SELECT volume,
                 mod((extract(epoch FROM (CAST(:at AS timestamptz) - open_time)) * 1000)::bigint,
                     CAST(:week AS bigint)) AS pos
          FROM candles
          WHERE market_id = :market_id AND timeframe = :timeframe
            AND open_time >= :start AND open_time < :end
        )
        SELECT volume FROM c WHERE pos <= CAST(:window AS bigint) OR pos >= CAST(:far AS bigint)
        """
    )
    rows = await session.execute(
        stmt,
        {
            "market_id": market_id,
            "timeframe": timeframe.value,
            "start": ms_to_dt(at_ms - weeks * WEEK_MS - window),
            "end": ms_to_dt(at_ms - window),
            "at": ms_to_dt(at_ms),
            "week": WEEK_MS,
            "window": window,
            "far": WEEK_MS - window,
        },
    )
    return [float(v) for (v,) in rows.all()]


async def insert_pending_alert(session: AsyncSession, **values: Any) -> uuid.UUID | None:
    """Insert a PENDING candidate. Returns None when this candle was already evaluated (redelivery)."""
    stmt = (
        insert(Alert)
        .values(status="PENDING", **values)
        .on_conflict_do_nothing(index_elements=["kind", "market_id", "timeframe", "candle_open_time"])
        .returning(Alert.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_alert(session: AsyncSession, alert_id: uuid.UUID) -> Alert:
    return (await session.execute(select(Alert).where(Alert.id == alert_id))).scalar_one()


async def pending_alerts(session: AsyncSession, market_id: int) -> list[Alert]:
    rows = await session.execute(
        select(Alert)
        .where(Alert.market_id == market_id, Alert.status == "PENDING")
        .order_by(Alert.candle_open_time)
        .with_for_update(skip_locked=True)
    )
    return list(rows.scalars().all())


async def last_push(session: AsyncSession, asset: str, kind: str) -> LastPush | None:
    """Latest alert of this asset and kind that passed the gate (sent, or held only by shadow mode)."""
    row = (
        await session.execute(
            select(Alert.severity, Alert.decided_at)
            .where(Alert.asset == asset, Alert.kind == kind, Alert.status.in_(PUSHED_STATUSES))
            .order_by(Alert.decided_at.desc())
            .limit(1)
        )
    ).one_or_none()
    if row is None or row.decided_at is None:
        return None
    return LastPush(severity=row.severity, decided_at=row.decided_at)


MessageKey = tuple[str, str, datetime]


async def sent_groups_since(session: AsyncSession, since: datetime) -> set[MessageKey]:
    """(kind, timeframe, candle) of alerts sent since ``since``; alerts sharing one form one message."""
    rows = (
        await session.execute(
            select(Alert.kind, Alert.timeframe, Alert.candle_open_time)
            .where(Alert.status == "SENT", Alert.decided_at >= since)
            .distinct()
        )
    ).all()
    return {(r.kind, r.timeframe, r.candle_open_time) for r in rows}


async def decide_alert(
    session: AsyncSession,
    alert_id: uuid.UUID,
    *,
    status: str,
    severity: str,
    reason: str | None,
    confirmation: dict[str, Any] | None,
    decided_at: datetime,
    notification_event_id: uuid.UUID | None,
) -> None:
    await session.execute(
        update(Alert)
        .where(Alert.id == alert_id, Alert.status == "PENDING")
        .values(
            status=status,
            severity=severity,
            suppression_reason=reason,
            confirmation=confirmation,
            decided_at=decided_at,
            notification_event_id=notification_event_id,
        )
    )


async def expire_pending(session: AsyncSession, *, now: datetime, grace_s: float) -> int:
    """Suppress candidates whose confirmation candle never arrived (for example during an outage)."""
    result = await session.execute(
        update(Alert)
        .where(Alert.status == "PENDING", Alert.confirm_by < now - timedelta(seconds=grace_s))
        .values(status="SUPPRESSED", suppression_reason="confirmation candle not received", decided_at=now)
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def unpublished_alerts(
    session: AsyncSession, *, decided_before: datetime, limit: int = 100
) -> list[Alert]:
    """Sent alerts not yet on the outbox, decided before ``decided_before``, oldest first."""
    rows = await session.execute(
        select(Alert)
        .where(Alert.status == "SENT", Alert.published_at.is_(None), Alert.decided_at <= decided_before)
        .order_by(Alert.decided_at, Alert.id)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def mark_published(session: AsyncSession, alert_id: uuid.UUID, *, at: datetime) -> None:
    await session.execute(update(Alert).where(Alert.id == alert_id).values(published_at=at))


async def alert_counts_since(session: AsyncSession, since: datetime) -> dict[str, int]:
    rows = (
        await session.execute(
            select(Alert.status, func.count()).where(Alert.created_at >= since).group_by(Alert.status)
        )
    ).all()
    return {status: int(count) for status, count in rows}

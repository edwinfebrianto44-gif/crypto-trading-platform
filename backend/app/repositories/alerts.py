"""Queries for market alerts: candle windows for the detectors and alert rows for the gate."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.analysis.detectors import BASELINE_WEEKS, Bar, baseline_window_ms
from app.analysis.gate import RATE_LIMIT_REASONS, LastPush
from app.market.crosscheck import MAX_CHECK_AGE_S
from app.market.timeframes import WEEK_MS, Timeframe
from app.models import Alert
from app.models.market import candles, price_checks
from app.repositories.market import dt_to_ms, ms_to_dt

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession

# LastPush is defined in the (pure) gate and returned by the queries below; import it from either module.
PUSHED_STATUSES = ("SENT", "SHADOW")
# Price checks stamped up to this long after the candle close still describe it (OKX polls every 30 s).
CHECK_GRACE_S = 60.0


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
            select(Alert.severity, Alert.decided_at, Alert.status, Alert.candle_open_time)
            .where(Alert.asset == asset, Alert.kind == kind, Alert.status.in_(PUSHED_STATUSES))
            .order_by(Alert.decided_at.desc())
            .limit(1)
        )
    ).one_or_none()
    if row is None or row.decided_at is None:
        return None
    return LastPush(
        severity=row.severity,
        decided_at=row.decided_at,
        status=row.status,
        candle_open_time=row.candle_open_time,
    )


async def covering_push(
    session: AsyncSession, *, asset: str, kind: str, direction: str, start: datetime, end: datetime
) -> LastPush | None:
    """Latest SENT or SHADOW alert of this asset, kind and direction whose candle lies inside
    ``[start, end]`` (R4): a lower-timeframe candle of the move a higher-timeframe candidate contains."""
    rows = (
        await session.execute(
            select(Alert.severity, Alert.decided_at, Alert.status, Alert.candle_open_time, Alert.timeframe)
            .where(
                Alert.asset == asset,
                Alert.kind == kind,
                Alert.direction == direction,
                Alert.status.in_(PUSHED_STATUSES),
                Alert.candle_open_time >= start,
                Alert.candle_open_time < end,
            )
            .order_by(Alert.decided_at.desc())
        )
    ).all()
    for row in rows:
        candle_end = row.candle_open_time + timedelta(milliseconds=Timeframe(row.timeframe).duration_ms)
        if candle_end <= end and row.decided_at is not None:
            return LastPush(
                severity=row.severity,
                decided_at=row.decided_at,
                status=row.status,
                candle_open_time=row.candle_open_time,
            )
    return None


# (kind, timeframe, candle open time): sent alerts sharing it are published as one message.
MessageKey = tuple[str, str, datetime]


async def sent_groups_since(session: AsyncSession, since: datetime) -> dict[MessageKey, bool]:
    """Keys of alerts sent since ``since``; the value is True once a member of the key was published (R1)."""
    rows = (
        await session.execute(
            select(
                Alert.kind,
                Alert.timeframe,
                Alert.candle_open_time,
                func.bool_or(Alert.published_at.is_not(None)).label("published"),
            )
            .where(Alert.status == "SENT", Alert.decided_at >= since)
            .group_by(Alert.kind, Alert.timeframe, Alert.candle_open_time)
        )
    ).all()
    return {(r.kind, r.timeframe, r.candle_open_time): bool(r.published) for r in rows}


async def sent_message_count(session: AsyncSession, *, since: datetime) -> int:
    """Messages carrying alerts sent since ``since``, for the hourly push budget (R1).

    A published alert counts by the event ID of its message (members of one message share it); an alert
    decided before gate version 2 by its key (its event ID was per alert then); unpublished alerts of a key
    become one more message.
    """
    stmt = text(
        """
        SELECT count(DISTINCT CASE
            WHEN published_at IS NULL
                THEN 'pending:' || kind || ':' || timeframe || ':' || candle_open_time::text
            WHEN confirmation ->> 'gate_version' IS NOT NULL
                THEN 'event:' || coalesce(notification_event_id::text, id::text)
            ELSE 'key:' || kind || ':' || timeframe || ':' || candle_open_time::text
        END)
        FROM alerts
        WHERE status = 'SENT' AND decided_at >= :since
        """
    )
    return int((await session.execute(stmt, {"since": since})).scalar_one())


async def price_checks_near(
    session: AsyncSession, market_id: int, *, at: datetime, grace_s: float = CHECK_GRACE_S
) -> dict[str, dict[str, Any]]:
    """Newest check per source stamped in ``[at - MAX_CHECK_AGE_S[source], at + grace_s]`` (R7).

    ``at`` is the candle close, so the cross-check describes the move being alerted on, not the market at
    decision time (up to an hour later for 15m and 1h candidates). Same shape as ``latest_price_checks``.
    """
    found: dict[str, dict[str, Any]] = {}
    for source, max_age_s in MAX_CHECK_AGE_S.items():
        row = (
            await session.execute(
                select(
                    price_checks.c.ts,
                    price_checks.c.deviation_bps,
                    price_checks.c.threshold_bps,
                    price_checks.c.divergent,
                )
                .where(
                    price_checks.c.market_id == market_id,
                    price_checks.c.source == source,
                    price_checks.c.ts >= at - timedelta(seconds=max_age_s),
                    price_checks.c.ts <= at + timedelta(seconds=grace_s),
                )
                .order_by(price_checks.c.ts.desc())
                .limit(1)
            )
        ).one_or_none()
        if row is not None:
            found[source] = {
                "ts": row.ts.isoformat(),
                "deviation_bps": row.deviation_bps,
                "threshold_bps": row.threshold_bps,
                "divergent": row.divergent,
            }
    return found


async def decide_alert(
    session: AsyncSession,
    alert_id: uuid.UUID,
    *,
    status: str,
    severity: str,
    reason: str | None,
    confirmation: dict[str, Any] | None,
    decided_at: datetime,
    notification_event_id: uuid.UUID | None = None,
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


async def unpublished_groups(
    session: AsyncSession, *, settled_before: datetime, limit: int = 100
) -> dict[MessageKey, list[Alert]]:
    """Every unpublished sent member of each key whose oldest unpublished member was decided at or before
    ``settled_before`` (R1); keys oldest first (at most ``limit``), members oldest first.

    The settle wait applies to the key, not to each alert, so members decided a few seconds after the first
    one go out in the same message instead of as their own.
    """
    keys = (
        select(Alert.kind, Alert.timeframe, Alert.candle_open_time)
        .where(Alert.status == "SENT", Alert.published_at.is_(None))
        .group_by(Alert.kind, Alert.timeframe, Alert.candle_open_time)
        .having(func.min(Alert.decided_at) <= settled_before)
        .order_by(func.min(Alert.decided_at))
        .limit(limit)
        .subquery()
    )
    rows = await session.execute(
        select(Alert)
        .join(
            keys,
            and_(
                Alert.kind == keys.c.kind,
                Alert.timeframe == keys.c.timeframe,
                Alert.candle_open_time == keys.c.candle_open_time,
            ),
        )
        .where(Alert.status == "SENT", Alert.published_at.is_(None))
        .order_by(Alert.decided_at, Alert.id)
    )
    groups: dict[MessageKey, list[Alert]] = {}
    for alert in rows.scalars().all():
        groups.setdefault((alert.kind, alert.timeframe, alert.candle_open_time), []).append(alert)
    return groups


async def assign_event_id(session: AsyncSession, alert_ids: Iterable[uuid.UUID], event_id: uuid.UUID) -> None:
    """Record the outbox event ID of the message that carries these alerts (R11)."""
    await session.execute(
        update(Alert)
        .where(Alert.id.in_(list(alert_ids)), Alert.published_at.is_(None))
        .values(notification_event_id=event_id)
    )


async def mark_published(
    session: AsyncSession,
    alert_ids: Iterable[uuid.UUID],
    *,
    at: datetime,
    event_id: uuid.UUID | None = None,
) -> None:
    """Set ``published_at``, and the outbox event ID when given, once the alerts' requests are published."""
    values: dict[str, Any] = {"published_at": at}
    if event_id is not None:
        values["notification_event_id"] = event_id
    await session.execute(update(Alert).where(Alert.id.in_(list(alert_ids))).values(**values))


async def unpublished_confirmed(
    session: AsyncSession, *, statuses: Sequence[str], decided_since: datetime, limit: int = 100
) -> list[Alert]:
    """Confirmed alerts whose requests are not on the outbox yet (M4b): status in ``statuses``, or SUPPRESSED
    by the gate's rate rules only (cooldown, budget, covering push); decided since ``decided_since``, oldest
    first."""
    rate_limited = and_(
        Alert.status == "SUPPRESSED",
        or_(*(Alert.suppression_reason.startswith(reason) for reason in RATE_LIMIT_REASONS)),
    )
    rows = await session.execute(
        select(Alert)
        .where(
            Alert.published_at.is_(None),
            Alert.decided_at >= decided_since,
            or_(Alert.status.in_(list(statuses)), rate_limited),
        )
        .order_by(Alert.decided_at, Alert.id)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def alert_counts_since(session: AsyncSession, since: datetime) -> dict[str, int]:
    rows = (
        await session.execute(
            select(Alert.status, func.count()).where(Alert.created_at >= since).group_by(Alert.status)
        )
    ).all()
    return {status: int(count) for status, count in rows}

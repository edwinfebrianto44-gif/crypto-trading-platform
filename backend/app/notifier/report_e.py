"""Data for the new lines of report E v2 (SPEC M4 §B.3; rendered by ``templates._render_health_report``).

``extra_health_fields`` returns only the keys it has data for, so the report keeps today's lines when a part
is absent:

- ``notification_lanes_24h`` (rows requested in the last 24 h; absent without any row): ``P0``/``P1``/``P2``
  = messages sent with that priority (``p1_catchup`` counts as P1, digests apart), ``digest`` = digests sent,
  ``held`` = rows still ``queued``, ``shadow`` = rows suppressed as shadow, ``expired``;
- ``source_availability_24h`` (only for the ``sources`` asked for): per source ``availability_pct`` = 1 -
  (outage time inside the last 24 h) / 24 h, and ``outages`` = outages overlapping that window. Outages are
  the intervals ``HealthMonitor`` records on recovery (Redis sorted set ``health:outages:<subject>``, score
  = start, member ``start:end``) plus an outage still open (state hash with a sent down alert).
- LLM usage (M9) is not collected yet, so its line stays hidden.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import func, select

from app.models import Notification
from app.notifier.health import OUTAGES_PREFIX, SOURCE_STATE_PREFIX
from app.notifier.messages import NotificationKind

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession

WINDOW: Final = timedelta(hours=24)
LANES: Final = ("P0", "P1", "P2", "digest", "held", "shadow", "expired")


def _empty_lanes() -> dict[str, int]:
    return dict.fromkeys(LANES, 0)


async def notification_lanes(session: AsyncSession, *, now: datetime) -> dict[str, int] | None:
    """Counts per lane of the rows requested in (now - 24 h, now]; None without any row."""
    rows = await session.execute(
        select(Notification.status, Notification.priority, Notification.kind, Notification.suppressed_reason)
        .add_columns(func.count())
        .where(Notification.requested_at > now - WINDOW, Notification.requested_at <= now)
        .group_by(
            Notification.status, Notification.priority, Notification.kind, Notification.suppressed_reason
        )
    )
    lanes, seen = _empty_lanes(), False
    for status, priority, kind, reason, count in rows.all():
        seen = True
        if status == "sent" and kind == NotificationKind.DIGEST.value:
            lanes["digest"] += int(count)
        elif status == "sent" and priority in ("P0", "P1", "P2"):
            lanes[str(priority)] += int(count)
        elif status == "queued":
            lanes["held"] += int(count)
        elif status == "suppressed" and reason == "shadow":
            lanes["shadow"] += int(count)
        elif status == "expired":
            lanes["expired"] += int(count)
    return lanes if seen else None


def _parse_interval(member: str) -> tuple[float, float] | None:
    start, _, end = member.partition(":")
    try:
        interval = (float(start), float(end))
    except ValueError:
        return None
    return interval if interval[0] <= interval[1] else None


def availability(intervals: Sequence[tuple[float, float]], *, start: float, end: float) -> tuple[float, int]:
    """(available share of [start, end] in percent, outages overlapping it); overlapping intervals are merged
    so time is never counted twice."""
    if end <= start:
        raise ValueError("empty window")
    clipped = sorted((max(a, start), min(b, end)) for a, b in intervals if b > start and a < end)
    down, current = 0.0, None
    for a, b in clipped:
        if current is None or a > current[1]:
            if current is not None:
                down += current[1] - current[0]
            current = (a, b)
        else:
            current = (current[0], max(current[1], b))
    if current is not None:
        down += current[1] - current[0]
    return round(100.0 * (1 - down / (end - start)), 2), len(clipped)


async def source_availability(
    redis: Redis, sources: Iterable[str], *, now: datetime, state_prefix: str = SOURCE_STATE_PREFIX
) -> list[dict[str, Any]]:
    end = now.timestamp()
    start = end - WINDOW.total_seconds()
    result: list[dict[str, Any]] = []
    for name in sources:
        members = await redis.zrangebyscore(f"{OUTAGES_PREFIX}{name}", "-inf", end)
        intervals = [i for i in (_parse_interval(str(m)) for m in members) if i is not None]
        state = await redis.hgetall(f"{state_prefix}{name}")
        if state.get("up") == "0" and state.get("alerted") == "1" and state.get("since"):
            intervals.append((float(state["since"]), end))  # still down: open until now
        pct, outages = availability(intervals, start=start, end=end)
        result.append({"name": name, "availability_pct": pct, "outages": outages})
    return result


async def extra_health_fields(
    session: AsyncSession, redis: Redis, *, now: datetime, sources: Iterable[str] = ()
) -> dict[str, Any]:
    """The report E v2 keys with data at ``now`` (module docstring)."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    fields: dict[str, Any] = {}
    lanes = await notification_lanes(session, now=now)
    if lanes is not None:
        fields["notification_lanes_24h"] = lanes
    names = list(sources)
    if names:
        fields["source_availability_24h"] = await source_availability(redis, names, now=now)
    return fields

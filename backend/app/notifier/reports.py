"""Daily System Health Report (#9).

The report for a WIB calendar day is due once the configured hour has passed. A report missed because the
system was down at that hour is sent when the notifier next runs that day. ``job_runs`` records each sent
report so restarts do not send it twice.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, func, select

from app.core.events import EventTypes, Streams
from app.core.timefmt import WIB
from app.models import JobRun, system_events
from app.notifier.backup import backup_summary, load_backup_runs
from app.notifier.health import PAUSES_KEY
from app.notifier.report_e import extra_health_fields
from app.repositories.alerts import alert_counts_since
from app.repositories.notifications import count_by_status_since
from app.repositories.telegram import update_counts_since

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession

DAILY_REPORT_JOB = "daily_health_report"
DEAD_LETTER_STREAMS = (f"{Streams.SYSTEM_HEALTH}.dlq", f"{Streams.ALERTS_OUTBOX}.dlq")


def due_report_date(now: datetime, hour_wib: int) -> date | None:
    local = now.astimezone(WIB)
    return local.date() if local.hour >= hour_wib else None


async def report_already_sent(session: AsyncSession, report_date: date) -> bool:
    stmt = select(
        exists().where(
            JobRun.job == DAILY_REPORT_JOB,
            JobRun.status == "succeeded",
            JobRun.details["report_date"].astext == report_date.isoformat(),
        )
    )
    return bool((await session.execute(stmt)).scalar_one())


async def collect_health_snapshot(
    session: AsyncSession,
    redis: Redis,
    *,
    services: dict[str, bool],
    now: datetime,
    sources: dict[str, bool] | None = None,
    extended: bool = False,
) -> dict[str, Any]:
    """``extended``: add the report E v2 fields. Only with the orchestrator on: without it, finished source
    outages are not recorded, so the availability line would show only an outage still open."""
    since = now - timedelta(hours=24)
    events_by_level = {
        level: int(count)
        for level, count in (
            await session.execute(
                select(system_events.c.level, func.count())
                .where(system_events.c.ts >= since)
                .group_by(system_events.c.level)
            )
        ).all()
    }
    starts = (
        await session.execute(
            select(func.count()).where(
                system_events.c.ts >= since, system_events.c.event == EventTypes.SERVICE_STARTED
            )
        )
    ).scalar_one()
    unclean_stops = (
        await session.execute(
            select(func.count()).where(
                system_events.c.ts >= since,
                system_events.c.event == EventTypes.SERVICE_STOPPED,
                func.coalesce(system_events.c.details["exit_code"].astext, "0") != "0",
            )
        )
    ).scalar_one()
    db_size = (await session.execute(select(func.pg_database_size(func.current_database())))).scalar_one()
    notifications = await count_by_status_since(session, since)
    alerts = await alert_counts_since(session, since)
    backup = backup_summary(await load_backup_runs(session))
    bot = await update_counts_since(session, since)

    memory = await redis.info("memory")
    dead_letters = 0
    for stream in DEAD_LETTER_STREAMS:
        dead_letters += int(await redis.xlen(stream))
    host_pauses = int(await redis.zcount(PAUSES_KEY, since.timestamp(), "+inf"))

    return {
        "services": [{"name": name, "up": up} for name, up in services.items()],
        "sources": [{"name": name, "up": up} for name, up in (sources or {}).items()],
        "starts_24h": int(starts),
        "unclean_stops_24h": int(unclean_stops),
        "events_24h": events_by_level,
        "notifications_24h": notifications,
        "alerts_24h": alerts,
        "dead_letters": dead_letters,
        "db_size_bytes": int(db_size),
        "redis_used_bytes": int(memory.get("used_memory", 0)),
        "redis_max_bytes": int(memory.get("maxmemory", 0)),
        "host_pauses_24h": host_pauses,
        "backup": backup,
        "bot_24h": bot,
        # Report E v2 lines; only the keys with data, so the report keeps today's lines without them.
        **(
            await extra_health_fields(session, redis, now=now, sources=list((sources or {}).keys()))
            if extended
            else {}
        ),
    }

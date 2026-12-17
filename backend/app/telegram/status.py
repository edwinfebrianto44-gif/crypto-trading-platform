"""Health snapshot for the /status reply: the same figures as the daily System Health Report.

Service and data-source status come from the heartbeats in Redis, judged with the notifier's settings, so
/status and the notifier's alerts agree.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from app.notifier.health import (
    DATABASE_SUBJECT,
    HealthMonitor,
    InMemoryHealthStateStore,
    redis_heartbeat_reader,
    redis_source_reader,
    service_spec,
    source_spec,
)
from app.notifier.reports import collect_health_snapshot

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.core.config import NotifierSettings
    from app.notifier.messages import NotificationRequest


async def _ignore(_request: NotificationRequest) -> None:
    return None


async def database_up(sessions: async_sessionmaker[AsyncSession], timeout_s: float) -> bool:
    try:
        async with asyncio.timeout(timeout_s), sessions() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


async def status_snapshot(
    *,
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    clock: Clock,
    settings: NotifierSettings,
    self_name: str = "bot",
) -> dict[str, Any]:
    services: dict[str, bool] = {
        self_name: True,
        DATABASE_SUBJECT: await database_up(sessions, settings.database_probe_timeout_s),
    }
    others = [name for name in dict.fromkeys(["notifier", *settings.services]) if name != self_name]
    service_monitor = HealthMonitor(
        subjects=others,
        spec=service_spec(settings.alive_window_s, settings.service_down_after_s),
        read_heartbeat=redis_heartbeat_reader(redis),
        store=InMemoryHealthStateStore(),
        notify=_ignore,
        clock=clock,
    )
    services.update(await service_monitor.current_status())
    source_monitor = HealthMonitor(
        subjects=settings.sources,
        spec=source_spec(
            settings.source_alive_window_s, settings.source_down_after_s, settings.source_window_overrides
        ),
        read_heartbeat=redis_source_reader(redis),
        store=InMemoryHealthStateStore(),
        notify=_ignore,
        clock=clock,
    )
    sources = await source_monitor.current_status()
    async with sessions() as session:
        return await collect_health_snapshot(
            session,
            redis,
            services=services,
            sources=sources,
            now=clock.now(),
            extended=settings.orchestrator_enabled,
        )

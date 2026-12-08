"""Notifier service: the only component that talks to Telegram.

Concurrent loops, each watched by the watchdog:
- ``system_health_consumer``: persist ``system.health`` events to ``system_events``.
- ``outbox_consumer``: deliver ``alerts.outbox`` messages to the configured private chat.
- ``health_monitor``: alert when a service stops sending heartbeats or a data source stops delivering
  data, and when they recover; send the "system online" notice shortly after start.
- ``daily_report``: send the System Health Report once per WIB day after the configured hour.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
import structlog

from app import __version__
from app.core.bus import ConsumerConfig, StreamConsumer
from app.core.events import Streams
from app.core.lifecycle import Service
from app.core.resilience.rate_limiter import RedisBucketStore, TokenBucket, TokenBucketConfig
from app.notifier.delivery import OutboxDelivery
from app.notifier.health import (
    HealthMonitor,
    RedisHealthStateStore,
    redis_heartbeat_reader,
    redis_source_details,
    redis_source_reader,
    service_spec,
    source_spec,
)
from app.notifier.messages import NotificationKind, NotificationRequest, request_notification
from app.notifier.reports import (
    DAILY_REPORT_JOB,
    collect_health_snapshot,
    due_report_date,
    report_already_sent,
)
from app.notifier.telegram import TelegramClient
from app.repositories.system import finish_job_run, insert_system_event, start_job_run

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from app.core.bus import Handler
    from app.core.config import NotifierSettings, TelegramSettings
    from app.core.events import EventEnvelope
    from app.core.lifecycle import ServiceContext

log = structlog.get_logger(__name__)

# Telegram allows about one message per second per chat, with short bursts.
CHAT_RATE_LIMIT = TokenBucketConfig(capacity=3, refill_per_s=1.0)
STARTUP_NOTICE_DELAY_S = 20.0
REPORT_CHECK_INTERVAL_S = 30.0
STARTUP_NOTICE_KEY = "notify:startup_notice"
DELIVERY_STATE_KEY = "notify:delivery_state"
# Data source heartbeats are written by this service; source alerts pause while it is down.
SOURCE_PRODUCER = "ingestor"


@dataclass(frozen=True, slots=True)
class Monitors:
    services: HealthMonitor
    sources: HealthMonitor

    async def status(self) -> tuple[dict[str, bool], dict[str, bool]]:
        return {"notifier": True, **await self.services.current_status()}, await self.sources.current_status()


def make_system_event_handler(ctx: ServiceContext) -> Handler:
    async def handle(envelope: EventEnvelope) -> None:
        async with ctx.session_factory() as session, session.begin():
            stored = await insert_system_event(session, envelope)
        log.info(
            "system event recorded" if stored else "system event already recorded",
            event_type=envelope.type,
            producer=envelope.producer,
            event_id=str(envelope.event_id),
        )

    return handle


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


class NotifierService(Service):
    name = "notifier"

    def __init__(self, telegram: TelegramSettings, settings: NotifierSettings) -> None:
        self._telegram = telegram
        self._settings = settings

    async def run(self, ctx: ServiceContext) -> None:
        chat_id = self._telegram.chat_id
        if chat_id is None:
            # Setup is not finished. Keep persisting system events; outbox messages wait in the stream
            # and are delivered (or expire) once TELEGRAM_CHAT_ID is set and the notifier restarts.
            log.error(
                "telegram delivery paused: TELEGRAM_CHAT_ID is not set. Send /start to the bot, run "
                "`python -m app.cli telegram-chats`, put the ID in .env and restart the notifier"
            )
            await ctx.redis.set(DELIVERY_STATE_KEY, "paused: TELEGRAM_CHAT_ID not set")
            await self._consume(
                ctx, "system_health_consumer", Streams.SYSTEM_HEALTH, make_system_event_handler(ctx)
            )
            return
        await ctx.redis.set(DELIVERY_STATE_KEY, "active")

        timeout = httpx.Timeout(self._telegram.timeout_s, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as http:
            client = TelegramClient(
                http, self._telegram.bot_token.get_secret_value(), api_base=self._telegram.api_base
            )
            monitors = self._build_monitors(ctx)
            delivery = OutboxDelivery(
                sessions=ctx.session_factory,
                sender=client,
                chat_id=chat_id,
                limiter=TokenBucket(
                    f"telegram:chat:{chat_id}", RedisBucketStore(ctx.redis), CHAT_RATE_LIMIT, clock=ctx.clock
                ),
                clock=ctx.clock,
                max_message_age_s=self._settings.max_message_age_s,
            )
            async with asyncio.TaskGroup() as group:
                group.create_task(
                    self._consume(
                        ctx, "system_health_consumer", Streams.SYSTEM_HEALTH, make_system_event_handler(ctx)
                    )
                )
                group.create_task(self._consume(ctx, "outbox_consumer", Streams.ALERTS_OUTBOX, delivery))
                group.create_task(self._health_loop(ctx, monitors))
                group.create_task(self._report_loop(ctx, monitors))

    def _build_monitors(self, ctx: ServiceContext) -> Monitors:
        settings = self._settings
        services = service_spec(settings.alive_window_s, settings.service_down_after_s)
        sources = source_spec(
            settings.source_alive_window_s, settings.source_down_after_s, settings.source_window_overrides
        )
        return Monitors(
            services=HealthMonitor(
                subjects=settings.services,
                spec=services,
                read_heartbeat=redis_heartbeat_reader(ctx.redis),
                store=RedisHealthStateStore(ctx.redis, key_prefix=services.store_prefix),
                notify=lambda request: self._notify(ctx, request),
                clock=ctx.clock,
            ),
            sources=HealthMonitor(
                subjects=settings.sources,
                spec=sources,
                read_heartbeat=redis_source_reader(ctx.redis),
                store=RedisHealthStateStore(ctx.redis, key_prefix=sources.store_prefix),
                notify=lambda request: self._notify(ctx, request),
                clock=ctx.clock,
                details=redis_source_details(ctx.redis),
            ),
        )

    async def _consume(self, ctx: ServiceContext, loop: str, stream: str, handler: Handler) -> None:
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        consumer = StreamConsumer(
            ctx.redis,
            ConsumerConfig(stream=stream, group="notifier", consumer=socket.gethostname()),
            handler,
            clock=ctx.clock,
            on_iteration=lambda: ctx.watchdog.beat(loop),
        )
        try:
            await consumer.run(ctx.stopping)
        finally:
            ctx.watchdog.unregister(loop)

    async def _notify(self, ctx: ServiceContext, request: NotificationRequest) -> None:
        await request_notification(ctx.publisher, ctx.clock, producer=ctx.service_name, request=request)

    async def _health_loop(self, ctx: ServiceContext, monitors: Monitors) -> None:
        loop = "health_monitor"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        try:
            # Give the other services time to publish their first heartbeat.
            await _sleep_or_stop(ctx.stopping, STARTUP_NOTICE_DELAY_S)
            ctx.watchdog.beat(loop)
            if not ctx.stopping.is_set():
                await self._run_guarded(loop, self._startup_notice(ctx, monitors))
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await self._run_guarded(loop, self._check_health(monitors))
                await _sleep_or_stop(ctx.stopping, self._settings.health_check_interval_s)
        finally:
            ctx.watchdog.unregister(loop)

    async def _check_health(self, monitors: Monitors) -> None:
        await monitors.services.check_once()
        producer_alive = (await monitors.services.current_status()).get(SOURCE_PRODUCER, True)
        if producer_alive:
            await monitors.sources.check_once()
        else:
            # The ingestor outage is already reported; do not add a data source alert for the same cause.
            await monitors.sources.suspend()

    async def _startup_notice(self, ctx: ServiceContext, monitors: Monitors) -> None:
        cooldown = self._settings.startup_notice_cooldown_s
        if cooldown and not await ctx.redis.set(STARTUP_NOTICE_KEY, "1", nx=True, ex=cooldown):
            log.info("startup notice suppressed by cooldown", cooldown_s=cooldown)
            return
        services, _ = await monitors.status()
        await self._notify(
            ctx,
            NotificationRequest(
                kind=NotificationKind.SYSTEM_ONLINE,
                data={
                    "version": __version__,
                    "services": [{"name": name, "up": up} for name, up in services.items()],
                    "daily_report_hour_wib": self._settings.daily_report_hour_wib,
                },
            ),
        )

    async def _report_loop(self, ctx: ServiceContext, monitors: Monitors) -> None:
        loop = "daily_report"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        try:
            await _sleep_or_stop(ctx.stopping, STARTUP_NOTICE_DELAY_S * 2)
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await self._run_guarded(loop, self._maybe_send_report(ctx, monitors))
                await _sleep_or_stop(ctx.stopping, REPORT_CHECK_INTERVAL_S)
        finally:
            ctx.watchdog.unregister(loop)

    async def _maybe_send_report(self, ctx: ServiceContext, monitors: Monitors) -> None:
        now = ctx.clock.now()
        report_date = due_report_date(now, self._settings.daily_report_hour_wib)
        if report_date is None:
            return
        async with ctx.session_factory() as session:
            if await report_already_sent(session, report_date):
                return
        services, sources = await monitors.status()
        async with ctx.session_factory() as session:
            snapshot = await collect_health_snapshot(
                session, ctx.redis, services=services, sources=sources, now=now
            )
        details = {"report_date": report_date.isoformat()}
        async with ctx.session_factory() as session, session.begin():
            job_id = await start_job_run(
                session, service=ctx.service_name, job=DAILY_REPORT_JOB, details=details
            )
        await self._notify(
            ctx, NotificationRequest(kind=NotificationKind.SYSTEM_HEALTH_REPORT, data=snapshot)
        )
        async with ctx.session_factory() as session, session.begin():
            await finish_job_run(session, job_id, succeeded=True, details=details)
        log.info("daily health report queued", report_date=report_date.isoformat())

    async def _run_guarded(self, loop: str, work: Awaitable[None]) -> None:
        """Run one iteration; a failure (for example Redis briefly down) is logged and retried next round."""
        try:
            await work
        except Exception as exc:
            log.warning("loop iteration failed", loop=loop, error=f"{type(exc).__name__}: {exc}")

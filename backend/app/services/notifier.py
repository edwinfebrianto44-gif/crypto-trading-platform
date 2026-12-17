"""Notifier service: the only component that talks to Telegram.

Concurrent loops, each watched by the watchdog:
- ``system_health_consumer``: persist ``system.health`` events to ``system_events``.
- ``outbox_consumer``: deliver ``alerts.outbox`` messages to the configured private chat.
- ``health_monitor``: alert when the database, a service or a data source stops responding, and when they
  recover; watch the backups; send the encrypted weekly backup copy; send the "system online" notice
  shortly after start.
- ``daily_report``: send the System Health Report once per WIB day after the configured hour.
- ``notify_release`` (orchestrator enabled, M4): release held notifications every
  ``NOTIFY_RELEASE_INTERVAL_S`` (group messages after the settle time, P1 catch-up when the budget frees,
  the digest at its ticks and after quiet hours).
- ``portfolio_report`` (orchestrator enabled, M4): request report C (``report_portfolio_daily``) once per WIB
  day from ``NOTIFY_PORTFOLIO_REPORT_TIME_WIB``; shadow unless ``NOTIFY_PUSH_KINDS`` lists it.

With the orchestrator enabled the source monitor also records finished outages (Redis, 7 days) for the
availability lines of the health report.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import structlog

from app import __version__
from app.core.bus import ConsumerConfig, StreamConsumer
from app.core.events import Streams
from app.core.lifecycle import Service
from app.core.resilience.rate_limiter import RedisBucketStore, TokenBucket, TokenBucketConfig
from app.notifier import report_c
from app.notifier.backup import BackupMonitor, RedisBackupStateStore, session_loader
from app.notifier.delivery import OutboxDelivery
from app.notifier.health import (
    DATABASE_SUBJECT,
    DatabaseProbe,
    HealthMonitor,
    PauseDetector,
    RedisHealthStateStore,
    database_spec,
    redis_heartbeat_reader,
    redis_outage_recorder,
    redis_pause_recorder,
    redis_source_details,
    redis_source_reader,
    service_spec,
    source_spec,
)
from app.notifier.messages import NotificationKind, NotificationRequest, request_notification
from app.notifier.offsite import DatabaseJobRecorder, OffsiteSender
from app.notifier.reports import (
    DAILY_REPORT_JOB,
    collect_health_snapshot,
    due_report_date,
    report_already_sent,
)
from app.notifier.telegram import TelegramClient
from app.notifier.templates import render
from app.orchestrator.holdings import HoldingsCache
from app.orchestrator.release import Releaser
from app.orchestrator.state import OrchestratorConfig
from app.portfolio.candle_rate import CandleUsdtIdr
from app.repositories.system import finish_job_run, insert_system_event, start_job_run

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from app.core.bus import Handler
    from app.core.config import NotifierSettings, TelegramSettings
    from app.core.events import EventEnvelope
    from app.core.lifecycle import ServiceContext
    from app.notifier.health import Notify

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
    database: HealthMonitor
    db_probe: DatabaseProbe
    backup: BackupMonitor
    offsite: OffsiteSender | None = None

    async def status(self) -> tuple[dict[str, bool], dict[str, bool]]:
        services = {"notifier": True, DATABASE_SUBJECT: self.db_probe.healthy}
        return {**services, **await self.services.current_status()}, await self.sources.current_status()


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


BACKUP_CHECK_TIMEOUT_S = 20.0
OFFSITE_SEND_TIMEOUT_S = 120.0


async def run_health_checks(monitors: Monitors, *, resumed_at: float | None = None) -> None:
    """One round of the health monitor loop. ``resumed_at`` is set after a detected pause (O2)."""
    if resumed_at is not None:
        for monitor in (monitors.database, monitors.services, monitors.sources):
            monitor.resume(resumed_at)
    await monitors.database.check_once()
    await monitors.services.check_once()
    producer_alive = (await monitors.services.current_status()).get(SOURCE_PRODUCER, True)
    if producer_alive and monitors.db_probe.healthy:
        await monitors.sources.check_once()
    else:
        # The ingestor or database outage is already reported. Source heartbeats stop for the same
        # reason (the ingestor refreshes them after writing), so they would only repeat it (R9).
        await monitors.sources.suspend()
    # Backup checks need the database and Telegram. They are bounded in time and a failure there must not
    # affect the checks above.
    checks: list[tuple[str, Callable[[], Awaitable[object]], float]] = [
        ("backup_watch", monitors.backup.check_once, BACKUP_CHECK_TIMEOUT_S)
    ]
    if monitors.offsite is not None:
        checks.append(("offsite_copy", monitors.offsite.check_once, OFFSITE_SEND_TIMEOUT_S))
    for name, check, timeout_s in checks:
        try:
            async with asyncio.timeout(timeout_s):
                await check()
        except Exception as exc:
            log.warning("check failed", check=name, error=f"{type(exc).__name__}: {exc}"[:300])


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
            # One bucket (state in Redis) shared by every path that sends to this chat.
            limiter = TokenBucket(
                f"telegram:chat:{chat_id}", RedisBucketStore(ctx.redis), CHAT_RATE_LIMIT, clock=ctx.clock
            )
            monitors = self._build_monitors(ctx, client, limiter, chat_id)
            config = OrchestratorConfig.from_settings(self._settings)
            delivery = OutboxDelivery(
                sessions=ctx.session_factory,
                sender=client,
                chat_id=chat_id,
                limiter=limiter,
                clock=ctx.clock,
                max_message_age_s=self._settings.max_message_age_s,
                config=config,
                holdings=HoldingsCache(ctx.session_factory, ctx.clock, ttl_s=self._settings.holdings_cache_s),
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
                if config.enabled:
                    releaser = Releaser(transport=delivery.transport, config=config)
                    group.create_task(self._release_loop(ctx, releaser))
                    group.create_task(self._portfolio_report_loop(ctx))

    def _build_monitors(
        self, ctx: ServiceContext, client: TelegramClient, limiter: TokenBucket, chat_id: int
    ) -> Monitors:
        settings = self._settings
        services = service_spec(settings.alive_window_s, settings.service_down_after_s)
        sources = source_spec(
            settings.source_alive_window_s, settings.source_down_after_s, settings.source_window_overrides
        )
        database = database_spec(settings.alive_window_s, settings.service_down_after_s)
        probe = DatabaseProbe(ctx.session_factory, ctx.clock, timeout_s=settings.database_probe_timeout_s)
        offsite = None
        if settings.backup_offsite_dir:
            offsite = OffsiteSender(
                directory=Path(settings.backup_offsite_dir),
                sender=client,
                chat_id=chat_id,
                redis=ctx.redis,
                recorder=DatabaseJobRecorder(ctx.session_factory, service=ctx.service_name),
                clock=ctx.clock,
                interval_s=settings.backup_check_interval_s,
                limiter=limiter,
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
                # Report E v2 availability (M4); off with the orchestrator, as before.
                outages=redis_outage_recorder(ctx.redis) if settings.orchestrator_enabled else None,
            ),
            database=HealthMonitor(
                subjects=[DATABASE_SUBJECT],
                spec=database,
                read_heartbeat=probe,
                store=RedisHealthStateStore(ctx.redis, key_prefix=database.store_prefix),
                notify=self._database_notifier(ctx, client, limiter, chat_id),
                clock=ctx.clock,
            ),
            db_probe=probe,
            backup=BackupMonitor(
                load_runs=session_loader(ctx.session_factory),
                store=RedisBackupStateStore(ctx.redis),
                notify=lambda request: self._notify(ctx, request),
                clock=ctx.clock,
                max_age_s=settings.backup_max_age_s,
                interval_s=settings.backup_check_interval_s,
            ),
            offsite=offsite,
        )

    def _database_notifier(
        self, ctx: ServiceContext, client: TelegramClient, limiter: TokenBucket, chat_id: int
    ) -> Notify:
        """The outbox records every message in the database, so the outage alert bypasses it."""

        async def notify(request: NotificationRequest) -> None:
            if request.kind is not NotificationKind.DATABASE_DOWN:
                await self._notify(ctx, request)
                return
            try:
                await limiter.acquire(max_wait_s=30)
                await client.send_message(chat_id, render(request, produced_at=ctx.clock.now()))
                log.warning("database outage alert sent directly")
            except Exception as exc:
                log.error(
                    "direct database alert failed; queued on the outbox instead",
                    error=f"{type(exc).__name__}: {exc}"[:300],
                )
                await self._notify(ctx, request)

        return notify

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
            pauses = PauseDetector(
                ctx.clock, gap_s=self._settings.resume_gap_s, on_pause=redis_pause_recorder(ctx.redis)
            )
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                resumed_at = await pauses.begin()
                await self._run_guarded(loop, run_health_checks(monitors, resumed_at=resumed_at))
                pauses.end()
                await _sleep_or_stop(ctx.stopping, self._settings.health_check_interval_s)
        finally:
            ctx.watchdog.unregister(loop)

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

    async def _release_loop(self, ctx: ServiceContext, releaser: Releaser) -> None:
        loop = "notify_release"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await self._run_guarded(loop, self._release(releaser))
                await _sleep_or_stop(ctx.stopping, self._settings.release_interval_s)
        finally:
            ctx.watchdog.unregister(loop)

    @staticmethod
    async def _release(releaser: Releaser) -> None:
        await releaser.run_once()

    async def _portfolio_report_loop(self, ctx: ServiceContext) -> None:
        loop = "portfolio_report"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        try:
            await _sleep_or_stop(ctx.stopping, STARTUP_NOTICE_DELAY_S * 2)
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                await self._run_guarded(loop, self._maybe_send_portfolio_report(ctx))
                await _sleep_or_stop(ctx.stopping, REPORT_CHECK_INTERVAL_S)
        finally:
            ctx.watchdog.unregister(loop)

    async def _maybe_send_portfolio_report(self, ctx: ServiceContext) -> None:
        """Report C once per WIB day; a report missed at the configured time is sent later the same day."""
        now = ctx.clock.now()
        async with ctx.session_factory() as session:
            if not report_c.report_c_due(now, await report_c.last_sent_date(session), self._settings):
                return
        details = {"report_date": report_c.report_date(now).isoformat()}
        async with ctx.session_factory() as session, session.begin():
            data = await report_c.collect_portfolio_report(
                session, now=now, rate_source=CandleUsdtIdr(ctx.session_factory, ctx.clock), snapshot=True
            )
            job_id = await start_job_run(
                session, service=ctx.service_name, job=report_c.REPORT_C_JOB, details=details
            )
        await self._notify(ctx, report_c.report_c_request(data, now=now))
        async with ctx.session_factory() as session, session.begin():
            await finish_job_run(session, job_id, succeeded=True, details=details)
        log.info("portfolio report queued", report_date=details["report_date"])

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
                session,
                ctx.redis,
                services=services,
                sources=sources,
                now=now,
                extended=self._settings.orchestrator_enabled,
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

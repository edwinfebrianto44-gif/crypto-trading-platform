"""Runtime shared by every long-running service.

The runtime opens Redis and the database with retries, publishes ``service_started`` and
``service_stopped`` events, writes the heartbeat only while every watched loop makes progress, turns
SIGTERM/SIGINT into a graceful shutdown, and returns a non-zero exit code after a crash or a stalled loop
so that Docker restarts the container.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg
import structlog
from redis.exceptions import AuthenticationError, AuthenticationWrongNumberOfArgsError

from app import __version__
from app.core.bus import StreamPublisher
from app.core.clock import Clock, SystemClock
from app.core.db import create_engine, create_session_factory, ping_database
from app.core.events import EventEnvelope, EventTypes, Streams
from app.core.heartbeat import redis_heartbeat_key, write_heartbeat_file
from app.core.redis import create_redis
from app.core.resilience.backoff import BackoffPolicy, RetryExhaustedError, retry_async
from app.core.resilience.watchdog import Watchdog

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

    from app.core.config import DatabaseSettings, RedisSettings, RuntimeSettings

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2

_LIFECYCLE_PUBLISH_TIMEOUT_S = 5.0
_STARTUP_POLICY = BackoffPolicy(base_s=1.0, cap_s=10.0, max_attempts=10)
_NON_RETRYABLE_STARTUP_ERRORS: tuple[type[BaseException], ...] = (
    asyncpg.InvalidPasswordError,
    asyncpg.InvalidAuthorizationSpecificationError,
    asyncpg.InvalidCatalogNameError,
    AuthenticationError,
    AuthenticationWrongNumberOfArgsError,
)

log = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ServiceSettings:
    runtime: RuntimeSettings
    db: DatabaseSettings
    redis: RedisSettings


@dataclass(slots=True)
class Resources:
    redis: Redis
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    publisher: StreamPublisher

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self.redis.aclose()
        with contextlib.suppress(Exception):
            await self.engine.dispose()


ResourcesFactory = Callable[[ServiceSettings], Awaitable[Resources]]


async def open_default_resources(settings: ServiceSettings) -> Resources:
    name = settings.runtime.service_name
    redis = create_redis(settings.redis, client_name=name)
    engine = create_engine(settings.db, application_name=name)
    try:
        await redis.ping()
        await ping_database(engine)
    except BaseException:
        with contextlib.suppress(Exception):
            await redis.aclose()
        with contextlib.suppress(Exception):
            await engine.dispose()
        raise
    return Resources(redis, engine, create_session_factory(engine), StreamPublisher(redis))


def is_retryable_startup_error(exc: Exception) -> bool:
    """Credentials or a missing database will not fix themselves; everything else is retried."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _NON_RETRYABLE_STARTUP_ERRORS):
            return False
        current = getattr(current, "orig", None) or current.__cause__ or current.__context__
    return True


@dataclass(slots=True)
class ServiceContext:
    settings: ServiceSettings
    clock: Clock
    watchdog: Watchdog
    stopping: asyncio.Event
    redis: Redis
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    publisher: StreamPublisher

    @property
    def service_name(self) -> str:
        return self.settings.runtime.service_name


class Service(ABC):
    name: str

    @abstractmethod
    async def run(self, ctx: ServiceContext) -> None:
        """Do the service's work until ``ctx.stopping`` is set. Register and beat watchdog loops."""


class ServiceRuntime:
    def __init__(
        self,
        service: Service,
        settings: ServiceSettings,
        *,
        clock: Clock | None = None,
        open_resources: ResourcesFactory = open_default_resources,
        install_signal_handlers: bool = True,
        watchdog_check_interval_s: float = 5.0,
        startup_policy: BackoffPolicy = _STARTUP_POLICY,
    ) -> None:
        self._service = service
        self._settings = settings
        self._clock = clock or SystemClock()
        self._open_resources = open_resources
        self._install_signal_handlers = install_signal_handlers
        self._watchdog_check_interval_s = watchdog_check_interval_s
        self._startup_policy = startup_policy
        self.watchdog = Watchdog(self._clock)
        self.stopping = asyncio.Event()
        self._log = log.bind(service=settings.runtime.service_name)

    def request_stop(self) -> None:
        self.stopping.set()

    async def run(self) -> int:
        try:
            resources = await retry_async(
                lambda: self._open_resources(self._settings),
                policy=self._startup_policy,
                operation_name="open service resources",
                is_retryable=is_retryable_startup_error,
            )
        except RetryExhaustedError as exc:
            self._log.error("dependencies unavailable at startup", error=repr(exc.last_error))
            return EXIT_FAILURE
        except Exception as exc:
            self._log.error("cannot start service", error=f"{type(exc).__name__}: {exc}")
            return EXIT_FAILURE

        ctx = ServiceContext(
            settings=self._settings,
            clock=self._clock,
            watchdog=self.watchdog,
            stopping=self.stopping,
            redis=resources.redis,
            engine=resources.engine,
            session_factory=resources.session_factory,
            publisher=resources.publisher,
        )
        try:
            return await self._run_with_resources(ctx)
        finally:
            await resources.aclose()

    async def _run_with_resources(self, ctx: ServiceContext) -> int:
        if self._install_signal_handlers:
            self._register_signal_handlers()
        self._log.info("service starting", version=__version__, pid=os.getpid())
        await self._publish_lifecycle(ctx, EventTypes.SERVICE_STARTED, {"level": "INFO"})

        service_task = asyncio.create_task(self._service.run(ctx), name=f"{ctx.service_name}.run")
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(ctx), name="heartbeat")
        watchdog_task = asyncio.create_task(self._watchdog_loop(), name="watchdog")
        stop_task = asyncio.create_task(self.stopping.wait(), name="stop-signal")

        exit_code = EXIT_OK
        done, _ = await asyncio.wait(
            {service_task, watchdog_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if service_task in done:
            exit_code = self._service_outcome(service_task)
        elif watchdog_task in done:
            exit_code = watchdog_task.result()

        self.stopping.set()
        exit_code = max(exit_code, await self._await_graceful_stop(service_task))

        for task in (heartbeat_task, watchdog_task, stop_task):
            task.cancel()
        await asyncio.gather(heartbeat_task, watchdog_task, stop_task, return_exceptions=True)

        level = "INFO" if exit_code == EXIT_OK else "WARNING"
        await self._publish_lifecycle(
            ctx, EventTypes.SERVICE_STOPPED, {"level": level, "exit_code": exit_code}
        )
        self._log.info("service stopped", exit_code=exit_code)
        return exit_code

    def _service_outcome(self, task: asyncio.Task[None]) -> int:
        if task.cancelled():
            return EXIT_FAILURE
        exc = task.exception()
        if exc is not None:
            self._log.error("service crashed", exc_info=exc)
            return EXIT_FAILURE
        if not self.stopping.is_set():
            self._log.error("service returned before a stop was requested")
            return EXIT_FAILURE
        return EXIT_OK

    async def _await_graceful_stop(self, task: asyncio.Task[None]) -> int:
        if not task.done():
            grace = self._settings.runtime.shutdown_grace_s
            await asyncio.wait({task}, timeout=grace)
            if not task.done():
                self._log.warning("shutdown grace period elapsed; cancelling service", grace_s=grace)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return EXIT_FAILURE
        if task.cancelled():
            return EXIT_FAILURE
        exc = task.exception()
        if exc is not None:
            self._log.error("service failed during shutdown", exc_info=exc)
            return EXIT_FAILURE
        return EXIT_OK

    async def _heartbeat_loop(self, ctx: ServiceContext) -> None:
        runtime = self._settings.runtime
        key = redis_heartbeat_key(runtime.service_name)
        ttl = max(1, int(runtime.heartbeat_interval_s * 3))
        while True:
            if not self.watchdog.stalled():
                now = self._clock.time()
                try:
                    write_heartbeat_file(runtime.heartbeat_file, now)
                except OSError as exc:
                    self._log.warning("cannot write heartbeat file", error=str(exc))
                try:
                    await ctx.redis.hset(
                        key, mapping={"ts": f"{now:.3f}", "pid": str(os.getpid()), "version": __version__}
                    )
                    await ctx.redis.expire(key, ttl)
                except Exception as exc:
                    self._log.warning("cannot write redis heartbeat", error=f"{type(exc).__name__}: {exc}")
            await self._clock.sleep(runtime.heartbeat_interval_s)

    async def _watchdog_loop(self) -> int:
        while True:
            stalled = self.watchdog.stalled()
            if stalled:
                self._log.error(
                    "watched loop stalled; exiting so the container restarts",
                    loops=[
                        {"name": s.name, "silence_s": round(s.silence_s, 1), "max_silence_s": s.max_silence_s}
                        for s in stalled
                    ],
                )
                return EXIT_FAILURE
            await self._clock.sleep(self._watchdog_check_interval_s)

    async def _publish_lifecycle(self, ctx: ServiceContext, event_type: str, payload: dict[str, Any]) -> None:
        envelope = EventEnvelope.create(
            type=event_type,
            producer=ctx.service_name,
            clock=self._clock,
            payload={**payload, "version": __version__, "pid": os.getpid()},
        )
        try:
            await asyncio.wait_for(
                ctx.publisher.publish(Streams.SYSTEM_HEALTH, envelope), timeout=_LIFECYCLE_PUBLISH_TIMEOUT_S
            )
        except Exception as exc:
            self._log.warning(
                "cannot publish lifecycle event", event_type=event_type, error=f"{type(exc).__name__}: {exc}"
            )

    def _register_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self._on_signal, sig)
            except (NotImplementedError, RuntimeError):
                # Windows event loops do not support add_signal_handler; Ctrl+C still works there.
                if sig is signal.SIGINT and sys.platform == "win32":
                    signal.signal(sig, lambda *_: loop.call_soon_threadsafe(self.stopping.set))

    def _on_signal(self, sig: signal.Signals) -> None:
        self._log.info("stop signal received", signal=sig.name)
        self.stopping.set()

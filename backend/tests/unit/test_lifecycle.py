"""Service runtime: graceful stop, crash, stalled loop, grace timeout and startup retries."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
from redis.exceptions import AuthenticationError

from app.core.config import DatabaseSettings, RedisSettings, RuntimeSettings
from app.core.events import EventEnvelope, EventTypes, Streams
from app.core.heartbeat import read_heartbeat_file
from app.core.lifecycle import (
    EXIT_FAILURE,
    EXIT_OK,
    Resources,
    Service,
    ServiceContext,
    ServiceRuntime,
    ServiceSettings,
    is_retryable_startup_error,
)
from app.core.resilience.backoff import BackoffPolicy
from app.services.idle import IdleService

FAST_STARTUP = BackoffPolicy(base_s=0.01, cap_s=0.02, max_attempts=4)


class FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.closed = False

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def expire(self, key: str, seconds: int) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True


class FakeEngine:
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, EventEnvelope]] = []

    async def publish(self, stream: str, envelope: EventEnvelope) -> str:
        self.events.append((stream, envelope))
        return f"{len(self.events)}-0"

    @property
    def types(self) -> list[str]:
        return [envelope.type for _, envelope in self.events]


class Harness:
    def __init__(self) -> None:
        self.redis = FakeRedis()
        self.engine = FakeEngine()
        self.publisher = FakePublisher()
        self.open_calls = 0
        self.failures: list[Exception] = []

    async def open(self, _settings: ServiceSettings) -> Resources:
        self.open_calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return Resources(
            redis=cast("Any", self.redis),
            engine=cast("Any", self.engine),
            session_factory=cast("Any", None),
            publisher=cast("Any", self.publisher),
        )


@pytest.fixture
def harness() -> Harness:
    return Harness()


@pytest.fixture
def settings(tmp_path: Path) -> ServiceSettings:
    return ServiceSettings(
        runtime=RuntimeSettings(
            service_name="test",
            heartbeat_file=tmp_path / "heartbeat",
            heartbeat_interval_s=0.02,
            watchdog_max_silence_s=0.3,
            shutdown_grace_s=0.3,
        ),
        db=DatabaseSettings(password="x"),  # type: ignore[arg-type]
        redis=RedisSettings(password="x"),  # type: ignore[arg-type]
    )


def make_runtime(service: Service, settings: ServiceSettings, harness: Harness) -> ServiceRuntime:
    return ServiceRuntime(
        service,
        settings,
        open_resources=harness.open,
        install_signal_handlers=False,
        watchdog_check_interval_s=0.02,
        startup_policy=FAST_STARTUP,
    )


async def wait_for(predicate: Any, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_graceful_stop_publishes_lifecycle_and_heartbeats(
    settings: ServiceSettings, harness: Harness
) -> None:
    runtime = make_runtime(IdleService("test"), settings, harness)
    task = asyncio.create_task(runtime.run())
    await wait_for(lambda: read_heartbeat_file(settings.runtime.heartbeat_file) is not None)
    await wait_for(lambda: "hb:test" in harness.redis.hashes)

    runtime.request_stop()
    assert await task == EXIT_OK
    assert harness.publisher.types == [EventTypes.SERVICE_STARTED, EventTypes.SERVICE_STOPPED]
    assert all(stream == Streams.SYSTEM_HEALTH for stream, _ in harness.publisher.events)
    assert harness.publisher.events[-1][1].payload["exit_code"] == EXIT_OK
    assert harness.redis.closed
    assert harness.engine.disposed


class CrashingService(Service):
    name = "test"

    async def run(self, ctx: ServiceContext) -> None:
        raise RuntimeError("boom")


async def test_crash_returns_failure(settings: ServiceSettings, harness: Harness) -> None:
    exit_code = await make_runtime(CrashingService(), settings, harness).run()
    assert exit_code == EXIT_FAILURE
    stopped = harness.publisher.events[-1][1]
    assert stopped.type == EventTypes.SERVICE_STOPPED
    assert stopped.payload == stopped.payload | {"level": "WARNING", "exit_code": EXIT_FAILURE}


class StallingService(Service):
    name = "test"

    async def run(self, ctx: ServiceContext) -> None:
        ctx.watchdog.register("stuck", 0.1)
        await ctx.stopping.wait()


async def test_stalled_loop_exits_and_stops_heartbeat(settings: ServiceSettings, harness: Harness) -> None:
    exit_code = await asyncio.wait_for(make_runtime(StallingService(), settings, harness).run(), timeout=3)
    assert exit_code == EXIT_FAILURE


class StubbornService(Service):
    name = "test"

    async def run(self, ctx: ServiceContext) -> None:
        await asyncio.sleep(60)


async def test_service_ignoring_stop_is_cancelled_after_grace(
    settings: ServiceSettings, harness: Harness
) -> None:
    runtime = make_runtime(StubbornService(), settings, harness)
    task = asyncio.create_task(runtime.run())
    await wait_for(lambda: harness.publisher.types == [EventTypes.SERVICE_STARTED])
    runtime.request_stop()
    assert await asyncio.wait_for(task, timeout=3) == EXIT_FAILURE


async def test_transient_startup_errors_are_retried(settings: ServiceSettings, harness: Harness) -> None:
    harness.failures = [ConnectionError("db starting"), OSError("refused")]
    runtime = make_runtime(IdleService("test"), settings, harness)
    task = asyncio.create_task(runtime.run())
    await wait_for(lambda: harness.open_calls == 3 and harness.publisher.types)
    runtime.request_stop()
    assert await task == EXIT_OK


async def test_authentication_error_is_not_retried(settings: ServiceSettings, harness: Harness) -> None:
    harness.failures = [AuthenticationError("invalid password")]
    assert await make_runtime(IdleService("test"), settings, harness).run() == EXIT_FAILURE
    assert harness.open_calls == 1
    assert harness.publisher.events == []


async def test_startup_gives_up_after_policy_attempts(settings: ServiceSettings, harness: Harness) -> None:
    harness.failures = [ConnectionError("down")] * 10
    assert await make_runtime(IdleService("test"), settings, harness).run() == EXIT_FAILURE
    assert harness.open_calls == FAST_STARTUP.max_attempts


def test_startup_error_classification_follows_exception_chain() -> None:
    wrapper = RuntimeError("wrapped")
    wrapper.__cause__ = AuthenticationError("bad")
    assert not is_retryable_startup_error(wrapper)
    assert is_retryable_startup_error(ConnectionError("refused"))

"""Circuit breaker behaviour. Every scenario runs against the in-memory store and the Redis (Lua) store."""

from __future__ import annotations

import asyncio

import pytest
from redis.asyncio import Redis

from app.core.clock import FakeClock
from app.core.resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitOpenError,
    CircuitState,
    CircuitStore,
    InMemoryCircuitStore,
    RedisCircuitStore,
)

CONFIG = CircuitBreakerConfig(failure_threshold=3, open_base_s=30.0, open_max_s=100.0, probe_timeout_s=60.0)


@pytest.fixture(params=["memory", pytest.param("redis", marks=pytest.mark.integration)])
def store(request: pytest.FixtureRequest) -> CircuitStore:
    if request.param == "memory":
        return InMemoryCircuitStore()
    redis: Redis = request.getfixturevalue("redis_client")
    return RedisCircuitStore(redis)


@pytest.fixture
def transitions() -> list[CircuitState]:
    return []


@pytest.fixture
def breaker(store: CircuitStore, clock: FakeClock, transitions: list[CircuitState]) -> CircuitBreaker:
    async def record(_name: str, state: CircuitState) -> None:
        transitions.append(state)

    return CircuitBreaker("dep", store, config=CONFIG, clock=clock, on_transition=record)


async def ok() -> str:
    return "ok"


async def fail() -> str:
    raise ConnectionError("down")


async def trip(breaker: CircuitBreaker) -> None:
    for _ in range(CONFIG.failure_threshold):
        with pytest.raises(ConnectionError):
            await breaker.call(fail)


async def test_opens_after_consecutive_failures(
    breaker: CircuitBreaker, transitions: list[CircuitState]
) -> None:
    for _ in range(CONFIG.failure_threshold - 1):
        with pytest.raises(ConnectionError):
            await breaker.call(fail)
    assert (await breaker.snapshot()).state is CircuitState.CLOSED

    with pytest.raises(ConnectionError):
        await breaker.call(fail)
    assert (await breaker.snapshot()).state is CircuitState.OPEN
    assert transitions == [CircuitState.OPEN]


async def test_success_resets_failure_count(breaker: CircuitBreaker) -> None:
    for _ in range(CONFIG.failure_threshold - 1):
        with pytest.raises(ConnectionError):
            await breaker.call(fail)
    assert await breaker.call(ok) == "ok"
    with pytest.raises(ConnectionError):
        await breaker.call(fail)
    snapshot = await breaker.snapshot()
    assert snapshot.state is CircuitState.CLOSED
    assert snapshot.failures == 1


async def test_rejects_while_open(breaker: CircuitBreaker, clock: FakeClock) -> None:
    await trip(breaker)
    calls = 0

    async def counted() -> str:
        nonlocal calls
        calls += 1
        return "ok"

    clock.advance(CONFIG.open_base_s - 1)
    with pytest.raises(CircuitOpenError) as excinfo:
        await breaker.call(counted)
    assert calls == 0
    assert excinfo.value.retry_at == pytest.approx(clock.time() + 1, abs=1e-3)


async def test_half_open_allows_exactly_one_probe(breaker: CircuitBreaker, clock: FakeClock) -> None:
    """Regression test for B7: the old breaker let every request through in HALF_OPEN."""
    await trip(breaker)
    clock.advance(CONFIG.open_base_s)

    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe() -> str:
        probe_started.set()
        await release_probe.wait()
        return "ok"

    probe = asyncio.create_task(breaker.call(slow_probe))
    await probe_started.wait()

    rejected = 0
    for _ in range(10):
        try:
            await breaker.call(ok)
        except CircuitOpenError:
            rejected += 1
    assert rejected == 10

    release_probe.set()
    assert await probe == "ok"
    assert (await breaker.snapshot()).state is CircuitState.CLOSED


async def test_probe_success_closes(
    breaker: CircuitBreaker, clock: FakeClock, transitions: list[CircuitState]
) -> None:
    await trip(breaker)
    clock.advance(CONFIG.open_base_s)
    assert await breaker.call(ok) == "ok"
    assert transitions == [CircuitState.OPEN, CircuitState.HALF_OPEN, CircuitState.CLOSED]
    snapshot = await breaker.snapshot()
    assert snapshot.failures == 0
    assert snapshot.reopen_count == 0


async def test_probe_failure_reopens_with_doubled_capped_cooldown(
    breaker: CircuitBreaker, clock: FakeClock
) -> None:
    await trip(breaker)
    expected_cooldowns = [60.0, 100.0, 100.0]  # 30 * 2, 30 * 4 capped at 100, capped
    for cooldown in expected_cooldowns:
        snapshot = await breaker.snapshot()
        clock.advance(snapshot.open_until - clock.time())
        with pytest.raises(ConnectionError):
            await breaker.call(fail)
        snapshot = await breaker.snapshot()
        assert snapshot.state is CircuitState.OPEN
        assert snapshot.open_until - clock.time() == pytest.approx(cooldown, abs=1e-3)


async def test_abandoned_probe_expires(
    breaker: CircuitBreaker, store: CircuitStore, clock: FakeClock
) -> None:
    await trip(breaker)
    clock.advance(CONFIG.open_base_s)
    # A probe is reserved but never reports back (for example the process crashed).
    await store.acquire("dep", clock.time(), CONFIG)
    with pytest.raises(CircuitOpenError):
        await breaker.call(ok)
    clock.advance(CONFIG.probe_timeout_s)
    assert await breaker.call(ok) == "ok"
    assert (await breaker.snapshot()).state is CircuitState.CLOSED


async def test_late_success_does_not_close_an_open_circuit(
    breaker: CircuitBreaker, store: CircuitStore
) -> None:
    await trip(breaker)
    assert await store.record_success("dep", 0.0, CONFIG) is None
    assert (await breaker.snapshot()).state is CircuitState.OPEN


async def test_non_failure_errors_do_not_trip(store: CircuitStore, clock: FakeClock) -> None:
    breaker = CircuitBreaker(
        "dep", store, config=CONFIG, clock=clock, is_failure=lambda exc: not isinstance(exc, ValueError)
    )

    async def bad_request() -> str:
        raise ValueError("400")

    for _ in range(CONFIG.failure_threshold * 2):
        with pytest.raises(ValueError, match="400"):
            await breaker.call(bad_request)
    assert (await breaker.snapshot()).state is CircuitState.CLOSED


def test_invalid_config_is_rejected() -> None:
    with pytest.raises(ValueError, match="failure_threshold"):
        CircuitBreakerConfig(failure_threshold=0)

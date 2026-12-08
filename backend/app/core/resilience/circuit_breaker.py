"""Circuit breaker whose state can be shared across processes through Redis.

CLOSED: calls pass. After ``failure_threshold`` consecutive failures the circuit opens.
OPEN: calls are rejected until the cooldown ends. The cooldown starts at ``open_base_s`` and doubles each
time a probe fails, up to ``open_max_s``.
HALF_OPEN: exactly one probe call is allowed. Probe success closes the circuit; probe failure re-opens it.
A probe that never reports back (process crash, cancellation) expires after ``probe_timeout_s`` and the
next caller becomes the probe.

The previous implementation let every request through in HALF_OPEN (bug B7). Here the probe slot is
reserved atomically: in-process by the event loop, across processes by a Redis Lua script.

The in-memory transition functions and the Lua scripts implement the same state machine; the test suite
runs the same scenarios against both stores.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

import structlog

from app.core.clock import Clock, SystemClock

if TYPE_CHECKING:
    from redis.asyncio import Redis

log = structlog.get_logger(__name__)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class Decision(StrEnum):
    ALLOW = "allow"
    PROBE = "probe"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class CircuitBreakerConfig:
    failure_threshold: int = 5
    open_base_s: float = 30.0
    open_max_s: float = 600.0
    probe_timeout_s: float = 60.0
    state_ttl_s: int = 86_400

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if self.open_base_s <= 0 or self.open_max_s < self.open_base_s:
            raise ValueError("require 0 < open_base_s <= open_max_s")
        if self.probe_timeout_s <= 0:
            raise ValueError("probe_timeout_s must be positive")

    def cooldown(self, reopen_count: int) -> float:
        return float(min(self.open_max_s, self.open_base_s * 2**reopen_count))


@dataclass(slots=True)
class CircuitRecord:
    state: CircuitState = CircuitState.CLOSED
    failures: int = 0
    open_until: float = 0.0
    reopen_count: int = 0
    probe_until: float = 0.0


@dataclass(frozen=True, slots=True)
class AcquireResult:
    decision: Decision
    retry_at: float = 0.0
    transitioned_to: CircuitState | None = None


class CircuitOpenError(Exception):
    def __init__(self, name: str, retry_at: float) -> None:
        super().__init__(f"circuit {name!r} is open; retry after epoch {retry_at:.0f}")
        self.name = name
        self.retry_at = retry_at


# --- Pure state transitions (mirrored by the Lua scripts below) -----------------------------------------


def acquire_transition(record: CircuitRecord, now: float, config: CircuitBreakerConfig) -> AcquireResult:
    if record.state is CircuitState.CLOSED:
        return AcquireResult(Decision.ALLOW)
    if record.state is CircuitState.OPEN:
        if now < record.open_until:
            return AcquireResult(Decision.REJECT, retry_at=record.open_until)
        record.state = CircuitState.HALF_OPEN
        record.probe_until = now + config.probe_timeout_s
        return AcquireResult(Decision.PROBE, transitioned_to=CircuitState.HALF_OPEN)
    if now < record.probe_until:
        return AcquireResult(Decision.REJECT, retry_at=record.probe_until)
    record.probe_until = now + config.probe_timeout_s
    return AcquireResult(Decision.PROBE)


def success_transition(record: CircuitRecord) -> CircuitState | None:
    if record.state is CircuitState.OPEN:
        # A call that started before the circuit opened. It does not prove recovery.
        return None
    was_half_open = record.state is CircuitState.HALF_OPEN
    record.state = CircuitState.CLOSED
    record.failures = 0
    record.reopen_count = 0
    record.open_until = 0.0
    record.probe_until = 0.0
    return CircuitState.CLOSED if was_half_open else None


def failure_transition(
    record: CircuitRecord, now: float, config: CircuitBreakerConfig
) -> CircuitState | None:
    if record.state is CircuitState.OPEN:
        return None
    if record.state is CircuitState.HALF_OPEN:
        record.reopen_count += 1
        record.state = CircuitState.OPEN
        record.open_until = now + config.cooldown(record.reopen_count)
        record.probe_until = 0.0
        return CircuitState.OPEN
    record.failures += 1
    if record.failures >= config.failure_threshold:
        record.state = CircuitState.OPEN
        record.open_until = now + config.cooldown(record.reopen_count)
        return CircuitState.OPEN
    return None


# --- Stores ------------------------------------------------------------------------------------------------


class CircuitStore(Protocol):
    async def acquire(self, name: str, now: float, config: CircuitBreakerConfig) -> AcquireResult: ...

    async def record_success(
        self, name: str, now: float, config: CircuitBreakerConfig
    ) -> CircuitState | None: ...

    async def record_failure(
        self, name: str, now: float, config: CircuitBreakerConfig
    ) -> CircuitState | None: ...

    async def snapshot(self, name: str) -> CircuitRecord: ...


class InMemoryCircuitStore:
    """Single-process store. Each method runs without awaiting, so the event loop makes it atomic."""

    def __init__(self) -> None:
        self._records: dict[str, CircuitRecord] = {}

    def _record(self, name: str) -> CircuitRecord:
        return self._records.setdefault(name, CircuitRecord())

    async def acquire(self, name: str, now: float, config: CircuitBreakerConfig) -> AcquireResult:
        return acquire_transition(self._record(name), now, config)

    async def record_success(
        self, name: str, now: float, config: CircuitBreakerConfig
    ) -> CircuitState | None:
        return success_transition(self._record(name))

    async def record_failure(
        self, name: str, now: float, config: CircuitBreakerConfig
    ) -> CircuitState | None:
        return failure_transition(self._record(name), now, config)

    async def snapshot(self, name: str) -> CircuitRecord:
        record = self._record(name)
        return CircuitRecord(
            record.state, record.failures, record.open_until, record.reopen_count, record.probe_until
        )


_LUA_ACQUIRE = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local probe_timeout = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])
local state = redis.call('HGET', key, 'state') or 'closed'
if state == 'closed' then
  return {'allow', '0', ''}
end
if state == 'open' then
  local open_until = tonumber(redis.call('HGET', key, 'open_until') or '0')
  if now < open_until then
    return {'reject', tostring(open_until), ''}
  end
  redis.call('HSET', key, 'state', 'half_open', 'probe_until', tostring(now + probe_timeout))
  redis.call('EXPIRE', key, ttl)
  return {'probe', '0', 'half_open'}
end
local probe_until = tonumber(redis.call('HGET', key, 'probe_until') or '0')
if now < probe_until then
  return {'reject', tostring(probe_until), ''}
end
redis.call('HSET', key, 'probe_until', tostring(now + probe_timeout))
redis.call('EXPIRE', key, ttl)
return {'probe', '0', ''}
"""

_LUA_SUCCESS = """
local key = KEYS[1]
local ttl = tonumber(ARGV[1])
local state = redis.call('HGET', key, 'state') or 'closed'
if state == 'open' then
  return ''
end
redis.call('HSET', key, 'state', 'closed', 'failures', '0', 'reopen_count', '0',
           'open_until', '0', 'probe_until', '0')
redis.call('EXPIRE', key, ttl)
if state == 'half_open' then
  return 'closed'
end
return ''
"""

_LUA_FAILURE = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local threshold = tonumber(ARGV[2])
local base = tonumber(ARGV[3])
local max_cooldown = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])
local state = redis.call('HGET', key, 'state') or 'closed'
if state == 'open' then
  return ''
end
local reopen = tonumber(redis.call('HGET', key, 'reopen_count') or '0')
if state == 'half_open' then
  reopen = reopen + 1
  local cooldown = math.min(max_cooldown, base * (2 ^ reopen))
  redis.call('HSET', key, 'state', 'open', 'open_until', tostring(now + cooldown),
             'reopen_count', tostring(reopen), 'probe_until', '0')
  redis.call('EXPIRE', key, ttl)
  return 'open'
end
local failures = tonumber(redis.call('HGET', key, 'failures') or '0') + 1
if failures >= threshold then
  local cooldown = math.min(max_cooldown, base * (2 ^ reopen))
  redis.call('HSET', key, 'state', 'open', 'failures', tostring(failures),
             'open_until', tostring(now + cooldown))
  redis.call('EXPIRE', key, ttl)
  return 'open'
end
redis.call('HSET', key, 'failures', tostring(failures))
redis.call('EXPIRE', key, ttl)
return ''
"""


class RedisCircuitStore:
    """Store shared by every process that uses the same Redis. Keys: ``cb:<name>``."""

    def __init__(self, redis: Redis, *, key_prefix: str = "cb:") -> None:
        self._redis = redis
        self._prefix = key_prefix
        self._acquire = redis.register_script(_LUA_ACQUIRE)
        self._success = redis.register_script(_LUA_SUCCESS)
        self._failure = redis.register_script(_LUA_FAILURE)

    def key(self, name: str) -> str:
        return f"{self._prefix}{name}"

    async def acquire(self, name: str, now: float, config: CircuitBreakerConfig) -> AcquireResult:
        decision, retry_at, transition = await self._acquire(
            keys=[self.key(name)], args=[repr(now), repr(config.probe_timeout_s), config.state_ttl_s]
        )
        return AcquireResult(
            Decision(decision), float(retry_at), CircuitState(transition) if transition else None
        )

    async def record_success(
        self, name: str, now: float, config: CircuitBreakerConfig
    ) -> CircuitState | None:
        result = await self._success(keys=[self.key(name)], args=[config.state_ttl_s])
        return CircuitState(result) if result else None

    async def record_failure(
        self, name: str, now: float, config: CircuitBreakerConfig
    ) -> CircuitState | None:
        result = await self._failure(
            keys=[self.key(name)],
            args=[
                repr(now),
                config.failure_threshold,
                repr(config.open_base_s),
                repr(config.open_max_s),
                config.state_ttl_s,
            ],
        )
        return CircuitState(result) if result else None

    async def snapshot(self, name: str) -> CircuitRecord:
        data = await self._redis.hgetall(self.key(name))
        if not data:
            return CircuitRecord()
        return CircuitRecord(
            state=CircuitState(str(data.get("state", "closed"))),
            failures=int(data.get("failures", 0)),
            open_until=float(data.get("open_until", 0)),
            reopen_count=int(data.get("reopen_count", 0)),
            probe_until=float(data.get("probe_until", 0)),
        )


# --- Breaker -----------------------------------------------------------------------------------------------

TransitionCallback = Callable[[str, CircuitState], Awaitable[None]]


def _always_failure(_exc: Exception) -> bool:
    return True


class CircuitBreaker:
    """Guard calls to one dependency (for example ``binance.rest``)."""

    def __init__(
        self,
        name: str,
        store: CircuitStore,
        *,
        config: CircuitBreakerConfig | None = None,
        clock: Clock | None = None,
        is_failure: Callable[[Exception], bool] = _always_failure,
        on_transition: TransitionCallback | None = None,
    ) -> None:
        self.name = name
        self._store = store
        self._config = config or CircuitBreakerConfig()
        self._clock = clock or SystemClock()
        self._is_failure = is_failure
        self._on_transition = on_transition

    async def call[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        acquired = await self._store.acquire(self.name, self._clock.time(), self._config)
        await self._notify(acquired.transitioned_to)
        if acquired.decision is Decision.REJECT:
            raise CircuitOpenError(self.name, acquired.retry_at)
        try:
            result = await operation()
        except Exception as exc:
            if self._is_failure(exc):
                transition = await self._store.record_failure(self.name, self._clock.time(), self._config)
            else:
                # The dependency answered (for example a validation error), so it is reachable.
                transition = await self._store.record_success(self.name, self._clock.time(), self._config)
            await self._notify(transition)
            raise
        await self._notify(await self._store.record_success(self.name, self._clock.time(), self._config))
        return result

    async def snapshot(self) -> CircuitRecord:
        return await self._store.snapshot(self.name)

    async def _notify(self, transition: CircuitState | None) -> None:
        if transition is None:
            return
        if transition is CircuitState.OPEN:
            log.warning("circuit opened", circuit=self.name)
        else:
            log.info("circuit state changed", circuit=self.name, state=transition.value)
        if self._on_transition is not None:
            await self._on_transition(self.name, transition)

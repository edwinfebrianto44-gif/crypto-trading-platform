"""Token-bucket rate limiter, in-memory or shared across processes through Redis.

A bucket holds up to ``capacity`` tokens and refills at ``refill_per_s``. Each request costs one or more
tokens (Binance REST weights, for example). The Redis variant runs the refill-and-take step in a Lua
script so concurrent processes cannot overspend a shared API budget.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from app.core.clock import Clock, SystemClock

if TYPE_CHECKING:
    from redis.asyncio import Redis


@dataclass(frozen=True, slots=True)
class TokenBucketConfig:
    capacity: float
    refill_per_s: float

    def __post_init__(self) -> None:
        if self.capacity <= 0 or self.refill_per_s <= 0:
            raise ValueError("capacity and refill_per_s must be positive")

    @property
    def full_refill_s(self) -> float:
        return self.capacity / self.refill_per_s


class RateLimitTimeoutError(Exception):
    def __init__(self, key: str, wait_s: float) -> None:
        super().__init__(f"rate limit {key!r} would require waiting {wait_s:.2f}s")
        self.key = key
        self.wait_s = wait_s


class BucketStore(Protocol):
    async def take(self, key: str, cost: float, now: float, config: TokenBucketConfig) -> float:
        """Take ``cost`` tokens and return 0.0, or take nothing and return the seconds to wait."""
        ...


def take_tokens(
    tokens: float | None, updated_at: float | None, cost: float, now: float, config: TokenBucketConfig
) -> tuple[float, float, float]:
    """Return ``(tokens_after, updated_at_after, wait_s)``. Mirrors the Lua script below."""
    if tokens is None or updated_at is None:
        tokens, updated_at = config.capacity, now
    if now > updated_at:
        tokens = min(config.capacity, tokens + (now - updated_at) * config.refill_per_s)
    updated_at = max(updated_at, now)
    if tokens >= cost:
        return tokens - cost, updated_at, 0.0
    return tokens, updated_at, (cost - tokens) / config.refill_per_s


class InMemoryBucketStore:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}

    async def take(self, key: str, cost: float, now: float, config: TokenBucketConfig) -> float:
        tokens, updated_at = self._buckets.get(key, (None, None))
        tokens, updated_at, wait_s = take_tokens(tokens, updated_at, cost, now, config)
        self._buckets[key] = (tokens, updated_at)
        return wait_s


# Lua numbers returned to Redis are truncated to integers, so the wait is returned in whole milliseconds.
_LUA_TAKE = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])
if tokens == nil or ts == nil then
  tokens = capacity
  ts = now
end
if now > ts then
  tokens = math.min(capacity, tokens + (now - ts) * rate)
  ts = now
end
local wait_ms = 0
if tokens >= cost then
  tokens = tokens - cost
else
  wait_ms = math.ceil((cost - tokens) / rate * 1000)
end
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(ts))
redis.call('PEXPIRE', key, math.ceil(capacity / rate * 1000) + 1000)
return wait_ms
"""


class RedisBucketStore:
    """Buckets shared by every process that uses the same Redis. Keys: ``rl:<key>``."""

    def __init__(self, redis: Redis, *, key_prefix: str = "rl:") -> None:
        self._prefix = key_prefix
        self._take = redis.register_script(_LUA_TAKE)

    async def take(self, key: str, cost: float, now: float, config: TokenBucketConfig) -> float:
        wait_ms = await self._take(
            keys=[f"{self._prefix}{key}"],
            args=[repr(config.capacity), repr(config.refill_per_s), repr(now), repr(cost)],
        )
        return int(wait_ms) / 1000.0


class TokenBucket:
    def __init__(
        self, key: str, store: BucketStore, config: TokenBucketConfig, *, clock: Clock | None = None
    ) -> None:
        self.key = key
        self._store = store
        self._config = config
        self._clock = clock or SystemClock()

    async def try_acquire(self, cost: float = 1.0) -> float:
        """Take tokens without waiting. Returns 0.0 on success, otherwise the seconds to wait."""
        self._check_cost(cost)
        return await self._store.take(self.key, cost, self._clock.time(), self._config)

    async def acquire(self, cost: float = 1.0, *, max_wait_s: float | None = None) -> float:
        """Wait until tokens are available and take them. Returns the total time waited."""
        self._check_cost(cost)
        waited = 0.0
        while True:
            wait_s = await self._store.take(self.key, cost, self._clock.time(), self._config)
            if wait_s <= 0:
                return waited
            if max_wait_s is not None and waited + wait_s > max_wait_s:
                raise RateLimitTimeoutError(self.key, waited + wait_s)
            # Round up so a retry never arrives a moment before the tokens exist.
            wait_s = math.ceil(wait_s * 1000) / 1000
            await self._clock.sleep(wait_s)
            waited += wait_s

    def _check_cost(self, cost: float) -> None:
        if cost <= 0:
            raise ValueError("cost must be positive")
        if cost > self._config.capacity:
            raise ValueError(f"cost {cost} exceeds bucket capacity {self._config.capacity}")

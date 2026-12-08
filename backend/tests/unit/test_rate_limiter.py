"""Token bucket behaviour against the in-memory store and the Redis (Lua) store."""

from __future__ import annotations

import pytest
from redis.asyncio import Redis

from app.core.clock import FakeClock
from app.core.resilience.rate_limiter import (
    BucketStore,
    InMemoryBucketStore,
    RateLimitTimeoutError,
    RedisBucketStore,
    TokenBucket,
    TokenBucketConfig,
)

CONFIG = TokenBucketConfig(capacity=10, refill_per_s=2)


@pytest.fixture(params=["memory", pytest.param("redis", marks=pytest.mark.integration)])
def store(request: pytest.FixtureRequest) -> BucketStore:
    if request.param == "memory":
        return InMemoryBucketStore()
    redis: Redis = request.getfixturevalue("redis_client")
    return RedisBucketStore(redis)


@pytest.fixture
def bucket(store: BucketStore, clock: FakeClock) -> TokenBucket:
    return TokenBucket("binance.rest", store, CONFIG, clock=clock)


async def test_allows_burst_up_to_capacity(bucket: TokenBucket) -> None:
    for _ in range(10):
        assert await bucket.try_acquire() == 0.0
    assert await bucket.try_acquire() == pytest.approx(0.5, abs=1e-3)


async def test_weighted_cost_and_refill(bucket: TokenBucket, clock: FakeClock) -> None:
    assert await bucket.try_acquire(cost=8) == 0.0
    assert await bucket.try_acquire(cost=5) == pytest.approx(1.5, abs=1e-3)
    clock.advance(1.5)
    assert await bucket.try_acquire(cost=5) == 0.0


async def test_refill_never_exceeds_capacity(bucket: TokenBucket, clock: FakeClock) -> None:
    assert await bucket.try_acquire(cost=10) == 0.0
    clock.advance(3600)
    assert await bucket.try_acquire(cost=10) == 0.0
    assert await bucket.try_acquire(cost=1) > 0


async def test_acquire_waits_for_tokens(bucket: TokenBucket, clock: FakeClock) -> None:
    await bucket.acquire(cost=10)
    waited = await bucket.acquire(cost=4)
    assert waited == pytest.approx(2.0, abs=1e-3)
    assert sum(clock.sleeps) == pytest.approx(2.0, abs=1e-3)


async def test_acquire_respects_max_wait(bucket: TokenBucket) -> None:
    await bucket.acquire(cost=10)
    with pytest.raises(RateLimitTimeoutError):
        await bucket.acquire(cost=10, max_wait_s=1.0)


async def test_buckets_are_independent(store: BucketStore, clock: FakeClock) -> None:
    first = TokenBucket("a", store, CONFIG, clock=clock)
    second = TokenBucket("b", store, CONFIG, clock=clock)
    await first.acquire(cost=10)
    assert await second.try_acquire(cost=10) == 0.0


@pytest.mark.parametrize("cost", [0, -1, 11])
async def test_invalid_cost_is_rejected(bucket: TokenBucket, cost: float) -> None:
    with pytest.raises(ValueError, match="cost"):
        await bucket.try_acquire(cost=cost)

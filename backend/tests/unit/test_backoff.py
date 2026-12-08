from __future__ import annotations

import random

import pytest

from app.core.clock import FakeClock
from app.core.resilience.backoff import BackoffPolicy, RetryExhaustedError, TransientError, retry_async


class Flaky:
    def __init__(self, failures: list[Exception]) -> None:
        self.failures = failures
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return "ok"


def test_full_jitter_stays_within_exponential_ceiling() -> None:
    policy = BackoffPolicy(base_s=1.0, cap_s=8.0)
    rng = random.Random(42)
    for failures, ceiling in [(1, 1.0), (2, 2.0), (3, 4.0), (4, 8.0), (10, 8.0)]:
        delays = [policy.delay(failures, rng) for _ in range(200)]
        assert all(0.0 <= d <= ceiling for d in delays)
        assert max(delays) > ceiling * 0.8


@pytest.mark.parametrize("kwargs", [{"base_s": 0}, {"base_s": 10, "cap_s": 5}, {"max_attempts": 0}])
def test_invalid_policy_is_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        BackoffPolicy(**kwargs)  # type: ignore[arg-type]


async def test_retries_transient_errors_then_succeeds(clock: FakeClock) -> None:
    operation = Flaky([TransientError("503"), ConnectionError("reset")])
    result = await retry_async(
        operation,
        policy=BackoffPolicy(max_attempts=3),
        operation_name="op",
        clock=clock,
        rng=random.Random(1),
    )
    assert result == "ok"
    assert operation.calls == 3
    assert len(clock.sleeps) == 2


async def test_non_retryable_error_is_raised_immediately(clock: FakeClock) -> None:
    operation = Flaky([ValueError("bad request")])
    with pytest.raises(ValueError, match="bad request"):
        await retry_async(operation, policy=BackoffPolicy(), operation_name="op", clock=clock)
    assert operation.calls == 1
    assert clock.sleeps == []


async def test_gives_up_after_max_attempts(clock: FakeClock) -> None:
    operation = Flaky([TimeoutError()] * 5)
    with pytest.raises(RetryExhaustedError) as excinfo:
        await retry_async(operation, policy=BackoffPolicy(max_attempts=3), operation_name="op", clock=clock)
    assert excinfo.value.attempts == 3
    assert isinstance(excinfo.value.last_error, TimeoutError)
    assert operation.calls == 3


async def test_retry_after_is_honoured(clock: FakeClock) -> None:
    operation = Flaky([TransientError("429", retry_after_s=42.0)])
    await retry_async(
        operation, policy=BackoffPolicy(base_s=1.0, cap_s=2.0), operation_name="op", clock=clock
    )
    assert clock.sleeps == [42.0]


async def test_retry_after_beyond_limit_gives_up(clock: FakeClock) -> None:
    operation = Flaky([TransientError("429", retry_after_s=3600.0)])
    with pytest.raises(RetryExhaustedError):
        await retry_async(
            operation, policy=BackoffPolicy(max_retry_after_s=300.0), operation_name="op", clock=clock
        )
    assert clock.sleeps == []

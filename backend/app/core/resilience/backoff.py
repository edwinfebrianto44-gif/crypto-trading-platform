"""Retry with exponential backoff, full jitter, and server-provided ``Retry-After`` delays."""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog

from app.core.clock import Clock, SystemClock

log = structlog.get_logger(__name__)


class TransientError(Exception):
    """A failure worth retrying. ``retry_after_s`` carries a server delay such as HTTP Retry-After."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class RetryExhaustedError(Exception):
    def __init__(self, operation: str, attempts: int, last_error: Exception) -> None:
        super().__init__(f"{operation} failed after {attempts} attempt(s): {last_error!r}")
        self.operation = operation
        self.attempts = attempts
        self.last_error = last_error


def default_is_retryable(exc: Exception) -> bool:
    return isinstance(exc, TransientError | ConnectionError | TimeoutError)


@dataclass(frozen=True, slots=True)
class BackoffPolicy:
    base_s: float = 1.0
    cap_s: float = 60.0
    max_attempts: int = 5
    # A server asking us to wait longer than this is treated as unavailable.
    max_retry_after_s: float = 300.0

    def __post_init__(self) -> None:
        if self.base_s <= 0 or self.cap_s < self.base_s:
            raise ValueError("require 0 < base_s <= cap_s")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")

    def delay(self, failures: int, rng: random.Random) -> float:
        """Full-jitter delay after the ``failures``-th consecutive failure (1-based)."""
        if failures < 1:
            raise ValueError("failures must be >= 1")
        ceiling = min(self.cap_s, self.base_s * 2 ** (failures - 1))
        return rng.uniform(0.0, ceiling)


async def retry_async[T](
    operation: Callable[[], Awaitable[T]],
    *,
    policy: BackoffPolicy,
    operation_name: str,
    is_retryable: Callable[[Exception], bool] = default_is_retryable,
    clock: Clock | None = None,
    rng: random.Random | None = None,
) -> T:
    """Run ``operation`` until it succeeds, fails with a non-retryable error, or attempts run out."""
    clock = clock or SystemClock()
    # Jitter only spreads retries over time; it has no security purpose.
    rng = rng or random.Random()  # noqa: S311
    attempt = 0
    while True:
        attempt += 1
        try:
            return await operation()
        except Exception as exc:
            if not is_retryable(exc):
                raise
            if attempt >= policy.max_attempts:
                raise RetryExhaustedError(operation_name, attempt, exc) from exc
            delay = policy.delay(attempt, rng)
            retry_after = exc.retry_after_s if isinstance(exc, TransientError) else None
            if retry_after is not None:
                if retry_after > policy.max_retry_after_s:
                    raise RetryExhaustedError(operation_name, attempt, exc) from exc
                delay = max(delay, retry_after)
            log.warning(
                "retrying after failure",
                operation=operation_name,
                attempt=attempt,
                max_attempts=policy.max_attempts,
                delay_s=round(delay, 3),
                error=f"{type(exc).__name__}: {exc}",
            )
            await clock.sleep(delay)

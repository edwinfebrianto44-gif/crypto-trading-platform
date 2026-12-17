"""Gemini request budget (SPEC §B.8): at most ``daily`` requests per UTC day and ``per_minute`` per minute.

Every HTTP request counts, retries included. The daily count comes from ``llm_calls`` through ``count_today``,
so it survives Redis and service restarts; requests this process reserved but has not recorded yet are added,
so concurrent callers cannot overspend. The minute limit is a token bucket (Redis-backed in the services, so
the news and bot services share one budget) with capacity 1 and ``per_minute / 60`` tokens per second:
requests are at least ``60 / per_minute`` seconds apart and no 60-second window holds more than
``per_minute``. A bucket holding ``per_minute`` tokens would allow almost twice that in its first minute.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Final, Literal

from app.core.resilience.rate_limiter import (
    BucketStore,
    RateLimitTimeoutError,
    TokenBucket,
    TokenBucketConfig,
)

if TYPE_CHECKING:
    from app.core.clock import Clock
    from app.core.config import LlmSettings

BUCKET_KEY: Final = "llm:gemini"
# llm_calls statuses that are not HTTP requests; ``count_today`` must leave them out.
NOT_COUNTED_STATUSES: Final = frozenset({"budget_exhausted"})


class BudgetExhausted(Exception):  # noqa: N818 - name fixed by SPEC §D.3
    """No request may be sent now: ``limit`` is "daily" (until 00:00 UTC) or "per_minute"."""

    def __init__(self, limit: Literal["daily", "per_minute"], detail: str) -> None:
        super().__init__(detail)
        self.limit = limit


def minute_bucket(store: BucketStore, per_minute: int, *, clock: Clock, key: str = BUCKET_KEY) -> TokenBucket:
    """The per-minute bucket described in the module docstring."""
    if per_minute < 1:
        raise ValueError("per_minute must be >= 1")
    return TokenBucket(
        key, store, TokenBucketConfig(capacity=1.0, refill_per_s=per_minute / 60.0), clock=clock
    )


def utc_day_start(now: datetime) -> datetime:
    """00:00 UTC of the UTC day of ``now``: ``count_today`` counts ``llm_calls`` rows from this moment."""
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


class LlmBudget:
    """Shared by every purpose (news_batch, nl_parse). ``count_today`` returns the number of ``llm_calls``
    rows with ``called_at >= utc_day_start(now)`` and a status outside ``NOT_COUNTED_STATUSES``; a call's row
    must be written before ``release(recorded=True)``.

    Across processes the daily limit can only be overrun by requests that are in flight in another process
    at the same moment (their rows are not written yet)."""

    def __init__(
        self,
        *,
        daily: int,
        per_minute: TokenBucket,
        count_today: Callable[[], Awaitable[int]],
        clock: Clock,
    ) -> None:
        if daily < 1:
            raise ValueError("daily must be >= 1")
        self._daily = daily
        self._minute = per_minute
        self._count_today = count_today
        self._clock = clock
        self._lock = asyncio.Lock()
        self._day = self._today()
        self._in_flight = 0
        self._unrecorded = 0

    @property
    def clock(self) -> Clock:
        return self._clock

    @property
    def daily(self) -> int:
        return self._daily

    async def used_today(self) -> int:
        """Requests counted against today's budget, including reserved and unrecorded ones."""
        self._roll_day()
        return await self._count_today() + self._in_flight + self._unrecorded

    async def acquire(self, *, max_wait_s: float | None = None) -> None:
        """Reserve one request, waiting for the minute bucket at most ``max_wait_s`` (None: as long as
        needed). Raises ``BudgetExhausted``. Every successful call must be followed by ``release``."""
        # Cheap check first, so a caller never waits for a minute token on a day that is used up.
        await self._check_daily()
        try:
            await self._minute.acquire(max_wait_s=max_wait_s)
        except RateLimitTimeoutError as exc:
            raise BudgetExhausted(
                "per_minute", f"per-minute budget: next request possible in {exc.wait_s:.1f} s"
            ) from None
        async with self._lock:
            await self._check_daily()
            self._in_flight += 1

    def release(self, *, recorded: bool) -> None:
        """End a reservation. ``recorded=False`` (the row could not be written, or the request was abandoned)
        keeps it counted in this process until the UTC day ends."""
        self._in_flight = max(0, self._in_flight - 1)
        if not recorded:
            self._unrecorded += 1

    async def _check_daily(self) -> None:
        used = await self.used_today()
        if used >= self._daily:
            raise BudgetExhausted("daily", f"daily budget used: {used}/{self._daily} requests")

    def _today(self) -> date:
        return self._clock.now().astimezone(UTC).date()

    def _roll_day(self) -> None:
        # Requests in flight at midnight stay counted until released: too many rather than too few.
        today = self._today()
        if today != self._day:
            self._day = today
            self._unrecorded = 0


def budget_from_settings(
    settings: LlmSettings,
    *,
    store: BucketStore,
    count_today: Callable[[], Awaitable[int]],
    clock: Clock,
) -> LlmBudget:
    """``GEMINI_DAILY_BUDGET`` and ``GEMINI_PER_MINUTE``; pass a ``RedisBucketStore`` in the services."""
    return LlmBudget(
        daily=settings.daily_budget,
        per_minute=minute_bucket(store, settings.per_minute, clock=clock),
        count_today=count_today,
        clock=clock,
    )

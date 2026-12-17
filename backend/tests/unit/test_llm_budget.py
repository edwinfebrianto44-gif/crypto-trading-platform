"""Gemini budget: never more than ``daily`` requests per UTC day or ``per_minute`` in any 60 seconds, across
waiting callers, concurrent callers, restarts, unrecorded requests and retries through the adapter."""

from __future__ import annotations

import asyncio
import itertools
import json
import random
from collections import Counter
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.clock import FakeClock
from app.core.config import LlmSettings
from app.core.resilience.rate_limiter import InMemoryBucketStore
from app.llm.budget import (
    NOT_COUNTED_STATUSES,
    BudgetExhausted,
    budget_from_settings,
    minute_bucket,
    utc_day_start,
)
from app.llm.gemini import call_json
from app.llm.schemas import CallStatus, LlmCallRecord
from tests.unit.test_llm_gemini import (
    MODEL,
    CallLog,
    FakeGemini,
    make_budget,
    make_client,
    reply_error,
    reply_ok,
)

START = datetime(2026, 12, 20, 23, 0, tzinfo=UTC)  # one hour before a UTC day boundary


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(START)


def row(at: datetime, status: CallStatus = "ok") -> LlmCallRecord:
    return LlmCallRecord(
        called_at=at,
        purpose="news_batch",
        model=MODEL,
        items=25,
        prompt_tokens=None,
        output_tokens=None,
        status=status,
        latency_ms=None,
        error=None,
    )


def max_in_window(times: list[datetime], seconds: float) -> int:
    """Most events inside any half-open window [t, t + seconds)."""
    ordered = sorted(times)
    best = 0
    end = 0
    for start, at in enumerate(ordered):
        end = max(end, start)
        while end < len(ordered) and ordered[end] < at + timedelta(seconds=seconds):
            end += 1
        best = max(best, end - start)
    return best


def at_seconds(*seconds: float) -> list[datetime]:
    return [START + timedelta(seconds=s) for s in seconds]


def test_window_helper_and_day_start() -> None:
    # [30 s, 90 s) holds 30, 59.9, 60 and 61.
    assert max_in_window(at_seconds(0, 30, 59.9, 60, 61), 60) == 4
    # Half-open: an event exactly 60 s after another is in the next window.
    assert max_in_window(at_seconds(0, 59.9, 60), 60) == 2
    assert max_in_window(at_seconds(0, 6, 12, 18, 24, 30, 36, 42, 48, 54, 60), 60) == 10
    assert max_in_window([], 60) == 0
    assert utc_day_start(datetime(2026, 12, 21, 5, 0, tzinfo=UTC)) == datetime(2026, 12, 21, tzinfo=UTC)
    assert "budget_exhausted" in NOT_COUNTED_STATUSES


async def test_the_minute_bucket_never_allows_more_than_per_minute_in_60_seconds(clock: FakeClock) -> None:
    """Random arrivals, no waiting. Only the upper bound is a property of the bucket: how close the grants
    come to it depends on the arrival times (a grant needs a whole token at an arrival)."""
    log = CallLog(clock)
    budget = make_budget(clock, log, daily=10_000, per_minute=10)
    rng = random.Random(20261220)
    granted: list[datetime] = []
    refusals: Counter[str] = Counter()
    for _ in range(1000):
        clock.advance(rng.choice([0.0, 0.05, 0.5, 1.0, 2.5, 7.0]))
        try:
            await budget.acquire(max_wait_s=0)
        except BudgetExhausted as exc:
            refusals[exc.limit] += 1
            continue
        granted.append(clock.now())
        budget.release(recorded=True)
    assert max_in_window(granted, 60) <= 10
    assert max(Counter(at.replace(second=0, microsecond=0) for at in granted).values()) <= 10
    assert set(refusals) == {"per_minute"}
    assert len(granted) > 100


async def test_steady_attempts_reach_but_never_pass_the_minute_limit(clock: FakeClock) -> None:
    """Attempts every 0.5 s against 30 a minute (0.5 token/s): exact arithmetic, so the grants are exactly
    2 s apart and every 60-second window holds the full limit, never more."""
    budget = make_budget(clock, CallLog(clock), daily=10_000, per_minute=30)
    granted: list[datetime] = []
    for _ in range(1200):  # 10 minutes
        try:
            await budget.acquire(max_wait_s=0)
        except BudgetExhausted:
            pass
        else:
            granted.append(clock.now())
            budget.release(recorded=True)
        clock.advance(0.5)
    assert len(granted) == 300
    assert max_in_window(granted, 60) == 30
    assert {(b - a).total_seconds() for a, b in itertools.pairwise(granted)} == {2.0}


async def test_1000_waiting_attempts_never_exceed_300_a_day_or_10_a_minute(clock: FakeClock) -> None:
    log = CallLog(clock)
    budget = make_budget(clock, log, daily=300, per_minute=10)
    sent: list[datetime] = []
    refusals: Counter[str] = Counter()
    for _ in range(1000):
        try:
            await budget.acquire()  # waits for minute tokens on the fake clock
        except BudgetExhausted as exc:
            refusals[exc.limit] += 1
            clock.advance(30)
            continue
        sent.append(clock.now())
        await log.record(row(clock.now()))
        budget.release(recorded=True)
    per_day = Counter(at.date() for at in sent)
    # 300 on the first day, refusals until 00:00 UTC, then a fresh 300.
    assert per_day == {START.date(): 300, (START + timedelta(days=1)).date(): 300}
    assert refusals == {"daily": 400}
    assert max_in_window(sent, 60) <= 10
    # Waiting callers use the minute limit fully (one request every 6 s).
    assert max_in_window(sent, 60) == 10


async def test_a_restarted_process_continues_from_the_recorded_count(clock: FakeClock) -> None:
    log = CallLog(clock)
    first = make_budget(clock, log, daily=5)
    for _ in range(3):
        await first.acquire()
        await log.record(row(clock.now()))
        first.release(recorded=True)
    # A new process (new bucket, new counters) reads the same llm_calls rows.
    second = make_budget(clock, log, daily=5)
    for _ in range(2):
        await second.acquire()
        await log.record(row(clock.now()))
        second.release(recorded=True)
    with pytest.raises(BudgetExhausted) as caught:
        await second.acquire()
    assert caught.value.limit == "daily"
    assert await log.count_today() == 5


async def test_concurrent_callers_cannot_overspend(clock: FakeClock) -> None:
    log = CallLog(clock)
    budget = make_budget(clock, log, daily=5, per_minute=60)

    async def call() -> bool:
        try:
            await budget.acquire()
        except BudgetExhausted:
            return False
        await asyncio.sleep(0)  # the request is in flight: no row yet
        await log.record(row(clock.now()))
        budget.release(recorded=True)
        return True

    results = await asyncio.gather(*(call() for _ in range(40)))
    assert sum(results) == 5
    assert await log.count_today() == 5


async def test_unrecorded_requests_stay_counted_until_the_utc_day_ends(clock: FakeClock) -> None:
    log = CallLog(clock)
    budget = make_budget(clock, log, daily=2)
    for _ in range(2):
        await budget.acquire()
        budget.release(recorded=False)
    with pytest.raises(BudgetExhausted):
        await budget.acquire()
    clock.advance((utc_day_start(clock.now()) + timedelta(days=1) - clock.now()).total_seconds())
    await budget.acquire()
    assert await budget.used_today() == 1


async def test_a_short_wait_limit_refuses_instead_of_waiting(clock: FakeClock) -> None:
    log = CallLog(clock)
    budget = make_budget(clock, log, per_minute=10)
    await budget.acquire()
    budget.release(recorded=True)
    with pytest.raises(BudgetExhausted, match="per-minute") as caught:
        await budget.acquire(max_wait_s=1.0)
    assert caught.value.limit == "per_minute"
    await budget.acquire(max_wait_s=6.5)


async def test_budget_from_settings_uses_the_gemini_settings(clock: FakeClock) -> None:
    log = CallLog(clock)
    settings = LlmSettings(api_key=None, daily_budget=2, per_minute=1)
    budget = budget_from_settings(
        settings, store=InMemoryBucketStore(), count_today=log.count_today, clock=clock
    )
    assert budget.daily == 2
    await budget.acquire()
    budget.release(recorded=False)
    with pytest.raises(BudgetExhausted) as caught:
        await budget.acquire(max_wait_s=59.0)
    assert caught.value.limit == "per_minute"
    with pytest.raises(ValueError, match="per_minute"):
        minute_bucket(InMemoryBucketStore(), 0, clock=clock)


async def test_1000_calls_through_the_adapter_send_at_most_300_requests_a_day_and_10_a_minute(
    clock: FakeClock,
) -> None:
    """End to end with retries: every HTTP request the transport sees is counted."""
    log = CallLog(clock)
    budget = make_budget(clock, log, daily=300, per_minute=10)
    rng = random.Random(9)

    def mixed(request: httpx.Request) -> httpx.Response:
        roll = rng.random()
        if roll < 0.2:
            return reply_error(429, "RESOURCE_EXHAUSTED", retry_delay="1s")(request)
        if roll < 0.3:
            return reply_error(503, "UNAVAILABLE")(request)
        return reply_ok('{"ok": true}')(request)

    fake = FakeGemini(clock, [mixed])
    outcomes: Counter[str] = Counter()
    async with fake.http() as http:
        client = make_client(http, clock)
        for _ in range(1000):
            outcome = await call_json(
                client,
                budget,
                purpose="news_batch",
                items=25,
                prompt="[]",
                schema={},
                parse=json.loads,
                record=log.record,
                rng=rng,
            )
            outcomes[outcome.status] += 1
            clock.advance(rng.choice([0.0, 1.0, 20.0, 60.0]))

    per_day = Counter(at.date() for at in fake.times)
    assert max(per_day.values()) <= 300
    assert len(per_day) == 2  # the run crosses 00:00 UTC and gets a second daily budget
    assert max_in_window(fake.times, 60) <= 10
    # One llm_calls row per request, plus one per refused call; refused calls send nothing.
    requests = [r for r in log.rows if r.status not in NOT_COUNTED_STATUSES]
    assert len(requests) == len(fake.requests)
    refused_rows = sum(1 for r in log.rows if r.status == "budget_exhausted")
    assert outcomes["budget_exhausted"] == refused_rows > 0
    assert outcomes["ok"] > 0
    assert outcomes["rate_limited"] + outcomes["server_error"] < outcomes["ok"]

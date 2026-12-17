"""Gemini adapter: request shape (key header, explicit model, temperature 0, response schema), error classes,
and ``call_json`` (429/503 retried with backoff, 400 and MAX_TOKENS permanent, one record per request).

The fakes here (``FakeGemini`` on ``httpx.MockTransport``, ``CallLog`` as the llm_calls table) are shared by
the other ``test_llm_*`` modules. No test uses the network or a real key.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.clock import FakeClock
from app.core.config import LlmSettings
from app.core.resilience.rate_limiter import InMemoryBucketStore
from app.llm.budget import NOT_COUNTED_STATUSES, LlmBudget, minute_bucket, utc_day_start
from app.llm.gemini import (
    NEWS_RETRY,
    GeminiClient,
    GeminiError,
    GeminiResult,
    call_json,
    client_from_settings,
)
from app.llm.schemas import NEWS_BATCH_SCHEMA, LlmCallRecord

KEY = "test-key-not-real-0123456789"
MODEL = "gemini-3.5-flash-lite"
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
NOW = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)  # 10:00 WIB

Reply = Callable[[httpx.Request], httpx.Response]


def reply_json(body: dict[str, Any], status: int = 200) -> Reply:
    return lambda _request: httpx.Response(status, json=body)


def reply_ok(text: str, *, finish: str | None = "STOP", version: str = MODEL) -> Reply:
    candidate: dict[str, Any] = {"content": {"role": "model", "parts": [{"text": text}]}}
    if finish is not None:
        candidate["finishReason"] = finish
    return reply_json(
        {
            "candidates": [candidate],
            "modelVersion": version,
            "usageMetadata": {"promptTokenCount": 644, "candidatesTokenCount": 923, "totalTokenCount": 1567},
        }
    )


def reply_error(code: int, status: str, message: str = "", *, retry_delay: str | None = None) -> Reply:
    error: dict[str, Any] = {"code": code, "status": status, "message": message}
    if retry_delay is not None:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}]
    return reply_json({"error": error}, status=code)


def reply_raw(status: int, content: bytes, headers: dict[str, str] | None = None) -> Reply:
    return lambda _request: httpx.Response(status, content=content, headers=headers)


def fail(exc_type: type[httpx.RequestError]) -> Reply:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_type("simulated", request=request)

    return handler


class FakeGemini:
    """Answers in script order (the last reply repeats) and keeps every request with its fake time."""

    def __init__(self, clock: FakeClock, replies: Sequence[Reply]) -> None:
        self.clock = clock
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []
        self.times: list[datetime] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.times.append(self.clock.now())
        return self.replies[min(len(self.requests), len(self.replies)) - 1](request)

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


@dataclass
class CallLog:
    """The llm_calls table: ``record`` stores rows, ``count_today`` counts today's requests."""

    clock: FakeClock
    rows: list[LlmCallRecord] = field(default_factory=list)
    broken: bool = False

    async def record(self, row: LlmCallRecord) -> None:
        if self.broken:
            raise ConnectionError("database down")
        self.rows.append(row)

    async def count_today(self) -> int:
        start = utc_day_start(self.clock.now())
        return sum(1 for r in self.rows if r.called_at >= start and r.status not in NOT_COUNTED_STATUSES)

    def statuses(self) -> list[str]:
        return [row.status for row in self.rows]


def make_budget(clock: FakeClock, log: CallLog, *, daily: int = 300, per_minute: int = 10) -> LlmBudget:
    bucket = minute_bucket(InMemoryBucketStore(), per_minute, clock=clock)
    return LlmBudget(daily=daily, per_minute=bucket, count_today=log.count_today, clock=clock)


def make_client(http: httpx.AsyncClient, clock: FakeClock, *, max_output_tokens: int = 2048) -> GeminiClient:
    return GeminiClient(
        http,
        api_key=SecretStr(KEY),
        model=MODEL,
        timeout_s=25.0,
        max_output_tokens=max_output_tokens,
        clock=clock,
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


# --- GeminiClient: one request --------------------------------------------------------------------------


async def test_request_has_header_key_explicit_model_temperature_zero_and_schema(clock: FakeClock) -> None:
    fake = FakeGemini(clock, [reply_ok('{"items": []}')])
    async with fake.http() as http:
        result = await make_client(http, clock).generate_json("[]", NEWS_BATCH_SCHEMA, system="label them")

    (request,) = fake.requests
    assert request.method == "POST"
    assert str(request.url) == URL
    assert request.url.query == b""
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    body = json.loads(request.content)
    assert body["generationConfig"] == {
        "temperature": 0,
        "responseMimeType": "application/json",
        "responseSchema": NEWS_BATCH_SCHEMA,
        "thinkingConfig": {"thinkingLevel": "minimal"},
        "maxOutputTokens": 2048,
    }
    assert body["contents"] == [{"role": "user", "parts": [{"text": "[]"}]}]
    assert body["systemInstruction"] == {"parts": [{"text": "label them"}]}
    assert result == GeminiResult(
        text='{"items": []}', prompt_tokens=644, output_tokens=923, latency_ms=0, model_version=MODEL
    )


@pytest.mark.parametrize(
    "model",
    [
        "gemini-flash-latest",
        "gemini-flash-lite-latest",
        "Gemini-3.5-Flash",
        "models/gemini-3.5",
        "gemini 3",
        "",
    ],
)
async def test_aliases_and_malformed_model_ids_are_refused(model: str) -> None:
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="model id"):
            GeminiClient(http, api_key=SecretStr(KEY), model=model, timeout_s=25.0, max_output_tokens=2048)


async def test_an_empty_key_is_refused() -> None:
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="key"):
            GeminiClient(http, api_key=SecretStr(" "), model=MODEL, timeout_s=25.0, max_output_tokens=2048)


@pytest.mark.parametrize(
    ("reply", "status", "retryable"),
    [
        (reply_error(429, "RESOURCE_EXHAUSTED", "quota", retry_delay="17s"), "rate_limited", True),
        (reply_error(503, "UNAVAILABLE", "The model is overloaded."), "server_error", True),
        (reply_error(500, "INTERNAL"), "server_error", False),
        (reply_error(504, "DEADLINE_EXCEEDED"), "server_error", False),
        (
            reply_error(400, "INVALID_ARGUMENT", "Thinking level MINIMAL is not supported for this model."),
            "permanent_error",
            False,
        ),
        (reply_error(403, "PERMISSION_DENIED", "API key not valid."), "permanent_error", False),
        (
            reply_error(404, "NOT_FOUND", "models/gemini-2.5-flash-lite is not found"),
            "permanent_error",
            False,
        ),
        (reply_ok('{"items": [{"id": 1, "sent', finish="MAX_TOKENS"), "permanent_error", False),
        (reply_ok("{}", finish="SAFETY"), "permanent_error", False),
        (reply_json({"promptFeedback": {"blockReason": "SAFETY"}}), "permanent_error", False),
        (reply_json({"candidates": []}), "invalid_output", False),
        (reply_ok("   "), "invalid_output", False),
        (reply_raw(200, b"<html>maintenance</html>"), "server_error", False),
        (fail(httpx.ReadTimeout), "timeout", False),
        (fail(httpx.ConnectError), "server_error", False),
    ],
)
async def test_failures_are_classified(clock: FakeClock, reply: Reply, status: str, retryable: bool) -> None:
    fake = FakeGemini(clock, [reply])
    async with fake.http() as http:
        with pytest.raises(GeminiError) as caught:
            await make_client(http, clock).generate_json("[]", NEWS_BATCH_SCHEMA)
    assert caught.value.status == status
    assert caught.value.retryable is retryable
    assert len(fake.requests) == 1


async def test_retry_delay_comes_from_retry_info_or_the_retry_after_header(clock: FakeClock) -> None:
    fake = FakeGemini(
        clock,
        [
            reply_error(429, "RESOURCE_EXHAUSTED", retry_delay="17.5s"),
            reply_raw(503, b"busy", headers={"Retry-After": "4"}),
            reply_raw(429, b"", headers={"Retry-After": "soon"}),
        ],
    )
    delays = []
    async with fake.http() as http:
        client = make_client(http, clock)
        for _ in range(3):
            with pytest.raises(GeminiError) as caught:
                await client.generate_json("[]", {})
            delays.append(caught.value.retry_after_s)
    assert delays == [17.5, 4.0, None]


async def test_thought_parts_are_not_part_of_the_answer(clock: FakeClock) -> None:
    content = {"parts": [{"text": "let me think", "thought": True}, {"text": '{"ok": true}'}]}
    fake = FakeGemini(clock, [reply_json({"candidates": [{"content": content, "finishReason": "STOP"}]})])
    async with fake.http() as http:
        result = await make_client(http, clock).generate_json("x", {})
    assert result.text == '{"ok": true}'
    assert result.prompt_tokens is None
    assert result.model_version is None


async def test_an_error_message_echoing_the_key_is_redacted(clock: FakeClock) -> None:
    fake = FakeGemini(clock, [reply_error(400, "INVALID_ARGUMENT", f"API key {KEY} not valid")])
    async with fake.http() as http:
        with pytest.raises(GeminiError) as caught:
            await make_client(http, clock).generate_json("x", {})
    assert KEY not in str(caught.value)
    assert "<redacted>" in str(caught.value)


async def test_client_from_settings_needs_a_key() -> None:
    async with httpx.AsyncClient() as http:
        assert client_from_settings(http, LlmSettings(api_key=None)) is None
        client = client_from_settings(
            http, LlmSettings(api_key=SecretStr(KEY), model=MODEL, max_output_tokens=1024)
        )
    assert client is not None
    assert client.model == MODEL
    assert client.url == URL


# --- call_json: budget, retries, records ----------------------------------------------------------------


async def run_call(
    clock: FakeClock, replies: Sequence[Reply], log: CallLog, **kwargs: Any
) -> tuple[Any, FakeGemini]:
    fake = FakeGemini(clock, replies)
    async with fake.http() as http:
        outcome = await call_json(
            make_client(http, clock),
            kwargs.pop("budget", None) or make_budget(clock, log),
            purpose="news_batch",
            items=2,
            prompt="[]",
            schema={},
            parse=json.loads,
            record=log.record,
            rng=random.Random(1),
            **kwargs,
        )
    return outcome, fake


async def test_429_then_503_are_retried_and_each_attempt_is_recorded(clock: FakeClock) -> None:
    log = CallLog(clock)
    replies = [
        reply_error(429, "RESOURCE_EXHAUSTED", retry_delay="7s"),
        reply_error(503, "UNAVAILABLE"),
        reply_ok('{"x": 1}'),
    ]
    outcome, fake = await run_call(clock, replies, log)

    assert (outcome.status, outcome.value, outcome.attempts) == ("ok", {"x": 1}, 3)
    assert log.statuses() == ["rate_limited", "server_error", "ok"]
    assert len(fake.requests) == 3
    # Google's RetryInfo delay is honoured before the second attempt.
    assert (fake.times[1] - fake.times[0]).total_seconds() >= 7
    ok_row = log.rows[-1]
    assert (ok_row.purpose, ok_row.model, ok_row.items) == ("news_batch", MODEL, 2)
    assert (ok_row.prompt_tokens, ok_row.output_tokens, ok_row.error) == (644, 923, None)


async def test_retries_stop_after_three_attempts(clock: FakeClock) -> None:
    log = CallLog(clock)
    outcome, fake = await run_call(clock, [reply_error(503, "UNAVAILABLE")], log)
    assert (outcome.status, outcome.value, outcome.attempts) == ("server_error", None, 3)
    assert len(fake.requests) == NEWS_RETRY.max_attempts == 3
    assert log.statuses() == ["server_error"] * 3


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (reply_error(400, "INVALID_ARGUMENT"), "permanent_error"),
        (reply_ok('{"x": ', finish="MAX_TOKENS"), "permanent_error"),
        (reply_error(500, "INTERNAL"), "server_error"),
        (fail(httpx.ReadTimeout), "timeout"),
    ],
)
async def test_other_failures_are_not_retried(clock: FakeClock, reply: Reply, status: str) -> None:
    log = CallLog(clock)
    outcome, fake = await run_call(clock, [reply, reply_ok('{"x": 1}')], log)
    assert (outcome.status, outcome.value) == (status, None)
    assert len(fake.requests) == 1
    assert log.statuses() == [status]


async def test_a_daily_quota_429_asking_for_hours_gives_up_at_once(clock: FakeClock) -> None:
    log = CallLog(clock)
    outcome, fake = await run_call(clock, [reply_error(429, "RESOURCE_EXHAUSTED", retry_delay="39000s")], log)
    assert outcome.status == "rate_limited"
    assert len(fake.requests) == 1


async def test_an_answer_failing_validation_is_invalid_output_without_quoting_it(clock: FakeClock) -> None:
    log = CallLog(clock)
    outcome, fake = await run_call(clock, [reply_ok("not json: Bitcoin crashes")], log)
    assert (outcome.status, outcome.value) == ("invalid_output", None)
    assert len(fake.requests) == 1
    (row,) = log.rows
    assert row.status == "invalid_output"
    assert row.error is not None
    assert "Bitcoin" not in row.error
    assert row.prompt_tokens == 644


async def test_an_unrecorded_request_still_counts_against_the_budget(clock: FakeClock) -> None:
    log = CallLog(clock, broken=True)
    budget = make_budget(clock, log, daily=1)
    outcome, _ = await run_call(clock, [reply_ok('{"x": 1}')], log, budget=budget)
    assert outcome.status == "ok"
    assert log.rows == []
    assert await budget.used_today() == 1
    second, fake = await run_call(clock, [reply_ok('{"x": 1}')], log, budget=budget)
    assert second.status == "budget_exhausted"
    assert fake.requests == []

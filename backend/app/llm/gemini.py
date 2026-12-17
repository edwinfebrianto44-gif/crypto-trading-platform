"""Gemini REST adapter (SPEC §B.8): ``GeminiClient`` sends one ``generateContent`` request with JSON output;
``call_json`` adds the budget, the retries and the ``llm_calls`` record around it.

Rules (GITHUB_RESEARCH_REPORT §2, AGENT_DESIGN §11): Gemini Developer API with an explicit model id
(``*-latest`` aliases are refused; Phase 2 saw even ``gemini-2.5-flash`` answered by another version, so
``modelVersion`` is logged when it differs), ``temperature`` 0, ``responseSchema``, ``thinkingLevel`` minimal,
and the key only in the ``x-goog-api-key`` header, never in the URL, a log line or a record. HTTP 429 and 503
are retried with the shared backoff, at most 3 attempts per call, each attempt passing the budget and
recorded; 400 and other 4xx, ``finishReason=MAX_TOKENS`` and blocked prompts are permanent.
"""

from __future__ import annotations

import random
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import httpx
import structlog
from pydantic import SecretStr, ValidationError

from app.core.clock import Clock, SystemClock
from app.core.resilience.backoff import BackoffPolicy
from app.llm.budget import BudgetExhausted, LlmBudget
from app.llm.privacy import redact
from app.llm.schemas import CallStatus, ErrorStatus, LlmCallRecord, OutputError, Purpose

if TYPE_CHECKING:
    from app.core.config import LlmSettings

log = structlog.get_logger(__name__)

GEMINI_BASE: Final = "https://generativelanguage.googleapis.com"
API_VERSION: Final = "v1beta"
THINKING_LEVEL: Final = "minimal"
RETRYABLE_HTTP: Final = frozenset({429, 503})
# News batches can wait for a retry; the bot answers a person (app.llm.nl_parse has its own policy).
NEWS_RETRY: Final = BackoffPolicy(base_s=2.0, cap_s=30.0, max_attempts=3, max_retry_after_s=60.0)
# Same grammar as LlmSettings.model; the id becomes part of the URL path.
_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
_RETRY_DELAY = re.compile(r"(\d+(?:\.\d+)?)s")
_AUTH_HEADER: Final = "x-goog-api-key"


class GeminiError(Exception):
    """A failed request. ``status`` is its ``llm_calls`` status; only ``retryable`` errors (HTTP 429, 503) are
    tried again. The message names HTTP status and Google's error text with the key removed."""

    def __init__(
        self,
        status: ErrorStatus,
        detail: str,
        *,
        retryable: bool = False,
        retry_after_s: float | None = None,
        http_status: int | None = None,
        latency_ms: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.status: ErrorStatus = status
        self.retryable = retryable
        self.retry_after_s = retry_after_s
        self.http_status = http_status
        self.latency_ms = latency_ms


@dataclass(frozen=True, slots=True)
class GeminiResult:
    text: str
    prompt_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    model_version: str | None


class GeminiClient:
    """One request per ``generate_json`` call; no retries, no budget (see ``call_json``)."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        api_key: SecretStr,
        model: str,
        timeout_s: float,
        max_output_tokens: int,
        base: str = GEMINI_BASE,
        clock: Clock | None = None,
    ) -> None:
        if not _MODEL_ID.fullmatch(model) or model.endswith("-latest"):
            raise ValueError(f"not an explicit Gemini model id: {model!r}")
        if not api_key.get_secret_value().strip():
            raise ValueError("empty Gemini API key")
        if timeout_s <= 0 or max_output_tokens < 1:
            raise ValueError("timeout_s and max_output_tokens must be positive")
        self._http = http
        self._key = api_key
        self.model = model
        self._url = f"{base.rstrip('/')}/{API_VERSION}/models/{model}:generateContent"
        self._timeout = httpx.Timeout(timeout_s)
        self._max_output_tokens = max_output_tokens
        self._clock = clock or SystemClock()

    @property
    def url(self) -> str:
        return self._url

    async def generate_json(
        self, prompt: str, schema: Mapping[str, Any], *, system: str | None = None
    ) -> GeminiResult:
        """``prompt`` is the user turn (data); ``system`` the fixed instruction. Raises ``GeminiError``."""
        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": dict(schema),
                "thinkingConfig": {"thinkingLevel": THINKING_LEVEL},
                "maxOutputTokens": self._max_output_tokens,
            },
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        headers = {_AUTH_HEADER: self._key.get_secret_value(), "Content-Type": "application/json"}
        started = self._clock.monotonic()
        try:
            response = await self._http.post(self._url, json=body, headers=headers, timeout=self._timeout)
        except httpx.TimeoutException:
            raise GeminiError("timeout", "request timed out", latency_ms=self._elapsed_ms(started)) from None
        except httpx.RequestError as exc:
            raise GeminiError(
                "server_error", f"transport: {type(exc).__name__}", latency_ms=self._elapsed_ms(started)
            ) from None
        return self._result(response, self._elapsed_ms(started))

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock.monotonic() - started) * 1000))

    def _result(self, response: httpx.Response, latency_ms: int) -> GeminiResult:
        body = _json_object(response)
        code = response.status_code
        if code != 200:
            error = body.get("error")
            error = error if isinstance(error, dict) else {}
            detail = self._redact(f"HTTP {code} {error.get('status') or ''}: {error.get('message') or ''}")
            if code in RETRYABLE_HTTP:
                raise GeminiError(
                    "rate_limited" if code == 429 else "server_error",
                    detail,
                    retryable=True,
                    retry_after_s=_retry_after(response, error),
                    http_status=code,
                    latency_ms=latency_ms,
                )
            status: ErrorStatus = "server_error" if code >= 500 else "permanent_error"
            raise GeminiError(status, detail, http_status=code, latency_ms=latency_ms)
        if not body:
            raise GeminiError(
                "server_error", "HTTP 200 without a JSON object", http_status=code, latency_ms=latency_ms
            )
        feedback = body.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise GeminiError(
                "permanent_error",
                self._redact(f"prompt blocked: {feedback['blockReason']}"),
                latency_ms=latency_ms,
            )
        candidates = body.get("candidates")
        first = candidates[0] if isinstance(candidates, list) and candidates else None
        if not isinstance(first, dict):
            raise GeminiError("invalid_output", "answer without candidates", latency_ms=latency_ms)
        finish = first.get("finishReason")
        if finish not in (None, "STOP"):
            # MAX_TOKENS: the JSON is cut off; SAFETY, RECITATION and others: no usable answer either.
            raise GeminiError(
                "permanent_error", self._redact(f"finishReason={finish}"), latency_ms=latency_ms
            )
        content = first.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        text = "".join(
            str(part.get("text") or "")
            for part in (parts if isinstance(parts, list) else [])
            if isinstance(part, dict) and not part.get("thought")
        )
        if not text.strip():
            raise GeminiError("invalid_output", "empty answer", latency_ms=latency_ms)
        usage = body.get("usageMetadata")
        usage = usage if isinstance(usage, dict) else {}
        version = body.get("modelVersion")
        model_version = str(version) if isinstance(version, str) and version else None
        if model_version is not None and not model_version.startswith(self.model):
            log.warning(
                "gemini answered with another model version", requested=self.model, answered=model_version
            )
        return GeminiResult(
            text=text,
            prompt_tokens=_int_or_none(usage.get("promptTokenCount")),
            output_tokens=_int_or_none(usage.get("candidatesTokenCount")),
            latency_ms=latency_ms,
            model_version=model_version,
        )

    def _redact(self, text: str) -> str:
        return redact(text, (self._key.get_secret_value(),))


def client_from_settings(
    http: httpx.AsyncClient, settings: LlmSettings, *, clock: Clock | None = None
) -> GeminiClient | None:
    """None without ``GEMINI_API_KEY``: the callers then run on rules only."""
    if settings.api_key is None:
        return None
    return GeminiClient(
        http,
        api_key=settings.api_key,
        model=settings.model,
        timeout_s=settings.timeout_s,
        max_output_tokens=settings.max_output_tokens,
        clock=clock,
    )


@dataclass(frozen=True, slots=True)
class CallOutcome[T]:
    """``value`` is set only when ``status`` is "ok"; ``attempts`` counts the HTTP requests sent."""

    value: T | None
    status: CallStatus
    attempts: int


async def call_json[T](
    client: GeminiClient,
    budget: LlmBudget,
    *,
    purpose: Purpose,
    items: int,
    prompt: str,
    schema: Mapping[str, Any],
    parse: Callable[[str], T],
    record: Callable[[LlmCallRecord], Awaitable[None]],
    system: str | None = None,
    withheld: Sequence[str] = (),
    policy: BackoffPolicy = NEWS_RETRY,
    max_wait_s: float | None = None,
    rng: random.Random | None = None,
) -> CallOutcome[T]:
    """Send ``prompt`` and return ``parse(answer)``. Never raises for Gemini or budget failures: the outcome
    then has no value and the reason is in ``status``.

    Each attempt first reserves budget (``max_wait_s`` for the minute bucket) and ends with one ``record``
    call: one ``llm_calls`` row per request, plus one ``budget_exhausted`` row when the budget refuses.
    ``parse`` raising ``ValueError`` (pydantic included) makes the answer ``invalid_output`` (not retried).
    Error texts in records have the prompt and the ``withheld`` strings removed."""
    clock = budget.clock
    # Jitter only spreads retries over time; it has no security purpose.
    rng = rng or random.Random()  # noqa: S311
    hidden = (prompt, *withheld)
    attempts = 0
    while True:
        try:
            await budget.acquire(max_wait_s=max_wait_s)
        except BudgetExhausted as exc:
            refused = LlmCallRecord(
                called_at=clock.now(),
                purpose=purpose,
                model=client.model,
                items=items,
                prompt_tokens=None,
                output_tokens=None,
                status="budget_exhausted",
                latency_ms=None,
                error=redact(str(exc), ()),
            )
            await _write(record, refused)
            log.info("llm call skipped: budget exhausted", purpose=purpose, limit=exc.limit)
            return CallOutcome(None, "budget_exhausted", attempts)
        attempts += 1
        called_at = clock.now()
        try:
            result = await client.generate_json(prompt, schema, system=system)
        except GeminiError as exc:
            failed = LlmCallRecord(
                called_at=called_at,
                purpose=purpose,
                model=client.model,
                items=items,
                prompt_tokens=None,
                output_tokens=None,
                status=exc.status,
                latency_ms=exc.latency_ms,
                error=redact(str(exc), hidden),
            )
            await _settle(budget, record, failed)
            delay = _retry_delay(exc, attempts, policy, rng)
            log.warning(
                "llm call failed",
                purpose=purpose,
                status=exc.status,
                http_status=exc.http_status,
                attempt=attempts,
                retry_in_s=None if delay is None else round(delay, 3),
            )
            if delay is None:
                return CallOutcome(None, exc.status, attempts)
            await clock.sleep(delay)
            continue
        except BaseException:
            # Cancelled or a bug while the request was out: keep it counted for today.
            budget.release(recorded=False)
            raise
        status: CallStatus = "ok"
        error: str | None = None
        value: T | None = None
        try:
            value = parse(result.text)
        except ValueError as exc:
            status = "invalid_output"
            error = _invalid_output(exc)
        done = LlmCallRecord(
            called_at=called_at,
            purpose=purpose,
            model=result.model_version or client.model,
            items=items,
            prompt_tokens=result.prompt_tokens,
            output_tokens=result.output_tokens,
            status=status,
            latency_ms=result.latency_ms,
            error=error,
        )
        await _settle(budget, record, done)
        log.info("llm call", purpose=purpose, status=status, items=items, latency_ms=result.latency_ms)
        return CallOutcome(value, status, attempts)


def _retry_delay(exc: GeminiError, attempts: int, policy: BackoffPolicy, rng: random.Random) -> float | None:
    """Seconds to wait before the next attempt, or None to give up."""
    if not exc.retryable or attempts >= policy.max_attempts:
        return None
    delay = policy.delay(attempts, rng)
    if exc.retry_after_s is not None:
        # A daily-quota 429 asks for hours: give up instead of blocking the caller.
        if exc.retry_after_s > policy.max_retry_after_s:
            return None
        delay = max(delay, exc.retry_after_s)
    return delay


async def _settle(
    budget: LlmBudget, record: Callable[[LlmCallRecord], Awaitable[None]], row: LlmCallRecord
) -> None:
    budget.release(recorded=await _write(record, row))


async def _write(record: Callable[[LlmCallRecord], Awaitable[None]], row: LlmCallRecord) -> bool:
    try:
        await record(row)
    except Exception as exc:
        log.warning(
            "llm call not recorded; counted in this process until 00:00 UTC",
            purpose=row.purpose,
            status=row.status,
            error=type(exc).__name__,
        )
        return False
    return True


def _invalid_output(exc: ValueError) -> str:
    # pydantic messages quote the input, which can echo prompt text: only counts and fixed texts are kept.
    if isinstance(exc, ValidationError):
        return f"invalid output: {exc.error_count()} schema error(s)"
    if isinstance(exc, OutputError):
        return redact(f"invalid output: {exc}", ())
    return f"invalid output: {type(exc).__name__}"


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _retry_after(response: httpx.Response, error: Mapping[str, Any]) -> float | None:
    """Google's ``RetryInfo.retryDelay`` ("17s", "0.5s"), else the ``Retry-After`` header in seconds."""
    details = error.get("details")
    for item in details if isinstance(details, list) else []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("google.rpc.RetryInfo"):
            match = _RETRY_DELAY.fullmatch(str(item.get("retryDelay", "")))
            if match:
                return float(match[1])
    header = response.headers.get("retry-after")
    if header:
        try:
            return max(0.0, float(header))
        except ValueError:
            return None
    return None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None

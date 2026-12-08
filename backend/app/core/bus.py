"""Redis Streams event bus with at-least-once delivery.

Publishing appends a JSON envelope to a stream (trimmed approximately to ``maxlen``). Consumers read through
a consumer group and acknowledge a message only after the handler succeeds. A failed message stays
pending; after ``claim_idle_ms`` any consumer of the group reclaims it with XAUTOCLAIM, which also covers
consumers that died. After ``max_deliveries`` attempts, or if the envelope cannot be parsed, the message
moves to ``<stream>.dlq`` and is acknowledged.

Handlers must be idempotent, because a message can be delivered more than once.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.clock import Clock, SystemClock
from app.core.events import EventEnvelope
from app.core.resilience.backoff import BackoffPolicy

if TYPE_CHECKING:
    from redis.asyncio import Redis

ENVELOPE_FIELD = "e"
_MAX_ERROR_LENGTH = 2000
_RECLAIM_PAGES = 10

log = structlog.get_logger(__name__)

Handler = Callable[[EventEnvelope], Awaitable[None]]
Message = tuple[str, dict[str, str] | None]


class PermanentMessageError(Exception):
    """Raised by a handler when retrying cannot help; the message goes to the dead-letter stream at once."""


class StreamPublisher:
    def __init__(self, redis: Redis, *, default_maxlen: int = 100_000) -> None:
        self._redis = redis
        self._default_maxlen = default_maxlen

    async def publish(self, stream: str, envelope: EventEnvelope, *, maxlen: int | None = None) -> str:
        message_id = await self._redis.xadd(
            stream,
            {ENVELOPE_FIELD: envelope.model_dump_json()},
            maxlen=maxlen or self._default_maxlen,
            approximate=True,
        )
        return str(message_id)


@dataclass(frozen=True, slots=True)
class ConsumerConfig:
    stream: str
    group: str
    consumer: str
    batch_size: int = 10
    block_ms: int = 5_000
    claim_idle_ms: int = 60_000
    claim_interval_s: float = 30.0
    max_deliveries: int = 5
    # "0" makes a new group process messages published before it existed; handlers are idempotent.
    start_id: str = "0"
    dlq_maxlen: int = 10_000

    @property
    def dlq_stream(self) -> str:
        return f"{self.stream}.dlq"


class StreamConsumer:
    def __init__(
        self,
        redis: Redis,
        config: ConsumerConfig,
        handler: Handler,
        *,
        clock: Clock | None = None,
        on_iteration: Callable[[], None] | None = None,
        error_backoff: BackoffPolicy | None = None,
    ) -> None:
        self._redis = redis
        self._config = config
        self._handler = handler
        self._clock = clock or SystemClock()
        self._on_iteration = on_iteration
        self._error_backoff = error_backoff or BackoffPolicy(base_s=1.0, cap_s=30.0, max_attempts=1_000_000)
        self._rng = random.Random()  # noqa: S311  # jitter only
        self._log = log.bind(stream=config.stream, group=config.group, consumer=config.consumer)

    async def ensure_group(self) -> None:
        try:
            await self._redis.xgroup_create(
                self._config.stream, self._config.group, id=self._config.start_id, mkstream=True
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def run(self, stop: asyncio.Event) -> None:
        """Consume until ``stop`` is set. Redis outages are retried with backoff, never raised."""
        consecutive_errors = 0
        group_ready = False
        last_reclaim = float("-inf")
        while not stop.is_set():
            if self._on_iteration is not None:
                self._on_iteration()
            try:
                if not group_ready:
                    await self.ensure_group()
                    group_ready = True
                if self._clock.monotonic() - last_reclaim >= self._config.claim_interval_s:
                    await self.reclaim(stop)
                    last_reclaim = self._clock.monotonic()
                for message_id, fields in await self._read_new():
                    if stop.is_set():
                        # Unprocessed messages stay pending and are reclaimed later.
                        break
                    await self._process(message_id, fields, deliveries=1)
                consecutive_errors = 0
            except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
                consecutive_errors += 1
                delay = self._error_backoff.delay(min(consecutive_errors, 16), self._rng)
                self._log.warning(
                    "redis unavailable; consumer backing off",
                    error=f"{type(exc).__name__}: {exc}",
                    consecutive_errors=consecutive_errors,
                    delay_s=round(delay, 2),
                )
                await _sleep_or_stop(stop, delay)

    async def reclaim(self, stop: asyncio.Event | None = None) -> int:
        """Re-process messages pending longer than ``claim_idle_ms``. Returns how many were claimed."""
        start = "0-0"
        claimed_total = 0
        for _ in range(_RECLAIM_PAGES):
            response = await self._redis.xautoclaim(
                self._config.stream,
                self._config.group,
                self._config.consumer,
                min_idle_time=self._config.claim_idle_ms,
                start_id=start,
                count=self._config.batch_size,
            )
            next_start, messages = _parse_autoclaim(response)
            for message_id, fields in messages:
                if stop is not None and stop.is_set():
                    return claimed_total
                claimed_total += 1
                await self._process(message_id, fields, deliveries=await self._delivery_count(message_id))
            if next_start in ("0-0", "0"):
                break
            start = next_start
        return claimed_total

    async def _read_new(self) -> list[Message]:
        response = await self._redis.xreadgroup(
            self._config.group,
            self._config.consumer,
            {self._config.stream: ">"},
            count=self._config.batch_size,
            block=self._config.block_ms,
        )
        return _parse_read(response)

    async def _process(self, message_id: str, fields: dict[str, str] | None, *, deliveries: int) -> None:
        if fields is None:
            # Entry was trimmed from the stream while pending; nothing left to process.
            await self._redis.xack(self._config.stream, self._config.group, message_id)
            return
        raw = fields.get(ENVELOPE_FIELD)
        try:
            envelope = EventEnvelope.model_validate_json(raw or "")
        except ValidationError as exc:
            await self._dead_letter(message_id, raw, reason="invalid_envelope", error=str(exc))
            return
        try:
            await self._handler(envelope)
        except PermanentMessageError as exc:
            await self._dead_letter(message_id, raw, reason="permanent_error", error=repr(exc))
            return
        except Exception as exc:
            if deliveries >= self._config.max_deliveries:
                await self._dead_letter(message_id, raw, reason="max_deliveries", error=repr(exc))
            else:
                self._log.warning(
                    "handler failed; message left pending for redelivery",
                    message_id=message_id,
                    event_type=envelope.type,
                    deliveries=deliveries,
                    max_deliveries=self._config.max_deliveries,
                    error=repr(exc),
                )
            return
        await self._redis.xack(self._config.stream, self._config.group, message_id)

    async def _delivery_count(self, message_id: str) -> int:
        pending = await self._redis.xpending_range(
            self._config.stream, self._config.group, min=message_id, max=message_id, count=1
        )
        if not pending:
            return 1
        return int(pending[0]["times_delivered"])

    async def _dead_letter(self, message_id: str, raw: str | None, *, reason: str, error: str) -> None:
        await self._redis.xadd(
            self._config.dlq_stream,
            {
                "original_id": message_id,
                "stream": self._config.stream,
                "group": self._config.group,
                "reason": reason,
                "error": error[:_MAX_ERROR_LENGTH],
                ENVELOPE_FIELD: raw or "",
            },
            maxlen=self._config.dlq_maxlen,
            approximate=True,
        )
        await self._redis.xack(self._config.stream, self._config.group, message_id)
        self._log.error("message moved to dead-letter stream", message_id=message_id, reason=reason)


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


# --- Response normalisation (RESP2 lists and RESP3 maps) ---------------------------------------------------


def _fields(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        return {str(k): str(v) for k, v in raw.items()}
    items = list(raw)
    return {str(items[i]): str(items[i + 1]) for i in range(0, len(items) - 1, 2)}


def _messages(raw: Iterable[Any] | None) -> list[Message]:
    result: list[Message] = []
    for entry in raw or []:
        if entry is None:
            continue
        message_id, fields = entry[0], entry[1] if len(entry) > 1 else None
        result.append((str(message_id), _fields(fields)))
    return result


def _parse_read(response: Any) -> list[Message]:
    if not response:
        return []
    if isinstance(response, Mapping):
        messages: list[Message] = []
        for value in response.values():
            # RESP3 shape: {stream: [messages]} where some clients nest one more list level.
            entries = (
                value[0]
                if value and isinstance(value[0], list) and value[0] and isinstance(value[0][0], list | tuple)
                else value
            )
            messages.extend(_messages(entries))
        return messages
    messages = []
    for _stream, entries in response:
        messages.extend(_messages(entries))
    return messages


def _parse_autoclaim(response: Any) -> tuple[str, list[Message]]:
    next_start = str(response[0])
    return next_start, _messages(response[1])

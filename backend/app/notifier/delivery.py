"""Outbox handler: render a notification request and deliver it to Telegram exactly once where possible.

Per message:
1. Validate and render. Invalid requests go straight to the dead-letter stream.
2. Insert or load the ``notifications`` row (keyed by the outbox event ID). Rows already final are skipped,
   so redelivery after a crash does not send twice. A crash between Telegram accepting the message and the
   row being marked sent can still cause one duplicate; Telegram offers no idempotency key.
3. Drop messages older than ``max_message_age_s`` (status "expired").
4. Respect the per-chat rate limit, send with retries, and record the outcome. After
   ``max_delivery_cycles`` failed cycles the row is marked "failed" and the message is acknowledged.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Protocol

import structlog
from pydantic import ValidationError

from app.core.bus import PermanentMessageError
from app.core.resilience.backoff import BackoffPolicy, RetryExhaustedError, TransientError, retry_async
from app.notifier.messages import NotificationRequest
from app.notifier.telegram import TelegramPermanentError
from app.notifier.templates import render
from app.repositories.notifications import claim_notification, mark_sent, mark_unsent, start_attempt

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.core.events import EventEnvelope
    from app.core.resilience.rate_limiter import TokenBucket

log = structlog.get_logger(__name__)

DEFAULT_SEND_POLICY = BackoffPolicy(base_s=1.0, cap_s=20.0, max_attempts=4, max_retry_after_s=120.0)


class MessageSender(Protocol):
    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
        buttons: Sequence[Sequence[tuple[str, str]]] | None = None,
    ) -> int: ...


class OutboxDelivery:
    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        sender: MessageSender,
        chat_id: int,
        limiter: TokenBucket,
        clock: Clock,
        max_message_age_s: float,
        max_delivery_cycles: int = 4,
        send_policy: BackoffPolicy = DEFAULT_SEND_POLICY,
    ) -> None:
        self._sessions = sessions
        self._sender = sender
        self._chat_id = chat_id
        self._limiter = limiter
        self._clock = clock
        self._max_age_s = max_message_age_s
        self._max_cycles = max_delivery_cycles
        self._send_policy = send_policy

    async def __call__(self, envelope: EventEnvelope) -> None:
        try:
            request = NotificationRequest.model_validate(envelope.payload)
            text = render(request, produced_at=envelope.produced_at)
        except (ValidationError, KeyError, ValueError, TypeError) as exc:
            raise PermanentMessageError(f"cannot render notification: {exc!r}") from exc

        async with self._sessions() as session, session.begin():
            record = await claim_notification(
                session,
                outbox_event_id=envelope.event_id,
                producer=envelope.producer,
                kind=request.kind.value,
                severity=request.severity.value,
                chat_id=self._chat_id,
                text=text,
                requested_at=envelope.produced_at,
            )
        if record.status != "pending":
            log.info(
                "notification already final; skipping", status=record.status, event_id=str(envelope.event_id)
            )
            return

        now = self._clock.now()
        age_s = (now - envelope.produced_at).total_seconds()
        if age_s > self._max_age_s or (request.expires_at is not None and now > request.expires_at):
            limit = f"before {request.expires_at.isoformat()}" if request.expires_at else ""
            await self._finish(
                record.id,
                status="expired",
                error=f"not delivered {limit or f'within {self._max_age_s:.0f}s'}",
            )
            log.warning("notification expired before delivery", kind=request.kind.value, age_s=round(age_s))
            return

        async with self._sessions() as session, session.begin():
            cycle = await start_attempt(session, record.id)

        options: dict[str, Any] = {
            "reply_to_message_id": request.reply_to_message_id,
            "disable_notification": request.silent,
        }
        if request.buttons:
            options["buttons"] = [[(b.text, b.data) for b in row] for row in request.buttons]
        try:
            await self._limiter.acquire(max_wait_s=60)
            message_id = await retry_async(
                lambda: self._sender.send_message(self._chat_id, text, **options),
                policy=self._send_policy,
                operation_name="telegram.sendMessage",
                is_retryable=lambda exc: isinstance(exc, TransientError),
                clock=self._clock,
            )
        except TelegramPermanentError as exc:
            await self._finish(record.id, status="failed", error=str(exc))
            log.error(
                "telegram rejected notification", kind=request.kind.value, status=exc.status, error=str(exc)
            )
            return
        except RetryExhaustedError as exc:
            final = cycle >= self._max_cycles
            await self._finish(record.id, status="failed" if final else "pending", error=str(exc))
            if final:
                log.error(
                    "notification failed after all delivery cycles", kind=request.kind.value, cycles=cycle
                )
                return
            raise

        async with self._sessions() as session, session.begin():
            await mark_sent(session, record.id, message_id)
        log.info(
            "notification sent",
            kind=request.kind.value,
            severity=request.severity.value,
            telegram_message_id=message_id,
            event_id=str(envelope.event_id),
        )

    async def _finish(self, notification_id: uuid.UUID, *, status: str, error: str) -> None:
        async with self._sessions() as session, session.begin():
            await mark_unsent(session, notification_id, status=status, error=error)

"""Outbox handler: render a notification request and deliver it to Telegram exactly once where possible.

Per message (pre-M4 path, also used with the kill switch ``NOTIFY_ORCHESTRATOR_ENABLED=false``):
1. Validate and render. Invalid requests go straight to the dead-letter stream.
2. Insert or load the ``notifications`` row (keyed by the outbox event ID). Rows already final are skipped,
   so redelivery after a crash does not send twice. A crash between Telegram accepting the message and the
   row being marked sent can still cause one duplicate; Telegram offers no idempotency key.
3. Drop messages older than ``max_message_age_s`` (status "expired").
4. Respect the per-chat rate limit, send with retries, and record the outcome. After
   ``max_delivery_cycles`` failed cycles the row is marked "failed" and the message is acknowledged.

With the orchestrator (M4) each request is classified and decided (``app.orchestrator.decide``) in the
transaction that inserts its row, against the recent rows of the database. Direct kinds (the 32 pre-M4 kinds
and command replies) are then sent exactly as above; orchestrated kinds are sent at once, held (``queued``,
released by ``app.orchestrator.release.Releaser``), aggregated, suppressed (shadow text kept for
``/contoh``) or expired. Kinds without a renderer are stored ``suppressed/no_renderer`` and never rendered.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

import structlog
from pydantic import ValidationError

from app.core.bus import PermanentMessageError
from app.core.resilience.backoff import BackoffPolicy, RetryExhaustedError, TransientError, retry_async
from app.notifier.messages import NotificationRequest
from app.notifier.telegram import TelegramPermanentError
from app.notifier.templates import render
from app.orchestrator.decide import Action, classify, decide
from app.orchestrator.digest import merge_member_data
from app.orchestrator.policy import Route, policy_for
from app.orchestrator.state import OrchestratorState
from app.repositories.notifications import (
    apply_decision,
    claim_classified,
    claim_notification,
    load_state,
    lock_orchestrator,
    mark_members_delivered,
    mark_sent,
    mark_unsent,
    member_data,
    start_attempt,
)

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.core.events import EventEnvelope
    from app.core.resilience.rate_limiter import TokenBucket
    from app.orchestrator.decide import Decision
    from app.orchestrator.holdings import HoldingsCache
    from app.orchestrator.state import Classified, OrchestratorConfig
    from app.repositories.notifications import ClaimedRow

log = structlog.get_logger(__name__)

DEFAULT_SEND_POLICY = BackoffPolicy(base_s=1.0, cap_s=20.0, max_attempts=4, max_retry_after_s=120.0)
RENDER_ERRORS = (KeyError, ValueError, TypeError)
SendResult = Literal["sent", "failed", "retry"]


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


def telegram_options(
    *, reply_to_message_id: int | None, silent: bool, buttons: Sequence[Sequence[Mapping[str, str]]]
) -> dict[str, Any]:
    """``send_message`` keyword arguments; ``buttons`` only when there are any (pre-M4 call shape)."""
    options: dict[str, Any] = {"reply_to_message_id": reply_to_message_id, "disable_notification": silent}
    if buttons:
        options["buttons"] = [[(b["text"], b["data"]) for b in row] for row in buttons]
    return options


@dataclass(frozen=True, slots=True)
class Transport:
    """Everything needed to send one recorded message: shared by the outbox handler and the release loop."""

    sessions: async_sessionmaker[AsyncSession]
    sender: MessageSender
    chat_id: int
    limiter: TokenBucket
    clock: Clock
    send_policy: BackoffPolicy = DEFAULT_SEND_POLICY
    max_delivery_cycles: int = 4

    async def send(
        self,
        notification_id: uuid.UUID,
        text: str,
        options: dict[str, Any],
        *,
        kind: str,
        members: bool,
        reraise: bool = False,
    ) -> SendResult:
        """Send with retries and record the outcome. ``members``: rows aggregated into this one are marked
        delivered with it. "retry" leaves the row ``pending`` for another cycle; ``reraise`` raises the
        ``RetryExhaustedError`` instead, so the outbox stream redelivers the message."""
        async with self.sessions() as session, session.begin():
            cycle = await start_attempt(session, notification_id)
        try:
            await self.limiter.acquire(max_wait_s=60)
            message_id = await retry_async(
                lambda: self.sender.send_message(self.chat_id, text, **options),
                policy=self.send_policy,
                operation_name="telegram.sendMessage",
                is_retryable=lambda exc: isinstance(exc, TransientError),
                clock=self.clock,
            )
        except TelegramPermanentError as exc:
            await self.finish(notification_id, status="failed", error=str(exc))
            log.error("telegram rejected notification", kind=kind, status=exc.status, error=str(exc))
            return "failed"
        except RetryExhaustedError as exc:
            final = cycle >= self.max_delivery_cycles
            await self.finish(notification_id, status="failed" if final else "pending", error=str(exc))
            if final:
                log.error("notification failed after all delivery cycles", kind=kind, cycles=cycle)
                return "failed"
            if reraise:
                raise
            return "retry"
        async with self.sessions() as session, session.begin():
            if members:
                at = self.clock.now()
                await mark_sent(session, notification_id, message_id, at=at)
                await mark_members_delivered(session, notification_id, at=at)
            else:
                await mark_sent(session, notification_id, message_id)
        log.info("notification sent", kind=kind, telegram_message_id=message_id)
        return "sent"

    async def finish(self, notification_id: uuid.UUID, *, status: str, error: str) -> None:
        async with self.sessions() as session, session.begin():
            await mark_unsent(session, notification_id, status=status, error=error)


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
        config: OrchestratorConfig | None = None,
        holdings: HoldingsCache | None = None,
    ) -> None:
        """``config=None``: the pre-M4 path for every request (no classification at all)."""
        self._sessions = sessions
        self._chat_id = chat_id
        self._clock = clock
        self._max_age_s = max_message_age_s
        self._config = config
        self._holdings = holdings
        self._transport = Transport(
            sessions=sessions,
            sender=sender,
            chat_id=chat_id,
            limiter=limiter,
            clock=clock,
            send_policy=send_policy,
            max_delivery_cycles=max_delivery_cycles,
        )

    @property
    def transport(self) -> Transport:
        return self._transport

    async def __call__(self, envelope: EventEnvelope) -> None:
        try:
            request = NotificationRequest.model_validate(envelope.payload)
        except ValidationError as exc:
            raise PermanentMessageError(f"cannot render notification: {exc!r}") from exc
        config = self._config
        if config is None:
            await self._deliver_legacy(envelope, request)
        elif not config.enabled:
            await self._deliver_disabled(envelope, request, config)
        else:
            await self._deliver_orchestrated(envelope, request, config)

    async def _deliver_legacy(self, envelope: EventEnvelope, request: NotificationRequest) -> None:
        """The pre-M4 path, unchanged."""
        text = _render(request, envelope.produced_at)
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
        if await self._expired_direct(record.id, envelope, request):
            return
        await self._transport.send(
            record.id, text, _options(request), kind=request.kind.value, members=False, reraise=True
        )

    async def _deliver_disabled(
        self, envelope: EventEnvelope, request: NotificationRequest, config: OrchestratorConfig
    ) -> None:
        """Kill switch: legacy kinds and command replies take the pre-M4 path; other new kinds and kinds
        without a renderer are only stored (``suppressed``)."""
        item = classify(
            request, event_id=envelope.event_id, requested_at=envelope.produced_at, holdings=frozenset()
        )
        decision = decide(
            item, OrchestratorState(recent=(), holdings=frozenset()), now=self._clock.now(), config=config
        )
        if decision.action in (Action.SEND, Action.EXPIRE):
            await self._deliver_legacy(envelope, request)
            return
        await self._store_only(envelope, request, item, decision)

    async def _store_only(
        self, envelope: EventEnvelope, request: NotificationRequest, item: Classified, decision: Decision
    ) -> None:
        policy = policy_for(request.kind)
        text = _render(request, envelope.produced_at) if policy.has_renderer else ""
        async with self._sessions() as session, session.begin():
            claimed = await self._claim(session, envelope, request, item, text)
            if claimed.created:
                await apply_decision(session, claimed.id, decision)
        log.info(
            "notification stored, not sent",
            kind=request.kind.value,
            reason=decision.reason,
            event_id=str(envelope.event_id),
        )

    async def _deliver_orchestrated(
        self, envelope: EventEnvelope, request: NotificationRequest, config: OrchestratorConfig
    ) -> None:
        holdings = await self._holdings.get() if self._holdings is not None else frozenset()
        item = classify(
            request, event_id=envelope.event_id, requested_at=envelope.produced_at, holdings=holdings
        )
        policy = policy_for(request.kind)
        # Rendered before the decision: shadow rows keep their text for /contoh. Never for kinds without
        # a renderer.
        text = _render(request, envelope.produced_at) if policy.has_renderer else ""
        direct = item.route == Route.DIRECT
        async with self._sessions() as session, session.begin():
            if not direct:
                await lock_orchestrator(session)
            claimed = await self._claim(session, envelope, request, item, text)
            status, expires_at = claimed.status, claimed.expires_at
            if claimed.created:
                now = self._clock.now()
                state = (
                    OrchestratorState(recent=(), holdings=holdings)
                    if direct
                    else await load_state(session, item, now=now, holdings=holdings)
                )
                decision = decide(item, state, now=now, config=config)
                data: dict[str, Any] | None = None
                if decision.action in (Action.SEND, Action.HOLD) and (
                    decision.absorbs or decision.escalated_from is not None
                ):
                    absorbed = await member_data(session, decision.absorbs)
                    data = merge_member_data([request.data, *absorbed])
                    if decision.escalated_from is not None:
                        data["escalated_from"] = decision.escalated_from
                    text = _render(request.model_copy(update={"data": data}), envelope.produced_at)
                status = await apply_decision(
                    session, claimed.id, decision, data=data, text=text if data is not None else None
                )
                expires_at = decision.expires_at
                log.info(
                    "notification decided",
                    kind=request.kind.value,
                    action=decision.action.value,
                    reason=decision.reason,
                    priority=decision.priority,
                    event_id=str(envelope.event_id),
                )
            else:
                text = claimed.text
        if status != "pending":
            if not claimed.created:
                event_id = str(envelope.event_id)
                log.info("notification already decided; skipping", status=status, event_id=event_id)
            return
        if direct:
            if await self._expired_direct(claimed.id, envelope, request):
                return
        elif expires_at is not None and self._clock.now() > expires_at:
            await self._transport.finish(claimed.id, status="expired", error="not delivered before expiry")
            return
        await self._transport.send(
            claimed.id,
            text,
            _options(request, silent=item.silent),
            kind=request.kind.value,
            members=not direct,
            reraise=True,
        )

    async def _claim(
        self,
        session: AsyncSession,
        envelope: EventEnvelope,
        request: NotificationRequest,
        item: Classified,
        text: str,
    ) -> ClaimedRow:
        policy = policy_for(request.kind)
        return await claim_classified(
            session,
            item=item,
            producer=envelope.producer,
            severity=request.severity.value,
            chat_id=self._chat_id,
            text=text,
            template=policy.template,
            template_version=request.template_version,
            data=request.data,
            buttons=[[button.model_dump() for button in row] for row in request.buttons],
            reply_to_message_id=request.reply_to_message_id,
        )

    async def _expired_direct(
        self, notification_id: uuid.UUID, envelope: EventEnvelope, request: NotificationRequest
    ) -> bool:
        """Pre-M4 expiry: older than ``max_message_age_s`` or past the request's ``expires_at``."""
        now = self._clock.now()
        age_s = (now - envelope.produced_at).total_seconds()
        if age_s > self._max_age_s or (request.expires_at is not None and now > request.expires_at):
            limit = f"before {request.expires_at.isoformat()}" if request.expires_at else ""
            await self._transport.finish(
                notification_id,
                status="expired",
                error=f"not delivered {limit or f'within {self._max_age_s:.0f}s'}",
            )
            log.warning("notification expired before delivery", kind=request.kind.value, age_s=round(age_s))
            return True
        return False


def _render(request: NotificationRequest, produced_at: datetime) -> str:
    try:
        return render(request, produced_at=produced_at)
    except RENDER_ERRORS as exc:
        raise PermanentMessageError(f"cannot render notification: {exc!r}") from exc


def _options(request: NotificationRequest, *, silent: bool | None = None) -> dict[str, Any]:
    return telegram_options(
        reply_to_message_id=request.reply_to_message_id,
        silent=request.silent if silent is None else silent,
        buttons=[[button.model_dump() for button in row] for row in request.buttons],
    )

"""Long polling with exactly-once replies (docs/BOT.md).

Per update, in order:

1. ``telegram_updates`` gets the update unless it is known already. A known update that was finished is
   only confirmed again.
2. The router decides (allowlist, rate limit, command). A reply goes to ``alerts.outbox`` with an event ID
   derived from the update ID, so a re-published reply is a duplicate the notifier skips.
3. The update is marked finished, then the getUpdates offset is stored.

A crash anywhere in between makes Telegram send the update again, and the steps above make that harmless.
Database or Redis outages leave the update pending and polling retries; any other error counts against the
update, which is marked "failed" and skipped after three tries so one bad update cannot block the rest.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Protocol

import redis.exceptions
import sqlalchemy.exc
import structlog

from app.core.resilience.backoff import TransientError
from app.notifier.messages import (
    InlineButton,
    NotificationCategory,
    NotificationRequest,
    request_notification,
)
from app.portfolio.bot import Handled
from app.repositories.telegram import (
    claim_update,
    finish_update,
    load_offset,
    load_reply_plan,
    record_failure,
    save_offset,
)
from app.telegram.router import BotAction, CommandRateLimiter, help_reply, reply_event_id, route
from app.telegram.updates import IncomingUpdate, parse_update

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock

log = structlog.get_logger(__name__)

ALLOWED_UPDATES = ("message", "callback_query")
# Failures of the infrastructure, not of the update: retried without counting against the update.
INFRASTRUCTURE_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    TimeoutError,
    TransientError,
    sqlalchemy.exc.OperationalError,
    sqlalchemy.exc.InterfaceError,
    sqlalchemy.exc.TimeoutError,
    redis.exceptions.ConnectionError,
    redis.exceptions.TimeoutError,
)


class UpdateSource(Protocol):
    async def get_updates(
        self, *, offset: int | None, timeout_s: int, allowed_updates: Sequence[str]
    ) -> list[dict[str, Any]]: ...


class PortfolioHandler(Protocol):
    async def handle(self, action: BotAction, update: IncomingUpdate) -> Handled: ...


class ButtonAnswerer(Protocol):
    async def answer_callback_query(self, callback_id: str, text: str = "") -> None: ...

    async def edit_message_buttons(
        self, chat_id: int, message_id: int, buttons: Sequence[Sequence[tuple[str, str]]]
    ) -> None: ...


class UpdateRetryError(Exception):
    """An update failed; polling stops here and the same batch is fetched again."""


class UpdatePoller:
    def __init__(
        self,
        *,
        source: UpdateSource,
        sessions: async_sessionmaker[AsyncSession],
        publisher: StreamPublisher,
        clock: Clock,
        bot_id: int,
        bot_username: str | None,
        chat_id: int,
        allowed_users: frozenset[int],
        limiter: CommandRateLimiter,
        status: Callable[[], Awaitable[dict[str, Any]]],
        poll_timeout_s: int,
        max_text_chars: int,
        reply_ttl_s: float,
        producer: str = "bot",
        beat: Callable[[], None] = lambda: None,
        portfolio: PortfolioHandler | None = None,
        buttons: ButtonAnswerer | None = None,
    ) -> None:
        self._portfolio = portfolio
        self._buttons = buttons
        self._source = source
        self._sessions = sessions
        self._publisher = publisher
        self._clock = clock
        self._bot_id = bot_id
        self._bot_username = bot_username
        self._chat_id = chat_id
        self._allowed = allowed_users
        self._limiter = limiter
        self._status = status
        self._timeout_s = poll_timeout_s
        self._max_text_chars = max_text_chars
        self._reply_ttl = timedelta(seconds=reply_ttl_s)
        self._producer = producer
        self._beat = beat
        self._offset: int | None = None
        self._offset_loaded = False

    async def poll_once(self) -> int:
        """One getUpdates call and its updates, in order. Returns how many updates were finished."""
        if not self._offset_loaded:
            async with self._sessions() as session:
                self._offset = await load_offset(session, bot_id=self._bot_id)
            self._offset_loaded = True
        updates = await self._source.get_updates(
            offset=self._offset, timeout_s=self._timeout_s, allowed_updates=ALLOWED_UPDATES
        )
        finished = 0
        # Every returned update is processed, also one below the offset. After a week without updates Telegram
        # restarts update IDs at a random number and answers an out-of-range offset from the start of its
        # queue; skipping those updates would ignore every new command and poll in a tight loop. Updates that
        # were handled already are recognised in telegram_updates.
        for raw in sorted(updates, key=lambda u: int(u["update_id"])):
            await self.process(raw)
            finished += 1
            self._beat()
        return finished

    async def process(self, raw: dict[str, Any]) -> None:
        incoming = parse_update(raw)
        async with self._sessions() as session, session.begin():
            status = await claim_update(session, incoming, max_text_chars=self._max_text_chars)
        if status == "received":
            try:
                await self._handle(incoming)
            except INFRASTRUCTURE_ERRORS:
                raise
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                async with self._sessions() as session, session.begin():
                    gave_up = await record_failure(session, incoming.update_id, error)
                log.error(
                    "telegram update failed", update_id=incoming.update_id, gave_up=gave_up, error=error[:300]
                )
                if not gave_up:
                    raise UpdateRetryError(error) from exc
        next_offset = incoming.update_id + 1
        async with self._sessions() as session, session.begin():
            await save_offset(session, next_offset, bot_id=self._bot_id)
        self._offset = next_offset  # lower than before only after Telegram restarted update IDs

    async def _handle(self, incoming: IncomingUpdate) -> None:
        decision = route(
            incoming,
            chat_id=self._chat_id,
            allowed_users=self._allowed,
            limiter=self._limiter,
            max_text_chars=self._max_text_chars,
            bot_username=self._bot_username,
        )
        result: dict[str, Any] = {"reason": decision.reason}
        plan = decision.reply
        if decision.action is not None:
            if self._portfolio is None:
                plan = plan or help_reply("unknown_command", command=f"/{decision.action.name}"[:40])
            else:
                handled = await self._portfolio_reply(self._portfolio, incoming, decision.action)
                plan = handled.reply
                # Kept on the finished row too, so the reply stays reproducible for audit.
                result |= {"outcome": handled.outcome, "reply_plan": handled.to_json()}
                await self._answer_button(incoming, handled)
        if plan is not None:
            data = await self._status() if plan.needs_status else plan.data
            request = NotificationRequest(
                kind=plan.kind,
                data=data,
                category=NotificationCategory.REPLY,
                reply_to_message_id=incoming.message_id,
                expires_at=self._clock.now() + self._reply_ttl,
                buttons=[[InlineButton(text=b.text, data=b.data) for b in row] for row in plan.buttons],
            )
            envelope = await request_notification(
                self._publisher,
                self._clock,
                producer=self._producer,
                request=request,
                event_id=reply_event_id(self._bot_id, incoming.update_id),
            )
            result |= {"reply": plan.kind.value, "reply_event_id": str(envelope.event_id)}
        async with self._sessions() as session, session.begin():
            await finish_update(session, incoming.update_id, status=decision.status, result=result)
        log.info(
            "telegram update processed",
            update_id=incoming.update_id,
            status=decision.status,
            reason=decision.reason,
            replied=plan is not None,
        )

    async def _portfolio_reply(
        self, handler: PortfolioHandler, incoming: IncomingUpdate, action: BotAction
    ) -> Handled:
        """The stored reply when this update was handled before a crash; otherwise handle it now."""
        async with self._sessions() as session:
            stored = await load_reply_plan(session, incoming.update_id)
        if stored is not None:
            return Handled.from_json(stored)
        return await handler.handle(action, incoming)

    async def _answer_button(self, incoming: IncomingUpdate, handled: Handled) -> None:
        """Best effort: stop the button's spinner and update its keyboard. Failures only cost cosmetics."""
        if self._buttons is None or incoming.kind != "callback_query":
            return
        try:
            if incoming.callback_id:
                await self._buttons.answer_callback_query(incoming.callback_id, handled.callback_text or "")
            if (
                handled.keyboard is not None
                and incoming.chat_id is not None
                and incoming.message_id is not None
            ):
                rows = [[(b.text, b.data) for b in row] for row in handled.keyboard]
                await self._buttons.edit_message_buttons(incoming.chat_id, incoming.message_id, rows)
        except Exception as exc:
            log.warning(
                "button answer failed",
                update_id=incoming.update_id,
                error=f"{type(exc).__name__}: {exc}"[:200],
            )

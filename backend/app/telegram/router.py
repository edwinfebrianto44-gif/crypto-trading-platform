"""What to do with one update: allowlist, rate limit, command routing (docs/BOT.md).

Pure decisions without I/O, so every rule is unit tested. Only the private chat in TELEGRAM_CHAT_ID, from an
allowed user, gets an answer; anything else is recorded and left unanswered.
"""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.notifier.messages import NotificationKind

if TYPE_CHECKING:
    from app.core.clock import Clock
    from app.telegram.updates import IncomingUpdate

# Shown in the Telegram command menu (setMyCommands) and in the help reply.
BOT_COMMANDS: tuple[tuple[str, str], ...] = (
    ("status", "Kesehatan sistem: service, sumber data, backup"),
    ("help", "Bantuan dan daftar perintah"),
)
# Fixed namespace: the reply to an update always gets the same outbox event ID (exactly-once delivery).
REPLY_NAMESPACE = uuid.UUID("6f1c7a52-3f0e-4c1b-9d61-2a7f4d8e5b10")

HANDLED = "handled"
REJECTED = "rejected"
IGNORED = "ignored"


def reply_event_id(bot_id: int, update_id: int) -> uuid.UUID:
    return uuid.uuid5(REPLY_NAMESPACE, f"reply:{bot_id}:{update_id}")


@dataclass(frozen=True, slots=True)
class ReplyPlan:
    kind: NotificationKind
    data: dict[str, Any] = field(default_factory=dict)
    # The /status reply: the poller fills ``data`` with a health snapshot.
    needs_status: bool = False


@dataclass(frozen=True, slots=True)
class Decision:
    status: str  # handled, rejected or ignored
    reason: str
    reply: ReplyPlan | None = None


class CommandRateLimiter:
    """At most ``limit`` messages per rolling minute; the first one over the limit gets one warning."""

    def __init__(self, limit: int, clock: Clock, window_s: float = 60.0) -> None:
        self._limit = limit
        self._clock = clock
        self._window_s = window_s
        self._seen: deque[float] = deque()
        self._warned_until = float("-inf")

    @property
    def limit(self) -> int:
        return self._limit

    def check(self) -> tuple[bool, bool]:
        """(allowed, warn) for one more message now."""
        now = self._clock.monotonic()
        while self._seen and now - self._seen[0] >= self._window_s:
            self._seen.popleft()
        if len(self._seen) < self._limit:
            self._seen.append(now)
            return True, False
        warn = now >= self._warned_until
        if warn:
            self._warned_until = now + self._window_s
        return False, warn


def command_name(text: str, bot_username: str | None) -> str | None:
    """``/status``, ``/status@this_bot`` and ``/status extra`` give "status"; a command for another bot or
    plain text gives None or the full token."""
    if not text.startswith("/"):
        return None
    head = text.split(maxsplit=1)[0][1:]
    name, _, target = head.partition("@")
    if target and (bot_username is None or target.lower() != bot_username.lower()):
        return head.lower()
    return name.lower()


def _help(reason: str, **extra: Any) -> ReplyPlan:
    return ReplyPlan(
        NotificationKind.REPLY_HELP,
        {"reason": reason, "commands": [list(command) for command in BOT_COMMANDS], **extra},
    )


def route(
    update: IncomingUpdate,
    *,
    chat_id: int,
    allowed_users: frozenset[int],
    limiter: CommandRateLimiter,
    max_text_chars: int,
    bot_username: str | None,
) -> Decision:
    if update.kind == "other":
        return Decision(IGNORED, "not_a_message")
    if update.from_user_id not in allowed_users:
        return Decision(REJECTED, "sender_not_allowed")
    if update.chat_type != "private" or update.chat_id != chat_id:
        return Decision(IGNORED, "not_the_private_chat")
    if update.kind == "callback_query":
        return Decision(IGNORED, "button_without_pending_action")
    if update.forwarded:
        return Decision(IGNORED, "forwarded")
    if update.text is None:
        return Decision(IGNORED, "not_text")
    allowed, warn = limiter.check()
    if not allowed:
        notice = ReplyPlan(NotificationKind.REPLY_NOTICE, {"reason": "rate_limited", "limit": limiter.limit})
        return Decision(REJECTED, "rate_limited", notice if warn else None)
    if len(update.text) > max_text_chars:
        notice = ReplyPlan(NotificationKind.REPLY_NOTICE, {"reason": "too_long", "limit": max_text_chars})
        return Decision(HANDLED, "too_long", notice)
    name = command_name(update.text.strip(), bot_username)
    if name is None:
        return Decision(HANDLED, "free_text", _help("free_text"))
    if name in ("start", "help"):
        return Decision(HANDLED, f"command:{name}", _help(name))
    if name == "status":
        return Decision(
            HANDLED, "command:status", ReplyPlan(NotificationKind.REPLY_STATUS, needs_status=True)
        )
    return Decision(HANDLED, "unknown_command", _help("unknown_command", command=f"/{name}"[:40]))

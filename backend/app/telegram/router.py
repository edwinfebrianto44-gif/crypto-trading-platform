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
    ("beli", "Catat pembelian: /beli BTC 10000"),
    ("jual", "Catat penjualan: /jual BTC 50% terima=6000"),
    ("portfolio", "Nilai pasar dan P/L per posisi"),
    ("profit", "P/L terealisasi dan belum terealisasi"),
    ("detail", "Rincian satu aset: /detail BTC"),
    ("modal", "Modal terbuka per aset"),
    ("riwayat", "Transaksi terakhir"),
    ("lengkapi", "Isi kolom kosong: /lengkapi 12 qty=0,0001"),
    ("hapus_transaksi", "Void transaksi: /hapus_transaksi 12"),
    ("catat", "Simpan catatan: /catat BTC tetap hold"),
    ("paper", "Paper trading: nilai simulasi dan benchmark"),
    ("contoh", "Contoh pesan baru yang belum dikirim: /contoh risiko"),
    ("watchlist", "Aset yang dipantau: /watchlist tambah SOL"),
    ("status", "Kesehatan sistem: service, sumber data, backup"),
    ("help", "Bantuan dan daftar perintah"),
)
# Commands answered by the portfolio handler (app.portfolio.bot); the rest is answered here.
PORTFOLIO_COMMANDS = frozenset(
    {
        "beli",
        "jual",
        "riwayat",
        "modal",
        "portfolio",
        "profit",
        "detail",
        "hapus_transaksi",
        "lengkapi",
        "catat",
        "paper",
        "contoh",
        "watchlist",
    }
)
BUTTON_CHOICES = ("ok", "no")
# Fixed namespace: the reply to an update always gets the same outbox event ID (exactly-once delivery).
REPLY_NAMESPACE = uuid.UUID("6f1c7a52-3f0e-4c1b-9d61-2a7f4d8e5b10")

HANDLED = "handled"
REJECTED = "rejected"
IGNORED = "ignored"


def reply_event_id(bot_id: int, update_id: int) -> uuid.UUID:
    return uuid.uuid5(REPLY_NAMESPACE, f"reply:{bot_id}:{update_id}")


@dataclass(frozen=True, slots=True)
class Button:
    """Inline button; ``data`` is "ok:<pending action id>" or "no:<pending action id>", never trade data."""

    text: str
    data: str


@dataclass(frozen=True, slots=True)
class ReplyPlan:
    kind: NotificationKind
    data: dict[str, Any] = field(default_factory=dict)
    # The /status reply: the poller fills ``data`` with a health snapshot.
    needs_status: bool = False
    buttons: tuple[tuple[Button, ...], ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "data": self.data,
            "buttons": [[{"text": b.text, "data": b.data} for b in row] for row in self.buttons],
        }

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> ReplyPlan:
        rows = tuple(
            tuple(Button(str(b["text"]), str(b["data"])) for b in row) for row in value.get("buttons", [])
        )
        return cls(NotificationKind(value["kind"]), dict(value.get("data") or {}), buttons=rows)


@dataclass(frozen=True, slots=True)
class BotAction:
    """Work for the portfolio handler: a command, free text, or a button press."""

    kind: str  # "command", "text" or "button"
    name: str = ""  # command name, or the button choice ("ok" / "no")
    args: str = ""  # text after the command, the whole text, or the pending action ID


@dataclass(frozen=True, slots=True)
class Decision:
    status: str  # handled, rejected or ignored
    reason: str
    reply: ReplyPlan | None = None
    action: BotAction | None = None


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


def help_reply(reason: str, **extra: Any) -> ReplyPlan:
    return ReplyPlan(
        NotificationKind.REPLY_HELP,
        {"reason": reason, "commands": [list(command) for command in BOT_COMMANDS], **extra},
    )


_help = help_reply


def _button(data: str | None) -> BotAction | None:
    choice, _, pending = (data or "").partition(":")
    if choice not in BUTTON_CHOICES:
        return None
    try:
        uuid.UUID(pending)
    except ValueError:
        return None
    return BotAction("button", choice, pending)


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
        button = _button(update.text)
        if button is None:
            return Decision(IGNORED, "unknown_button")
        if not limiter.check()[0]:
            return Decision(REJECTED, "rate_limited")
        return Decision(HANDLED, f"button:{button.name}", action=button)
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
    text = update.text.strip()
    name = command_name(text, bot_username)
    if name is None:
        return Decision(HANDLED, "free_text", _help("free_text"), action=BotAction("text", args=text))
    if name in ("start", "help"):
        return Decision(HANDLED, f"command:{name}", _help(name))
    if name == "status":
        return Decision(
            HANDLED, "command:status", ReplyPlan(NotificationKind.REPLY_STATUS, needs_status=True)
        )
    if name in PORTFOLIO_COMMANDS:
        parts = text.split(maxsplit=1)
        return Decision(
            HANDLED, f"command:{name}", action=BotAction("command", name, parts[1] if len(parts) > 1 else "")
        )
    return Decision(HANDLED, "unknown_command", _help("unknown_command", command=f"/{name}"[:40]))

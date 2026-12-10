"""Bot decisions without I/O: update parsing, allowlist, rate limit, command routing, reply IDs."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.clock import FakeClock
from app.core.config import BotSettings, ConfigError, load_settings
from app.notifier.messages import NotificationKind
from app.telegram.router import (
    BOT_COMMANDS,
    CommandRateLimiter,
    command_name,
    reply_event_id,
    route,
)
from app.telegram.updates import IncomingUpdate, parse_update

OWNER = 248936256
BOT = "cnyocrypto_bot"


def message(
    text: str | None = "/status", *, user: int = OWNER, chat: int = OWNER, **extra: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "message_id": 77,
        "from": {"id": user, "is_bot": False, "first_name": "Edwin"},
        "chat": {"id": chat, "type": "private" if chat > 0 else "group"},
        "date": 1_796_800_000,
        **extra,
    }
    if text is not None:
        body["text"] = text
    return {"update_id": 1000, "message": body}


def decide(raw: dict[str, Any], *, limiter: CommandRateLimiter | None = None) -> Any:
    return route(
        parse_update(raw),
        chat_id=OWNER,
        allowed_users=frozenset({OWNER}),
        limiter=limiter or CommandRateLimiter(30, FakeClock()),
        max_text_chars=1000,
        bot_username=BOT,
    )


def test_parse_private_text_message() -> None:
    update = parse_update(message("/status"))
    assert update == IncomingUpdate(1000, "message", OWNER, OWNER, "private", 77, "/status", forwarded=False)


def test_parse_forward_callback_and_other_kinds() -> None:
    assert parse_update(message("hi", forward_origin={"type": "user"})).forwarded
    callback = parse_update(
        {
            "update_id": 5,
            "callback_query": {
                "id": "x",
                "from": {"id": OWNER},
                "data": "confirm:abc",
                "message": {"message_id": 9, "chat": {"id": OWNER, "type": "private"}},
            },
        }
    )
    assert (callback.kind, callback.text, callback.message_id) == ("callback_query", "confirm:abc", 9)
    edited = parse_update({"update_id": 6, "edited_message": {"text": "x"}})
    assert edited.kind == "other"
    assert edited.from_user_id is None
    with pytest.raises(ValueError, match="update_id"):
        parse_update({"update_id": "7"})


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("/status", "status"),
        ("/STATUS", "status"),
        ("/status@cnyocrypto_bot", "status"),
        ("/status@CnyoCrypto_Bot extra words", "status"),
        ("/status@other_bot", "status@other_bot"),
        ("status", None),
        ("halo bot", None),
    ],
)
def test_command_name(text: str, name: str | None) -> None:
    assert command_name(text, BOT) == name


def test_status_help_and_start() -> None:
    status = decide(message("/status"))
    assert (status.status, status.reason) == ("handled", "command:status")
    assert status.reply.kind is NotificationKind.REPLY_STATUS
    assert status.reply.needs_status
    for command in ("start", "help"):
        decision = decide(message(f"/{command}"))
        assert decision.reply.kind is NotificationKind.REPLY_HELP
        assert decision.reply.data["reason"] == command
        assert decision.reply.data["commands"] == [list(c) for c in BOT_COMMANDS]


def test_unknown_command_and_free_text_get_the_help() -> None:
    unknown = decide(message("/beli BTC 10000"))
    assert (unknown.reason, unknown.reply.data["command"]) == ("unknown_command", "/beli")
    text = decide(message("berapa harga btc?"))
    assert (text.reason, text.reply.data["reason"]) == ("free_text", "free_text")


def test_strangers_are_rejected_without_a_reply() -> None:
    decision = decide(message("/status", user=111, chat=111))
    assert (decision.status, decision.reason, decision.reply) == ("rejected", "sender_not_allowed", None)


def test_the_owner_outside_the_private_chat_is_ignored() -> None:
    decision = decide(message("/status", chat=-1001234))
    assert (decision.status, decision.reason, decision.reply) == ("ignored", "not_the_private_chat", None)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (message("/status", forward_origin={"type": "user"}), "forwarded"),
        (message(None, sticker={"file_id": "x"}), "not_text"),
        ({"update_id": 3, "edited_message": {"text": "/status"}}, "not_a_message"),
        (
            {
                "update_id": 4,
                "callback_query": {
                    "from": {"id": OWNER},
                    "data": "x",
                    "message": {"message_id": 1, "chat": {"id": OWNER, "type": "private"}},
                },
            },
            "button_without_pending_action",
        ),
    ],
)
def test_ignored_updates(raw: dict[str, Any], reason: str) -> None:
    decision = decide(raw)
    assert (decision.status, decision.reason, decision.reply) == ("ignored", reason, None)


def test_overlong_text_gets_a_notice() -> None:
    decision = decide(message("x" * 1001))
    assert decision.reply.kind is NotificationKind.REPLY_NOTICE
    assert decision.reply.data == {"reason": "too_long", "limit": 1000}


def test_rate_limit_warns_once_per_minute() -> None:
    clock = FakeClock()
    limiter = CommandRateLimiter(3, clock)
    results = [decide(message("/help"), limiter=limiter) for _ in range(5)]
    assert [r.status for r in results] == ["handled", "handled", "handled", "rejected", "rejected"]
    assert results[3].reply.data == {"reason": "rate_limited", "limit": 3}
    assert results[4].reply is None  # one warning per minute
    clock.advance(60)
    assert decide(message("/help"), limiter=limiter).status == "handled"


def test_strangers_do_not_use_up_the_rate_limit() -> None:
    limiter = CommandRateLimiter(1, FakeClock())
    decide(message("/status", user=111, chat=111), limiter=limiter)
    assert decide(message("/help"), limiter=limiter).status == "handled"


def test_reply_event_ids_are_stable_per_bot_and_update() -> None:
    assert reply_event_id(1, 1000) == reply_event_id(1, 1000)
    assert reply_event_id(1, 1000) != reply_event_id(1, 1001)
    assert reply_event_id(1, 1000) != reply_event_id(2, 1000)


def test_allowed_users_default_to_the_chat_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_ALLOWED_USER_IDS", raising=False)
    assert load_settings(BotSettings).allowed_users(OWNER) == frozenset({OWNER})
    monkeypatch.setenv("BOT_ALLOWED_USER_IDS", " 1, 2 ")
    assert load_settings(BotSettings).allowed_users(OWNER) == frozenset({1, 2})
    monkeypatch.setenv("BOT_ALLOWED_USER_IDS", "1,abc")
    with pytest.raises(ConfigError, match="Telegram user ID"):
        load_settings(BotSettings)

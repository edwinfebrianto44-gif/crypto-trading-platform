from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from app.core.resilience.backoff import TransientError
from app.notifier.telegram import (
    MAX_MESSAGE_LENGTH,
    TelegramClient,
    TelegramConflictError,
    TelegramPermanentError,
)

TOKEN = "123456789:AAH4fakeTokenValue_abcdefghijklmnopqr"


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[TelegramClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TelegramClient(http, TOKEN), http


def ok(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


async def test_send_message_posts_html_and_returns_message_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok({"message_id": 42})

    client, http = make_client(handler)
    async with http:
        assert await client.send_message(1001, "<b>hi</b>", disable_notification=True) == 42
    body = json.loads(seen[0].content)
    assert seen[0].url.path.endswith("/sendMessage")
    assert body["chat_id"] == 1001
    assert body["parse_mode"] == "HTML"
    assert body["disable_notification"] is True
    assert body["link_preview_options"] == {"is_disabled": True}


async def test_rate_limit_is_transient_with_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429, json={"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 7}}
        )

    client, http = make_client(handler)
    async with http:
        with pytest.raises(TransientError) as excinfo:
            await client.send_message(1, "x")
    assert excinfo.value.retry_after_s == 7.0


@pytest.mark.parametrize("status", [500, 502, 409])
async def test_server_errors_are_transient(status: int) -> None:
    client, http = make_client(lambda _r: httpx.Response(status, json={"ok": False, "description": "oops"}))
    async with http:
        with pytest.raises(TransientError):
            await client.send_message(1, "x")


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_client_errors_are_permanent(status: int) -> None:
    client, http = make_client(lambda _r: httpx.Response(status, json={"ok": False, "description": "nope"}))
    async with http:
        with pytest.raises(TelegramPermanentError) as excinfo:
            await client.send_message(1, "x")
    assert excinfo.value.status == status


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
async def test_network_errors_are_transient_and_hide_the_token(error: Exception) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    client, http = make_client(handler)
    async with http:
        with pytest.raises(TransientError) as excinfo:
            await client.send_message(1, "x")
    assert TOKEN not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


async def test_error_messages_never_contain_the_token() -> None:
    client, http = make_client(
        lambda _r: httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
    )
    async with http:
        with pytest.raises(TelegramPermanentError) as excinfo:
            await client.get_me()
    assert TOKEN not in str(excinfo.value)


async def test_overlong_message_is_rejected_before_sending() -> None:
    client, http = make_client(lambda _r: pytest.fail("must not send"))
    async with http:
        with pytest.raises(ValueError, match="4096"):
            await client.send_message(1, "x" * (MAX_MESSAGE_LENGTH + 1))


async def test_recent_private_chats_ignores_groups_and_deduplicates() -> None:
    updates = [
        {
            "update_id": 1,
            "message": {"chat": {"id": 7, "type": "private"}, "from": {"id": 7, "username": "me"}},
        },
        {
            "update_id": 2,
            "message": {"chat": {"id": 7, "type": "private"}, "from": {"id": 7, "username": "me"}},
        },
        {"update_id": 3, "message": {"chat": {"id": -5, "type": "group"}, "from": {"id": 9}}},
        {"update_id": 4, "edited_message": {}},
    ]
    client, http = make_client(lambda _r: ok(updates))
    async with http:
        chats = await client.recent_private_chats()
    assert [(c.chat_id, c.username) for c in chats] == [(7, "me")]


async def test_send_document_uploads_multipart_with_caption() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    client, http = make_client(handler)
    async with http:
        message_id = await client.send_document(
            248936256, "backup.dump.enc", b"\x00secret", caption="<b>x</b>"
        )
    assert message_id == 7
    request = seen[0]
    assert request.url.path.endswith("/sendDocument")
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    assert b'name="chat_id"' in body
    assert b"248936256" in body
    assert b'filename="backup.dump.enc"' in body
    assert b"\x00secret" in body
    assert b'name="parse_mode"' in body
    assert b"HTML" in body


async def test_oversized_document_is_rejected_before_sending() -> None:
    client, http = make_client(lambda _r: pytest.fail("must not send"))
    async with http:
        with pytest.raises(ValueError, match="Telegram allows"):
            await client.send_document(1, "big.bin", b"\x00" * (50 * 1024 * 1024 + 1))


async def test_get_updates_long_polls_with_offset_and_a_longer_timeout() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok([{"update_id": 5, "message": {"text": "/status"}}, {"no_id": True}])

    client, http = make_client(handler)
    async with http:
        updates = await client.get_updates(
            offset=5, timeout_s=50, allowed_updates=["message", "callback_query"]
        )
    body = json.loads(seen[0].content)
    assert seen[0].url.path.endswith("/getUpdates")
    assert body == {"timeout": 50, "allowed_updates": ["message", "callback_query"], "offset": 5}
    assert seen[0].extensions["timeout"]["read"] == 65.0  # longer than the long poll itself
    assert updates == [{"update_id": 5, "message": {"text": "/status"}}]


async def test_get_updates_without_offset_omits_it() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok([])

    client, http = make_client(handler)
    async with http:
        assert await client.get_updates(offset=None, timeout_s=1, allowed_updates=["message"]) == []
    assert "offset" not in json.loads(seen[0].content)


async def test_conflict_is_its_own_transient_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409, json={"ok": False, "description": "Conflict: terminated by other getUpdates request"}
        )

    client, http = make_client(handler)
    async with http:
        with pytest.raises(TelegramConflictError) as excinfo:
            await client.get_updates(offset=None, timeout_s=1, allowed_updates=["message"])
    assert isinstance(excinfo.value, TransientError)
    assert excinfo.value.description == "Conflict: terminated by other getUpdates request"
    assert TOKEN not in str(excinfo.value)


async def test_command_menu_and_webhook_info() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/getWebhookInfo"):
            return ok({"url": "https://example.com/hook/secret", "pending_update_count": 0})
        return ok(True)

    client, http = make_client(handler)
    async with http:
        await client.set_my_commands([("status", "Kesehatan sistem")])
        assert await client.get_webhook_info() == "https://example.com/hook/secret"
    assert json.loads(seen[0].content) == {
        "commands": [{"command": "status", "description": "Kesehatan sistem"}],
        "scope": {"type": "all_private_chats"},
    }

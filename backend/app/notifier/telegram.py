"""Minimal Telegram Bot API client.

Errors are classified for the retry logic: rate limits (429, with ``retry_after``), server errors and
network failures are transient; 400/401/403/404 are permanent. Exception messages never contain the
request URL, because Bot API URLs embed the bot token.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.resilience.backoff import TransientError

MAX_MESSAGE_LENGTH = 4096
MAX_CAPTION_LENGTH = 1024
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024


class TelegramPermanentError(Exception):
    """Request rejected in a way retries cannot fix (bad request, invalid token, bot blocked)."""

    def __init__(self, method: str, status: int, description: str) -> None:
        super().__init__(f"telegram {method} failed with HTTP {status}: {description}")
        self.method = method
        self.status = status
        self.description = description


class TelegramConflictError(TransientError):
    """HTTP 409 on getUpdates: another poller or a webhook uses this bot token."""

    def __init__(self, method: str, description: str) -> None:
        super().__init__(f"telegram {method}: HTTP 409 {description}")
        self.description = description


def _keyboard(buttons: Sequence[Sequence[tuple[str, str]]]) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": text, "callback_data": data} for text, data in row] for row in buttons if row
        ]
    }


@dataclass(frozen=True, slots=True)
class BotInfo:
    id: int
    username: str


@dataclass(frozen=True, slots=True)
class ChatInfo:
    chat_id: int
    chat_type: str
    user_id: int | None
    username: str | None
    first_name: str | None


class TelegramClient:
    def __init__(
        self, http: httpx.AsyncClient, token: str, *, api_base: str = "https://api.telegram.org"
    ) -> None:
        self._http = http
        self._base = f"{api_base.rstrip('/')}/bot{token}"

    async def get_me(self) -> BotInfo:
        result = await self._call("getMe", {})
        return BotInfo(id=int(result["id"]), username=str(result.get("username", "")))

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
        buttons: Sequence[Sequence[tuple[str, str]]] | None = None,
    ) -> int:
        """``buttons``: rows of (label, callback data) shown as an inline keyboard."""
        if len(text) > MAX_MESSAGE_LENGTH:
            raise ValueError(f"message is {len(text)} characters; Telegram allows {MAX_MESSAGE_LENGTH}")
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
            "disable_notification": disable_notification,
        }
        if reply_to_message_id is not None:
            payload["reply_parameters"] = {
                "message_id": reply_to_message_id,
                "allow_sending_without_reply": True,
            }
        if buttons:
            payload["reply_markup"] = _keyboard(buttons)
        result = await self._call("sendMessage", payload)
        return int(result["message_id"])

    async def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        """Stop the button's loading indicator; ``text`` shows as a short notice in the app."""
        payload: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:200]
        await self._call("answerCallbackQuery", payload)

    async def edit_message_buttons(
        self, chat_id: int, message_id: int, buttons: Sequence[Sequence[tuple[str, str]]]
    ) -> None:
        """Replace the inline keyboard of a sent message; no rows removes it."""
        await self._call(
            "editMessageReplyMarkup",
            {"chat_id": chat_id, "message_id": message_id, "reply_markup": _keyboard(buttons)},
        )

    async def get_updates(
        self, *, offset: int | None, timeout_s: int, allowed_updates: Sequence[str]
    ) -> list[dict[str, Any]]:
        """Long polling. Passing ``offset`` confirms every update below it, so Telegram drops them."""
        payload: dict[str, Any] = {"timeout": timeout_s, "allowed_updates": list(allowed_updates)}
        if offset is not None:
            payload["offset"] = offset
        result = await self._post(
            "getUpdates", json=payload, request_timeout=httpx.Timeout(timeout_s + 15.0, connect=10.0)
        )
        if not isinstance(result, list):
            return []
        return [u for u in result if isinstance(u, dict) and isinstance(u.get("update_id"), int)]

    async def get_webhook_info(self) -> str:
        """URL of the webhook set on this bot, or an empty string."""
        result = await self._call("getWebhookInfo", {})
        return str((result or {}).get("url") or "")

    async def set_my_commands(
        self, commands: Sequence[tuple[str, str]], *, scope: str = "all_private_chats"
    ) -> None:
        """Command menu shown by Telegram apps."""
        await self._call(
            "setMyCommands",
            {
                "commands": [{"command": name, "description": text} for name, text in commands],
                "scope": {"type": scope},
            },
        )

    async def recent_private_chats(self) -> list[ChatInfo]:
        """Private chats in pending updates (without consuming them). Used once during setup."""
        result = await self._call("getUpdates", {"timeout": 0, "allowed_updates": ["message"]})
        chats: dict[int, ChatInfo] = {}
        for update in result:
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            if chat.get("type") != "private":
                continue
            sender = message.get("from") or {}
            chats[int(chat["id"])] = ChatInfo(
                chat_id=int(chat["id"]),
                chat_type="private",
                user_id=int(sender["id"]) if "id" in sender else None,
                username=sender.get("username"),
                first_name=sender.get("first_name"),
            )
        return list(chats.values())

    async def send_document(
        self,
        chat_id: int,
        filename: str,
        content: bytes,
        *,
        caption: str = "",
        disable_notification: bool = True,
    ) -> int:
        """Upload a file (multipart). Bots may send files up to 50 MB."""
        if len(content) > MAX_DOCUMENT_BYTES:
            raise ValueError(f"document is {len(content)} bytes; Telegram allows {MAX_DOCUMENT_BYTES}")
        if len(caption) > MAX_CAPTION_LENGTH:
            raise ValueError(f"caption is {len(caption)} characters; Telegram allows {MAX_CAPTION_LENGTH}")
        fields = {
            "chat_id": str(chat_id),
            "disable_notification": "true" if disable_notification else "false",
        }
        if caption:
            fields |= {"caption": caption, "parse_mode": "HTML"}
        result = await self._post(
            "sendDocument", data=fields, files={"document": (filename, content, "application/octet-stream")}
        )
        return int(result["message_id"])

    async def _call(self, method: str, payload: dict[str, Any]) -> Any:
        return await self._post(method, json=payload)

    async def _post(
        self,
        method: str,
        *,
        json: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        request_timeout: httpx.Timeout | None = None,
    ) -> Any:
        try:
            response = await self._http.post(
                f"{self._base}/{method}",
                json=json,
                data=data,
                files=files,
                timeout=request_timeout if request_timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.TimeoutException:
            raise TransientError(f"telegram {method}: timeout") from None
        except httpx.TransportError as exc:
            raise TransientError(f"telegram {method}: {type(exc).__name__}") from None

        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        description = str(body.get("description", response.reason_phrase))[:300]

        if response.status_code == 200 and body.get("ok") is True:
            return body.get("result")
        if response.status_code == 429:
            retry_after = (body.get("parameters") or {}).get("retry_after")
            raise TransientError(
                f"telegram {method}: rate limited",
                retry_after_s=float(retry_after) if retry_after is not None else None,
            )
        if response.status_code == 409:
            raise TelegramConflictError(method, description)
        if response.status_code >= 500:
            raise TransientError(f"telegram {method}: HTTP {response.status_code} {description}")
        raise TelegramPermanentError(method, response.status_code, description)

"""Persistence for incoming Telegram updates and the bot's state (docs/BOT.md)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models import BotState, TelegramUpdate

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.telegram.updates import IncomingUpdate

OFFSET_KEY = "telegram_offset"
MAX_FAILURES = 3


async def claim_update(session: AsyncSession, incoming: IncomingUpdate, *, max_text_chars: int) -> str:
    """Store the update unless it is known already. Returns its status ("received" when not processed yet)."""
    stmt = (
        insert(TelegramUpdate)
        .values(
            update_id=incoming.update_id,
            kind=incoming.kind,
            from_user_id=incoming.from_user_id,
            chat_id=incoming.chat_id,
            chat_type=incoming.chat_type,
            message_id=incoming.message_id,
            text=incoming.text[:max_text_chars] if incoming.text is not None else None,
            status="received",
        )
        .on_conflict_do_nothing(index_elements=["update_id"])
    )
    await session.execute(stmt)
    status: str = (
        await session.execute(
            select(TelegramUpdate.status).where(TelegramUpdate.update_id == incoming.update_id)
        )
    ).scalar_one()
    return status


async def finish_update(
    session: AsyncSession, update_id: int, *, status: str, result: dict[str, Any], error: str | None = None
) -> None:
    await session.execute(
        update(TelegramUpdate)
        .where(TelegramUpdate.update_id == update_id)
        .values(status=status, result=result, error=error, handled_at=func.now())
    )


async def record_failure(session: AsyncSession, update_id: int, error: str) -> bool:
    """Count a processing error. Returns True when the update is given up on (status "failed")."""
    attempts: int = (
        await session.execute(
            update(TelegramUpdate)
            .where(TelegramUpdate.update_id == update_id)
            .values(attempts=TelegramUpdate.attempts + 1, error=error[:500])
            .returning(TelegramUpdate.attempts)
        )
    ).scalar_one()
    if attempts < MAX_FAILURES:
        return False
    await finish_update(
        session, update_id, status="failed", result={"reason": "processing_error"}, error=error[:500]
    )
    return True


async def store_reply_plan(session: AsyncSession, update_id: int, plan: dict[str, Any]) -> None:
    """Keep the reply of a command that changed data, in the same transaction as the change."""
    await session.execute(
        update(TelegramUpdate)
        .where(TelegramUpdate.update_id == update_id)
        .values(result={"reply_plan": plan})
    )


async def load_reply_plan(session: AsyncSession, update_id: int) -> dict[str, Any] | None:
    result = (
        await session.execute(select(TelegramUpdate.result).where(TelegramUpdate.update_id == update_id))
    ).scalar_one_or_none()
    plan = (result or {}).get("reply_plan")
    return plan if isinstance(plan, dict) else None


async def load_offset(session: AsyncSession, *, bot_id: int) -> int | None:
    """The stored getUpdates offset, or None when it belongs to another bot (TELEGRAM_BOT_TOKEN replaced).

    Update IDs are counted per bot, so another bot's offset could make Telegram drop this bot's updates.
    """
    value = (
        await session.execute(select(BotState.value).where(BotState.key == OFFSET_KEY))
    ).scalar_one_or_none() or {}
    offset = value.get("offset")
    if value.get("bot_id") != bot_id or not isinstance(offset, int):
        return None
    return offset


async def save_offset(session: AsyncSession, offset: int, *, bot_id: int) -> None:
    """Store the offset as given. It may move backwards: Telegram restarts update IDs after a quiet week."""
    stmt = insert(BotState).values(key=OFFSET_KEY, value={"offset": offset, "bot_id": bot_id})
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["key"], set_={"value": stmt.excluded.value, "updated_at": func.now()}
        )
    )


async def delete_updates_before(session: AsyncSession, cutoff: datetime) -> int:
    result = await session.execute(delete(TelegramUpdate).where(TelegramUpdate.received_at < cutoff))
    return int(getattr(result, "rowcount", 0) or 0)


async def update_counts_since(session: AsyncSession, since: datetime) -> dict[str, int]:
    rows = (
        await session.execute(
            select(TelegramUpdate.status, func.count())
            .where(TelegramUpdate.received_at >= since)
            .group_by(TelegramUpdate.status)
        )
    ).all()
    return {status: int(count) for status, count in rows}

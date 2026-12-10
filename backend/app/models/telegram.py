"""Incoming Telegram updates and the bot's durable state (migration 0009, docs/BOT.md)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Integer, Text, func
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

UPDATE_STATUSES = ("received", "handled", "rejected", "ignored", "failed")


class TelegramUpdate(Base):
    """One row per update from getUpdates: idempotency (a resent update is recognised) and audit."""

    __tablename__ = "telegram_updates"
    __table_args__ = (
        CheckConstraint(
            "status IN ('received', 'handled', 'rejected', 'ignored', 'failed')", name="status_valid"
        ),
        CheckConstraint("kind IN ('message', 'callback_query', 'other')", name="kind_valid"),
        Index("ix_telegram_updates_received_at", "received_at"),
    )

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    from_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    chat_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # At most BOT_MAX_TEXT_CHARS characters of the message.
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # Processing errors other than database or Redis outages; the update is "failed" after three.
    attempts: Mapped[int] = mapped_column(Integer, server_default=sql_text("0"), nullable=False)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )


class BotState(Base):
    """Small key/value state, for example the getUpdates offset."""

    __tablename__ = "bot_state"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

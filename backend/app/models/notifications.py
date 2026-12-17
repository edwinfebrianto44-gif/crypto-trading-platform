"""Notification history.

One row per outbox message; the unique ``outbox_event_id`` makes delivery idempotent. Since migration 0014
the rows also carry the orchestrator's decision (priority, category, dedupe and group keys) and form the held
queue (``status = 'queued'`` until ``deliver_after``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

NOTIFICATION_STATUSES = ("pending", "queued", "sent", "failed", "expired", "suppressed", "aggregated")
NOTIFICATION_CATEGORIES = ("reply", "portfolio", "analysis", "news", "system")
NOTIFICATION_PRIORITIES = ("P0", "P1", "P2", "P3")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'queued', 'sent', 'failed', 'expired', 'suppressed', 'aggregated')",
            name="status_valid",
        ),
        CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name="severity_valid"),
        CheckConstraint("priority IN ('P0', 'P1', 'P2', 'P3')", name="priority_valid"),
        CheckConstraint(
            "category IN ('reply', 'portfolio', 'analysis', 'news', 'system')", name="category_valid"
        ),
        CheckConstraint("(category = 'reply') = (priority IS NULL)", name="priority_null_iff_reply"),
        CheckConstraint(
            "(status = 'aggregated') = (aggregated_into IS NOT NULL)", name="aggregated_into_iff_aggregated"
        ),
        CheckConstraint(
            "status <> 'suppressed' OR suppressed_reason IS NOT NULL", name="suppressed_reason_required"
        ),
        Index("ix_notifications_requested_at", sql_text("requested_at DESC")),
        Index(
            "ix_notifications_dedupe_key_requested_at",
            "dedupe_key",
            sql_text("requested_at DESC"),
            postgresql_where=sql_text("dedupe_key IS NOT NULL"),
        ),
        Index("ix_notifications_status_priority_requested_at", "status", "priority", "requested_at"),
        Index(
            "ix_notifications_group_key_requested_at",
            "group_key",
            "requested_at",
            postgresql_where=sql_text("group_key IS NOT NULL"),
        ),
        Index("ix_notifications_queued", "deliver_after", postgresql_where=sql_text("status = 'queued'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    outbox_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True, nullable=False)
    producer: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Rendered message as sent to Telegram. The attribute name shadows sqlalchemy.text, hence sql_text above.
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, server_default=sql_text("0"), nullable=False)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Orchestrator columns (migration 0014). NULL priority means the reply lane (category 'reply'). The
    # default 'P3' keeps pre-M4 inserts valid; evaluates_none() makes the ORM write an explicit None as NULL
    # instead of leaving the column to that default.
    priority: Mapped[str | None] = mapped_column(
        Text().evaluates_none(), server_default=sql_text("'P3'"), nullable=True
    )
    category: Mapped[str] = mapped_column(Text, server_default=sql_text("'system'"), nullable=False)
    dedupe_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    group_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Candle or event span of the request (containment of a lower-timeframe move, R4).
    span_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    span_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Severity rank for escalation against the last sent row of a group (R8).
    level_rank: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Held until (quiet hours, digest, budget, settle); only meaningful while status is 'queued'.
    deliver_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suppressed_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    aggregated_into: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    template: Mapped[str | None] = mapped_column(Text, nullable=True)
    template_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Request data without secrets, and the inline keyboard of replies sent from the queue.
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    buttons: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql_text("'[]'::jsonb"), nullable=False)
    silent: Mapped[bool] = mapped_column(Boolean, server_default=sql_text("false"), nullable=False)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

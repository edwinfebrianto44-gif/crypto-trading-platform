"""
Webhook and Signal models — webhook event logging and trading signal processing.

Webhook events capture the raw incoming data from TradingView.
Trading signals represent the parsed, validated signal ready for execution.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class WebhookEvent(BaseModel):
    __tablename__ = "webhook_events"

    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    signal_id: Mapped[str] = mapped_column(
        String(200), unique=True, nullable=False, index=True,
        comment="Idempotency key — prevents duplicate processing",
    )
    source_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    validation_status: Mapped[str] = mapped_column(
        String(20), nullable=False  # VALID, INVALID, DUPLICATE, EXPIRED
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    strategy: Mapped["Strategy | None"] = relationship(
        back_populates="webhook_events"
    )
    signal: Mapped["TradingSignal | None"] = relationship(
        back_populates="webhook_event", uselist=False
    )


class TradingSignal(BaseModel):
    __tablename__ = "trading_signals"

    webhook_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("webhook_events.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    strategy_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    symbol: Mapped[str] = mapped_column(String(30), nullable=False)
    action: Mapped[str] = mapped_column(
        String(10), nullable=False  # BUY, SELL, CLOSE
    )
    price: Mapped[str] = mapped_column(
        String(30), nullable=False,
        comment="Signal price stored as string for Decimal precision",
    )
    status: Mapped[str] = mapped_column(
        String(20), default="PENDING", nullable=False, index=True
        # PENDING, PROCESSING, EXECUTED, REJECTED, FAILED
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    signal_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    webhook_event: Mapped["WebhookEvent"] = relationship(
        back_populates="signal"
    )
    strategy: Mapped["Strategy"] = relationship(back_populates="signals")
    order: Mapped["Order | None"] = relationship(
        back_populates="signal", uselist=False
    )

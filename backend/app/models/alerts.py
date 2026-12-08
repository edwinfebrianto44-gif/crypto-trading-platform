"""Market alerts: every candidate the analysis produces, with the gate's decision.

One row per (kind, market, timeframe, candle). The unique key makes evaluation idempotent when a candle
event is delivered twice. Status:
- ``PENDING``: waiting for confirmation (higher timeframe close, or the next candle);
- ``SENT``: passed the gate and queued for Telegram;
- ``SHADOW``: passed the gate but not sent, because shadow mode sends only HIGH and EXTREME;
- ``SUPPRESSED``: held back; ``suppression_reason`` says why (not confirmed, cooldown, ...).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ALERT_KINDS = ("price_movement", "volume_anomaly")
ALERT_STATUSES = ("PENDING", "SENT", "SHADOW", "SUPPRESSED")
ALERT_SEVERITIES = ("MODERATE", "HIGH", "EXTREME")


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("kind IN ('price_movement', 'volume_anomaly')", name="kind_valid"),
        CheckConstraint("status IN ('PENDING', 'SENT', 'SHADOW', 'SUPPRESSED')", name="status_valid"),
        CheckConstraint("severity IN ('MODERATE', 'HIGH', 'EXTREME')", name="severity_valid"),
        CheckConstraint("direction IN ('up', 'down')", name="direction_valid"),
        Index(
            "uq_alerts_kind_market_id_timeframe_candle_open_time",
            "kind",
            "market_id",
            "timeframe",
            "candle_open_time",
            unique=True,
        ),
        Index("ix_alerts_created_at", text("created_at DESC")),
        Index("ix_alerts_pending", "market_id", postgresql_where=text("status = 'PENDING'")),
        Index(
            "ix_alerts_unpublished",
            "decided_at",
            postgresql_where=text("status = 'SENT' AND published_at IS NULL"),
        ),
        Index("ix_alerts_asset_kind_decided_at", "asset", "kind", text("decided_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    market_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False
    )
    asset: Mapped[str] = mapped_column(Text, nullable=False)
    timeframe: Mapped[str] = mapped_column(Text, nullable=False)
    candle_open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    direction: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    suppression_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirm_by: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Evidence: z-scores, baselines, prices, sample sizes. Confirmation: how the candidate was confirmed.
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    confirmation: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Outbox event ID, fixed when the alert is decided SENT. Publishing is retried until ``published_at`` is
    # set; the notifier deduplicates on this ID, so a retry after a crash cannot send twice.
    notification_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

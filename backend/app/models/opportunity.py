"""Opportunity scanner records (migration 0018, SPEC B.7 M8, ``opportunity_rules``).

One ``opportunities`` row per validated bullish setup (market, timeframe, signal candle, setup, detector
version): IDR plan prices, costs, evidence and grade, and its lifecycle. Permanent.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

EVIDENCE_GRADES = ("A", "B", "C", "D")
OPPORTUNITY_STATUSES = ("open", "expired", "invalidated", "reached_level")
# Plan prices in IDR.
PRICE_PRECISION = (30, 10)


def _one_of(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def _price() -> Mapped[Decimal]:
    return mapped_column(Numeric(*PRICE_PRECISION), nullable=False)


class Opportunity(Base):
    """One opportunity plan: watch zone, invalidation, chase limit, levels, costs, evidence, grade, expiry."""

    __tablename__ = "opportunities"
    __table_args__ = (
        CheckConstraint(_one_of("evidence_grade", EVIDENCE_GRADES), name="evidence_grade_valid"),
        CheckConstraint(_one_of("status", OPPORTUNITY_STATUSES), name="status_valid"),
        # One plan per signal; the full convention name would exceed PostgreSQL's 63 characters.
        UniqueConstraint(
            "market_id",
            "timeframe",
            "signal_open_time",
            "setup_name",
            "detector_version",
            name="uq_opportunities_signal",
        ),
        Index("ix_opportunities_status_expires_at", "status", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    asset_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    market_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False
    )
    timeframe: Mapped[str] = mapped_column(Text, nullable=False)
    setup_name: Mapped[str] = mapped_column(Text, nullable=False)
    # Open time of the signal candle (the ta_signals row).
    signal_open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    detector_version: Mapped[int] = mapped_column(Integer, nullable=False)
    price_refs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    watch_zone_low: Mapped[Decimal] = _price()
    watch_zone_high: Mapped[Decimal] = _price()
    invalidation_price: Mapped[Decimal] = _price()
    chase_limit_price: Mapped[Decimal] = _price()
    reference_levels: Mapped[list[Any]] = mapped_column(
        JSONB, server_default=sql_text("'[]'::jsonb"), nullable=False
    )
    costs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    evidence_grade: Mapped[str] = mapped_column(Text, nullable=False)
    # The signal_stats row the grade came from; a deleted stats row leaves the stored grade.
    stats_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("signal_stats.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    rules_version: Mapped[int] = mapped_column(Integer, nullable=False)

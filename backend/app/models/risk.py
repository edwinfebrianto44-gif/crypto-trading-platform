"""Risk agent records for the real portfolio (migration 0017, SPEC B.6 M7).

``portfolio_alerts`` holds one row per stored evaluation change of a held asset: a level change, a Bearish
level broken on a 1h close, Bearish within reach while ELEVATED, a data gap. Permanent (daily critical dump).
The hysteresis state lives in ``bot_state`` (key ``risk:state:<portfolio>:<asset>``), not here.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, func
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ALERT_KINDS = ("risk_level", "scenario_level", "data_gap", "news_impact")
RISK_LEVELS = ("NORMAL", "WATCH", "ELEVATED", "HIGH", "CRITICAL", "INSUFFICIENT")
ALERT_STATUSES = ("recorded", "notified", "suppressed")


def _one_of(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class PortfolioAlert(Base):
    """One stored risk evaluation: level, the 10 answers with evidence, scenarios and the price references."""

    __tablename__ = "portfolio_alerts"
    __table_args__ = (
        CheckConstraint(_one_of("kind", ALERT_KINDS), name="kind_valid"),
        CheckConstraint(_one_of("level", RISK_LEVELS), name="level_valid"),
        CheckConstraint(_one_of("previous_level", RISK_LEVELS), name="previous_level_valid"),
        CheckConstraint(_one_of("status", ALERT_STATUSES), name="status_valid"),
        Index(
            "ix_portfolio_alerts_portfolio_id_asset_symbol_created_at",
            "portfolio_id",
            "asset_symbol",
            sql_text("created_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id"), nullable=False
    )
    asset_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # The evaluation the row describes (candle close or pass time); created_at is the insert time.
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    # NULL for the first evaluation of an asset.
    previous_level: Mapped[str | None] = mapped_column(Text, nullable=True)
    rules_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # The 10 answers (code, yes/no/unknown, evidence numbers), in question order.
    checklist: Mapped[list[Any]] = mapped_column(
        JSONB, server_default=sql_text("'[]'::jsonb"), nullable=False
    )
    scenarios: Mapped[list[Any]] = mapped_column(
        JSONB, server_default=sql_text("'[]'::jsonb"), nullable=False
    )
    # Primary/secondary reference prices, their age, and k = P_idr / close_usdt.
    price_refs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    # Makes inserts idempotent across restarts.
    dedupe_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # Precision of HIGH/CRITICAL after 4 h ({fell_further: ..., ...}); NULL until measured.
    outcome_4h: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

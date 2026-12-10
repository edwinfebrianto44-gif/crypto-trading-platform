"""Exchange rates, prices used for valuations, and portfolio snapshots (migration 0011, docs/PORTFOLIO.md)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

IDR = Numeric(24, 2)
PRICE = Numeric(30, 10)
RATE = Numeric(20, 6)


class FxRate(Base):
    """USDT/IDR quotes fetched for valuations (Binance ``USDTIDR`` book ticker)."""

    __tablename__ = "fx_rates"
    __table_args__ = (
        CheckConstraint("pair IN ('USDT/IDR', 'USD/IDR')", name="pair_valid"),
        CheckConstraint("rate > 0", name="rate_positive"),
        Index("ix_fx_rates_pair_observed_at", "pair", sql_text("observed_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    pair: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    bid: Mapped[Decimal | None] = mapped_column(RATE, nullable=True)
    ask: Mapped[Decimal | None] = mapped_column(RATE, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PortfolioPrice(Base):
    """A price that a valuation used, so every reported value can be recomputed later."""

    __tablename__ = "portfolio_price_history"
    __table_args__ = (
        CheckConstraint("ref IN ('IDX', 'BIDR', 'BUSD')", name="ref_valid"),
        Index("ix_portfolio_price_history_asset_symbol", "asset_symbol", sql_text("captured_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    asset_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    ref: Mapped[str] = mapped_column(Text, nullable=False)
    price_idr: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    native_price: Mapped[Decimal | None] = mapped_column(PRICE, nullable=True)
    native_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    usdt_idr: Mapped[Decimal | None] = mapped_column(RATE, nullable=True)
    age_s: Mapped[float] = mapped_column(Float, nullable=False)
    stale: Mapped[bool] = mapped_column(Boolean, nullable=False)


class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"
    __table_args__ = (
        UniqueConstraint("portfolio_id", "taken_at", "kind"),
        CheckConstraint("kind IN ('hourly', 'daily', 'transaction', 'on_demand')", name="kind_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id"), nullable=False
    )
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    primary_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_basis_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    market_value_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    unrealized_pnl_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    unrealized_pnl_pct: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    realized_pnl_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    est_exit_value_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    is_complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    usdt_idr: Mapped[Decimal | None] = mapped_column(RATE, nullable=True)
    positions: Mapped[list[Any]] = mapped_column(
        JSONB, server_default=sql_text("'[]'::jsonb"), nullable=False
    )
    assumptions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )

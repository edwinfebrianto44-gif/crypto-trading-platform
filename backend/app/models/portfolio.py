"""Portfolio ledger (migration 0010, docs/PORTFOLIO.md).

The ledger is append-only: a correction voids a transaction instead of deleting it, and ``/lengkapi`` may
only fill columns that are still empty. Positions are a cache rebuilt from the ledger in the same database
transaction as every ledger change.
"""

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
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

IDR = Numeric(24, 2)
PRICE = Numeric(30, 10)
QUANTITY = Numeric(38, 18)


class Portfolio(Base):
    """``utama`` (real trades, default) and ``simulasi`` (practice), seeded by the migration."""

    __tablename__ = "portfolios"
    __table_args__ = (
        CheckConstraint("kind IN ('real', 'simulation')", name="kind_valid"),
        CheckConstraint("base_currency = 'IDR'", name="base_currency_idr"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    owner_telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    base_currency: Mapped[str] = mapped_column(Text, server_default="IDR", nullable=False)
    default_exchange: Mapped[str] = mapped_column(Text, server_default="ajaib", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PortfolioTransaction(Base):
    """One buy or sell as the user reported it. ``seq`` is the ID shown to the user (#12)."""

    __tablename__ = "portfolio_transactions"
    __table_args__ = (
        CheckConstraint(
            "asset_symbol = upper(asset_symbol) AND asset_symbol ~ '^[A-Z0-9]{2,10}$'",
            name="asset_symbol_valid",
        ),
        CheckConstraint("side IN ('buy', 'sell')", name="side_valid"),
        CheckConstraint("status IN ('complete', 'incomplete', 'voided')", name="status_valid"),
        CheckConstraint("(status = 'voided') = (voided_at IS NOT NULL)", name="void_consistent"),
        CheckConstraint(
            "quantity_source IS NULL OR quantity_source IN ('user', 'estimated_from_price')",
            name="quantity_source_valid",
        ),
        CheckConstraint("(quantity IS NULL) = (quantity_source IS NULL)", name="quantity_source_set"),
        CheckConstraint("quantity IS NULL OR quantity > 0", name="quantity_positive"),
        CheckConstraint("price_idr IS NULL OR price_idr > 0", name="price_positive"),
        CheckConstraint(
            "(cash_idr IS NULL OR cash_idr >= 0) AND (fee_idr IS NULL OR fee_idr >= 0) "
            "AND (tax_idr IS NULL OR tax_idr >= 0)",
            name="amounts_not_negative",
        ),
        CheckConstraint(
            "sell_fraction IS NULL OR (side = 'sell' AND sell_fraction > 0 AND sell_fraction <= 1)",
            name="sell_fraction_valid",
        ),
        CheckConstraint("source IN ('telegram', 'cli')", name="source_valid"),
        CheckConstraint("parse_method IN ('command', 'pattern', 'llm')", name="parse_method_valid"),
        Index("ix_portfolio_transactions_portfolio_id", "portfolio_id", "asset_symbol", "executed_at", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True, nullable=False)
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id"), nullable=False
    )
    asset_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # Buy: all money that left the balance (fees included). Sell: all money received (after fees and tax).
    cash_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    quantity: Mapped[Decimal | None] = mapped_column(QUANTITY, nullable=True)
    quantity_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Sell by percentage when the quantity is unknown (0.5 = 50%, 1 = everything).
    sell_fraction: Mapped[Decimal | None] = mapped_column(Numeric(9, 8), nullable=True)
    price_idr: Mapped[Decimal | None] = mapped_column(PRICE, nullable=True)
    fee_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    tax_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    exchange: Mapped[str] = mapped_column(Text, server_default="ajaib", nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    parse_method: Mapped[str] = mapped_column(Text, nullable=False)
    source_update_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # tg:<chat_id>:<message_id> or pa:<pending action id>; a redelivered message cannot record twice.
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    replaces_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolio_transactions.id"), nullable=True
    )
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    void_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class PortfolioPosition(Base):
    """Cache of one asset's position, rebuilt from the ledger (``app.portfolio.ledger.rebuild``)."""

    __tablename__ = "portfolio_positions"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'closed')", name="status_valid"),
        CheckConstraint(
            "(quantity IS NULL OR quantity >= 0) AND (cost_basis_idr IS NULL OR cost_basis_idr >= 0)",
            name="not_negative",
        ),
    )

    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id"), primary_key=True
    )
    asset_symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    # None: a purchase without quantity makes the quantity unknown.
    quantity: Mapped[Decimal | None] = mapped_column(QUANTITY, nullable=True)
    quantity_estimated: Mapped[bool] = mapped_column(
        Boolean, server_default=sql_text("false"), nullable=False
    )
    cost_basis_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    avg_cost_idr: Mapped[Decimal | None] = mapped_column(PRICE, nullable=True)
    realized_pnl_idr: Mapped[Decimal | None] = mapped_column(IDR, nullable=True)
    total_bought_idr: Mapped[Decimal] = mapped_column(IDR, server_default="0", nullable=False)
    total_sold_idr: Mapped[Decimal] = mapped_column(IDR, server_default="0", nullable=False)
    fees_known_idr: Mapped[Decimal] = mapped_column(IDR, server_default="0", nullable=False)
    taxes_known_idr: Mapped[Decimal] = mapped_column(IDR, server_default="0", nullable=False)
    transactions: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    incomplete_transactions: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    is_complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ledger_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_transaction_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PortfolioNote(Base):
    """User notes and decisions (/catat), and revisions made by /lengkapi (old and new values)."""

    __tablename__ = "portfolio_notes"
    __table_args__ = (
        CheckConstraint("kind IN ('user', 'decision', 'revision', 'system')", name="kind_valid"),
        CheckConstraint("length(text) <= 2000", name="text_length"),
        Index("ix_portfolio_notes_portfolio_id", "portfolio_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id"), nullable=False
    )
    asset_symbol: Mapped[str | None] = mapped_column(Text, nullable=True)
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolio_transactions.id"), nullable=True
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    source_update_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class PendingAction(Base):
    """A button or question waiting for the user: undo, confirm a free-text transaction, void, quantity."""

    __tablename__ = "pending_actions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('record_transaction', 'complete_transaction', 'void_transaction', 'watchlist_change')",
            name="kind_valid",
        ),
        CheckConstraint("status IN ('pending', 'confirmed', 'cancelled', 'expired')", name="status_valid"),
        Index(
            "uq_pending_actions_one_question",
            "kind",
            unique=True,
            postgresql_where=sql_text("status = 'pending' AND kind = 'complete_transaction'"),
        ),
        Index("ix_pending_actions_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_update_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )

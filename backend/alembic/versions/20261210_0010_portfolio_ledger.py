"""Portfolio ledger: portfolios, transactions, positions, notes, pending actions (docs/PORTFOLIO.md).

Plain PostgreSQL tables (no hypertables, no retention): they are part of the daily critical backup.

Revision ID: 0010_portfolio_ledger
Revises: 0009_telegram_inbound
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_portfolio_ledger"
down_revision: str | None = "0009_telegram_inbound"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IDR = sa.Numeric(24, 2)
PRICE = sa.Numeric(30, 10)
QUANTITY = sa.Numeric(38, 18)


def _uuid_pk() -> sa.Column[object]:
    return sa.Column(
        "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
    )


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "portfolios",
        _uuid_pk(),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("owner_telegram_user_id", sa.BigInteger(), nullable=True),
        sa.Column("base_currency", sa.Text(), server_default="IDR", nullable=False),
        sa.Column("default_exchange", sa.Text(), server_default="ajaib", nullable=False),
        _now("created_at"),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_portfolios"),
        sa.UniqueConstraint("code", name="uq_portfolios_code"),
        sa.CheckConstraint("kind IN ('real', 'simulation')", name="ck_portfolios_kind_valid"),
        sa.CheckConstraint("base_currency = 'IDR'", name="ck_portfolios_base_currency_idr"),
    )
    op.execute(
        "INSERT INTO portfolios (code, kind) VALUES ('utama', 'real'), ('simulasi', 'simulation')"
    )

    op.create_table(
        "portfolio_transactions",
        _uuid_pk(),
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("cash_idr", IDR, nullable=True),
        sa.Column("quantity", QUANTITY, nullable=True),
        sa.Column("quantity_source", sa.Text(), nullable=True),
        sa.Column("sell_fraction", sa.Numeric(9, 8), nullable=True),
        sa.Column("price_idr", PRICE, nullable=True),
        sa.Column("fee_idr", IDR, nullable=True),
        sa.Column("tax_idr", IDR, nullable=True),
        sa.Column("exchange", sa.Text(), server_default="ajaib", nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        _now("recorded_at"),
        _now("updated_at"),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("parse_method", sa.Text(), nullable=False),
        sa.Column("source_update_id", sa.BigInteger(), nullable=True),
        sa.Column("source_text", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("replaces_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_portfolio_transactions"),
        sa.UniqueConstraint("seq", name="uq_portfolio_transactions_seq"),
        sa.UniqueConstraint("idempotency_key", name="uq_portfolio_transactions_idempotency_key"),
        sa.ForeignKeyConstraint(
            ["portfolio_id"], ["portfolios.id"], name="fk_portfolio_transactions_portfolio_id_portfolios"
        ),
        sa.ForeignKeyConstraint(
            ["replaces_id"],
            ["portfolio_transactions.id"],
            name="fk_portfolio_transactions_replaces_id_portfolio_transactions",
        ),
        sa.CheckConstraint(
            "asset_symbol = upper(asset_symbol) AND asset_symbol ~ '^[A-Z0-9]{2,10}$'",
            name="ck_portfolio_transactions_asset_symbol_valid",
        ),
        sa.CheckConstraint("side IN ('buy', 'sell')", name="ck_portfolio_transactions_side_valid"),
        sa.CheckConstraint(
            "status IN ('complete', 'incomplete', 'voided')", name="ck_portfolio_transactions_status_valid"
        ),
        sa.CheckConstraint(
            "(status = 'voided') = (voided_at IS NOT NULL)", name="ck_portfolio_transactions_void_consistent"
        ),
        sa.CheckConstraint(
            "quantity_source IS NULL OR quantity_source IN ('user', 'estimated_from_price')",
            name="ck_portfolio_transactions_quantity_source_valid",
        ),
        sa.CheckConstraint(
            "(quantity IS NULL) = (quantity_source IS NULL)",
            name="ck_portfolio_transactions_quantity_source_set",
        ),
        sa.CheckConstraint("quantity IS NULL OR quantity > 0", name="ck_portfolio_transactions_quantity_positive"),
        sa.CheckConstraint("price_idr IS NULL OR price_idr > 0", name="ck_portfolio_transactions_price_positive"),
        sa.CheckConstraint(
            "(cash_idr IS NULL OR cash_idr >= 0) AND (fee_idr IS NULL OR fee_idr >= 0) "
            "AND (tax_idr IS NULL OR tax_idr >= 0)",
            name="ck_portfolio_transactions_amounts_not_negative",
        ),
        sa.CheckConstraint(
            "sell_fraction IS NULL OR (side = 'sell' AND sell_fraction > 0 AND sell_fraction <= 1)",
            name="ck_portfolio_transactions_sell_fraction_valid",
        ),
        sa.CheckConstraint("source IN ('telegram', 'cli')", name="ck_portfolio_transactions_source_valid"),
        sa.CheckConstraint(
            "parse_method IN ('command', 'pattern', 'llm')", name="ck_portfolio_transactions_parse_method_valid"
        ),
    )
    op.create_index(
        "ix_portfolio_transactions_portfolio_id",
        "portfolio_transactions",
        ["portfolio_id", "asset_symbol", "executed_at", "seq"],
    )

    op.create_table(
        "portfolio_positions",
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("quantity", QUANTITY, nullable=True),
        sa.Column("quantity_estimated", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("cost_basis_idr", IDR, nullable=True),
        sa.Column("avg_cost_idr", PRICE, nullable=True),
        sa.Column("realized_pnl_idr", IDR, nullable=True),
        sa.Column("total_bought_idr", IDR, server_default="0", nullable=False),
        sa.Column("total_sold_idr", IDR, server_default="0", nullable=False),
        sa.Column("fees_known_idr", IDR, server_default="0", nullable=False),
        sa.Column("taxes_known_idr", IDR, server_default="0", nullable=False),
        sa.Column("transactions", sa.Integer(), server_default="0", nullable=False),
        sa.Column("incomplete_transactions", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("is_complete", sa.Boolean(), nullable=False),
        sa.Column("ledger_seq", sa.BigInteger(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_transaction_at", sa.DateTime(timezone=True), nullable=True),
        _now("updated_at"),
        sa.PrimaryKeyConstraint("portfolio_id", "asset_symbol", name="pk_portfolio_positions"),
        sa.ForeignKeyConstraint(
            ["portfolio_id"], ["portfolios.id"], name="fk_portfolio_positions_portfolio_id_portfolios"
        ),
        sa.CheckConstraint("status IN ('open', 'closed')", name="ck_portfolio_positions_status_valid"),
        sa.CheckConstraint(
            "(quantity IS NULL OR quantity >= 0) AND (cost_basis_idr IS NULL OR cost_basis_idr >= 0)",
            name="ck_portfolio_positions_not_negative",
        ),
    )

    op.create_table(
        "portfolio_notes",
        _uuid_pk(),
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=True),
        sa.Column("transaction_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("data", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        _now("created_at"),
        sa.Column("source_update_id", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_portfolio_notes"),
        sa.ForeignKeyConstraint(
            ["portfolio_id"], ["portfolios.id"], name="fk_portfolio_notes_portfolio_id_portfolios"
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["portfolio_transactions.id"],
            name="fk_portfolio_notes_transaction_id_portfolio_transactions",
        ),
        sa.CheckConstraint(
            "kind IN ('user', 'decision', 'revision', 'system')", name="ck_portfolio_notes_kind_valid"
        ),
        sa.CheckConstraint("length(text) <= 2000", name="ck_portfolio_notes_text_length"),
    )
    op.create_index("ix_portfolio_notes_portfolio_id", "portfolio_notes", ["portfolio_id", "created_at"])

    op.create_table(
        "pending_actions",
        _uuid_pk(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        _now("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.Column("source_update_id", sa.BigInteger(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_pending_actions"),
        sa.CheckConstraint(
            "kind IN ('record_transaction', 'complete_transaction', 'void_transaction', 'watchlist_change')",
            name="ck_pending_actions_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'cancelled', 'expired')", name="ck_pending_actions_status_valid"
        ),
    )
    # At most one open question (quantity after /beli) at a time.
    op.create_index(
        "uq_pending_actions_one_question",
        "pending_actions",
        ["kind"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND kind = 'complete_transaction'"),
    )
    op.create_index("ix_pending_actions_created_at", "pending_actions", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_pending_actions_created_at", table_name="pending_actions")
    op.drop_index("uq_pending_actions_one_question", table_name="pending_actions")
    op.drop_table("pending_actions")
    op.drop_index("ix_portfolio_notes_portfolio_id", table_name="portfolio_notes")
    op.drop_table("portfolio_notes")
    op.drop_table("portfolio_positions")
    op.drop_index("ix_portfolio_transactions_portfolio_id", table_name="portfolio_transactions")
    op.drop_table("portfolio_transactions")
    op.drop_table("portfolios")

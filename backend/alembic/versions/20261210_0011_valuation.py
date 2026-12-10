"""Valuation: exchange rates, prices used for valuations, portfolio snapshots (docs/PORTFOLIO.md).

Revision ID: 0011_valuation
Revises: 0010_portfolio_ledger
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011_valuation"
down_revision: str | None = "0010_portfolio_ledger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IDR = sa.Numeric(24, 2)
PRICE = sa.Numeric(30, 10)
RATE = sa.Numeric(20, 6)


def upgrade() -> None:
    op.create_table(
        "fx_rates",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pair", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("rate", RATE, nullable=False),
        sa.Column("bid", RATE, nullable=True),
        sa.Column("ask", RATE, nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_fx_rates"),
        sa.CheckConstraint("pair IN ('USDT/IDR', 'USD/IDR')", name="ck_fx_rates_pair_valid"),
        sa.CheckConstraint("rate > 0", name="ck_fx_rates_rate_positive"),
    )
    op.create_index("ix_fx_rates_pair_observed_at", "fx_rates", ["pair", sa.text("observed_at DESC")])

    op.create_table(
        "portfolio_price_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("price_idr", PRICE, nullable=False),
        sa.Column("native_price", PRICE, nullable=True),
        sa.Column("native_quote", sa.Text(), nullable=True),
        sa.Column("usdt_idr", RATE, nullable=True),
        sa.Column("age_s", sa.Float(), nullable=False),
        sa.Column("stale", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_portfolio_price_history"),
        sa.CheckConstraint("ref IN ('IDX', 'BIDR', 'BUSD')", name="ck_portfolio_price_history_ref_valid"),
    )
    op.create_index(
        "ix_portfolio_price_history_asset_symbol",
        "portfolio_price_history",
        ["asset_symbol", sa.text("captured_at DESC")],
    )

    op.create_table(
        "portfolio_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("primary_ref", sa.Text(), nullable=True),
        sa.Column("cost_basis_idr", IDR, nullable=True),
        sa.Column("market_value_idr", IDR, nullable=True),
        sa.Column("unrealized_pnl_idr", IDR, nullable=True),
        sa.Column("unrealized_pnl_pct", sa.Numeric(12, 4), nullable=True),
        sa.Column("realized_pnl_idr", IDR, nullable=True),
        sa.Column("est_exit_value_idr", IDR, nullable=True),
        sa.Column("is_complete", sa.Boolean(), nullable=False),
        sa.Column("usdt_idr", RATE, nullable=True),
        sa.Column("positions", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("assumptions", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_portfolio_snapshots"),
        sa.ForeignKeyConstraint(
            ["portfolio_id"], ["portfolios.id"], name="fk_portfolio_snapshots_portfolio_id_portfolios"
        ),
        sa.UniqueConstraint("portfolio_id", "taken_at", "kind", name="uq_portfolio_snapshots_portfolio_id"),
        sa.CheckConstraint(
            "kind IN ('hourly', 'daily', 'transaction', 'on_demand')", name="ck_portfolio_snapshots_kind_valid"
        ),
    )


def downgrade() -> None:
    op.drop_table("portfolio_snapshots")
    op.drop_index("ix_portfolio_price_history_asset_symbol", table_name="portfolio_price_history")
    op.drop_table("portfolio_price_history")
    op.drop_index("ix_fx_rates_pair_observed_at", table_name="fx_rates")
    op.drop_table("fx_rates")

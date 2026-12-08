"""Cross-source price checks (Binance against OKX and CoinGecko, PRICE_DIVERGENCE).

Revision ID: 0007_price_checks
Revises: 0006_alerts
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_price_checks"
down_revision: str | None = "0006_alerts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_checks",
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("price", sa.Double(), nullable=False),
        sa.Column("reference_price", sa.Double(), nullable=False),
        sa.Column("deviation_bps", sa.Double(), nullable=False),
        sa.Column("threshold_bps", sa.Double(), nullable=False),
        sa.Column("divergent", sa.Boolean(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("market_id", "source", "ts", name="pk_price_checks"),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_price_checks_market_id_markets", ondelete="RESTRICT"
        ),
        sa.CheckConstraint("source IN ('okx', 'coingecko')", name="ck_price_checks_source_valid"),
        sa.CheckConstraint(
            "price > 0 AND reference_price > 0 AND threshold_bps > 0", name="ck_price_checks_values_valid"
        ),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('price_checks', by_range('ts', INTERVAL '7 days'), "
            "create_default_indexes => false)"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE price_checks SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'market_id, source', timescaledb.compress_orderby = 'ts DESC')"
        )
    )
    op.execute(sa.text("SELECT add_compression_policy('price_checks', compress_after => INTERVAL '7 days')"))
    op.execute(sa.text("SELECT add_retention_policy('price_checks', drop_after => INTERVAL '90 days')"))


def downgrade() -> None:
    op.execute(sa.text("SELECT remove_retention_policy('price_checks', if_exists => true)"))
    op.execute(sa.text("SELECT remove_compression_policy('price_checks', if_exists => true)"))
    op.drop_table("price_checks")

"""Order book snapshots hypertable (spread, depth, top-of-book per market).

Revision ID: 0004_orderbook
Revises: 0003_candles
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_orderbook"
down_revision: str | None = "0003_candles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orderbook_snapshots",
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("last_update_id", sa.BigInteger(), nullable=False),
        sa.Column("best_bid", sa.Double(), nullable=False),
        sa.Column("best_ask", sa.Double(), nullable=False),
        sa.Column("best_bid_qty", sa.Double(), nullable=False),
        sa.Column("best_ask_qty", sa.Double(), nullable=False),
        sa.Column("mid", sa.Double(), nullable=False),
        sa.Column("spread_bps", sa.Double(), nullable=False),
        sa.Column("bid_levels", sa.Integer(), nullable=False),
        sa.Column("ask_levels", sa.Integer(), nullable=False),
        sa.Column("bid_notional", sa.Double(), nullable=False),
        sa.Column("ask_notional", sa.Double(), nullable=False),
        sa.Column("bid_reach_pct", sa.Double(), nullable=False),
        sa.Column("ask_reach_pct", sa.Double(), nullable=False),
        sa.Column("bid_depth_1pct", sa.Double(), nullable=True),
        sa.Column("ask_depth_1pct", sa.Double(), nullable=True),
        sa.Column("bid_depth_2pct", sa.Double(), nullable=True),
        sa.Column("ask_depth_2pct", sa.Double(), nullable=True),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("market_id", "source", "ts", name="pk_orderbook_snapshots"),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_orderbook_snapshots_market_id_markets", ondelete="RESTRICT"
        ),
        sa.CheckConstraint("source IN ('rest', 'ws')", name="ck_orderbook_snapshots_source_valid"),
        sa.CheckConstraint("best_bid > 0 AND best_ask > best_bid", name="ck_orderbook_snapshots_prices_valid"),
        sa.CheckConstraint("bid_levels > 0 AND ask_levels > 0", name="ck_orderbook_snapshots_levels_valid"),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('orderbook_snapshots', by_range('ts', INTERVAL '7 days'), "
            "create_default_indexes => false)"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE orderbook_snapshots SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'market_id, source', "
            "timescaledb.compress_orderby = 'ts DESC')"
        )
    )
    op.execute(sa.text("SELECT add_compression_policy('orderbook_snapshots', compress_after => INTERVAL '7 days')"))
    # Blueprint §9.2: order book snapshots are kept for 90 days.
    op.execute(sa.text("SELECT add_retention_policy('orderbook_snapshots', drop_after => INTERVAL '90 days')"))


def downgrade() -> None:
    op.execute(sa.text("SELECT remove_retention_policy('orderbook_snapshots', if_exists => true)"))
    op.execute(sa.text("SELECT remove_compression_policy('orderbook_snapshots', if_exists => true)"))
    op.drop_table("orderbook_snapshots")

"""Candles hypertable (OHLCV per market and timeframe).

Revision ID: 0003_candles
Revises: 0002_notifications
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_candles"
down_revision: str | None = "0002_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "candles",
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("close_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Double(), nullable=False),
        sa.Column("high", sa.Double(), nullable=False),
        sa.Column("low", sa.Double(), nullable=False),
        sa.Column("close", sa.Double(), nullable=False),
        sa.Column("volume", sa.Double(), nullable=False),
        sa.Column("quote_volume", sa.Double(), nullable=False),
        sa.Column("trades", sa.Integer(), nullable=False),
        sa.Column("taker_buy_base", sa.Double(), nullable=False),
        sa.Column("taker_buy_quote", sa.Double(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("market_id", "timeframe", "open_time", name="pk_candles"),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_candles_market_id_markets", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "timeframe IN ('1m', '5m', '15m', '1h', '4h', '1d', '1w')", name="ck_candles_timeframe_valid"
        ),
        sa.CheckConstraint("source IN ('rest', 'ws')", name="ck_candles_source_valid"),
        sa.CheckConstraint(
            "low > 0 AND high >= greatest(open, close, low) AND low <= least(open, close, high)",
            name="ck_candles_ohlc_valid",
        ),
        sa.CheckConstraint("volume >= 0 AND quote_volume >= 0 AND trades >= 0", name="ck_candles_volume_valid"),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('candles', by_range('open_time', INTERVAL '30 days'), "
            "create_default_indexes => false)"
        )
    )
    # Compress chunks older than 30 days; queries filter by market and timeframe, so segment by them.
    op.execute(
        sa.text(
            "ALTER TABLE candles SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'market_id, timeframe', "
            "timescaledb.compress_orderby = 'open_time DESC')"
        )
    )
    op.execute(sa.text("SELECT add_compression_policy('candles', compress_after => INTERVAL '30 days')"))


def downgrade() -> None:
    op.execute(sa.text("SELECT remove_compression_policy('candles', if_exists => true)"))
    op.drop_table("candles")

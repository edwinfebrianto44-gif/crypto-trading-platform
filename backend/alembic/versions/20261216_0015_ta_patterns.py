"""TA engine (M5): live signal outcomes and bulk candles.

``signal_outcomes`` holds one outcome per ``ta_signals`` row, horizon (candles) and cost model. It is a
hypertable like ``ta_signals`` (30-day chunks, compressed after 30 days, kept 365 days) and has no FK to it.
``ta_signals`` itself is unchanged: every field of ``app.ta.engine_core.TaSignal`` already has a column.
``candles.source`` also allows 'bulk' (data.binance.vision monthly archives); the downgrade relabels bulk
candles as 'rest' instead of deleting them.

CHECK names are passed through ``op.f`` (see 0014). The candles source CHECK is recreated under the model's
name ``ck_candles_source_valid``; the downgrade restores the name stored by 0003.

Revision ID: 0015_ta_patterns
Revises: 0014_orchestrator
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_ta_patterns"
down_revision: str | None = "0014_orchestrator"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCE_CHECK_V1 = "ck_candles_ck_candles_source_valid"  # as stored by 0003
SOURCE_CHECK_V2 = "ck_candles_source_valid"


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "signal_outcomes",
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("open_time", timestamp, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("horizon", sa.Integer(), nullable=False),
        sa.Column("cost_model", sa.Text(), nullable=False),
        sa.Column("entry_time", timestamp, nullable=False),
        sa.Column("entry_price", sa.Double(), nullable=False),
        sa.Column("exit_time", timestamp, nullable=False),
        sa.Column("exit_price", sa.Double(), nullable=False),
        sa.Column("ret_gross", sa.Double(), nullable=False),
        sa.Column("ret_net", sa.Double(), nullable=False),
        sa.Column("mae", sa.Double(), nullable=False),
        sa.Column("mfe", sa.Double(), nullable=False),
        sa.Column("computed_at", timestamp, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint(
            "market_id",
            "timeframe",
            "open_time",
            "name",
            "detector_version",
            "horizon",
            "cost_model",
            name="pk_signal_outcomes",
        ),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_signal_outcomes_market_id_markets", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "timeframe IN ('1m', '5m', '15m', '1h', '4h', '1d', '1w')",
            name=op.f("ck_signal_outcomes_timeframe_valid"),
        ),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('signal_outcomes', by_range('open_time', INTERVAL '30 days'), "
            "create_default_indexes => false)"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE signal_outcomes SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'market_id, timeframe, name, detector_version', "
            "timescaledb.compress_orderby = 'open_time DESC')"
        )
    )
    op.execute(
        sa.text("SELECT add_compression_policy('signal_outcomes', compress_after => INTERVAL '30 days')")
    )
    op.execute(sa.text("SELECT add_retention_policy('signal_outcomes', drop_after => INTERVAL '365 days')"))

    op.drop_constraint(op.f(SOURCE_CHECK_V1), "candles", type_="check")
    op.create_check_constraint(op.f(SOURCE_CHECK_V2), "candles", "source IN ('rest', 'ws', 'bulk')")


def downgrade() -> None:
    op.execute("UPDATE candles SET source = 'rest' WHERE source = 'bulk'")
    op.drop_constraint(op.f(SOURCE_CHECK_V2), "candles", type_="check")
    op.create_check_constraint(op.f(SOURCE_CHECK_V1), "candles", "source IN ('rest', 'ws')")
    op.execute(sa.text("SELECT remove_retention_policy('signal_outcomes', if_exists => true)"))
    op.execute(sa.text("SELECT remove_compression_policy('signal_outcomes', if_exists => true)"))
    op.drop_table("signal_outcomes")

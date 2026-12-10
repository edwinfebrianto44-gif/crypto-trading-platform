"""Rule signals, paper trades and validation statistics (docs/SIGNALS.md).

Revision ID: 0008_signals
Revises: 0007_price_checks
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_signals"
down_revision: str | None = "0007_price_checks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ta_signals",
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("params_hash", sa.Text(), nullable=False),
        sa.Column("context", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("checks_passed", sa.Integer(), nullable=False),
        sa.Column("shadow", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint(
            "market_id", "timeframe", "open_time", "name", "detector_version", name="pk_ta_signals"
        ),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_ta_signals_market_id_markets", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "timeframe IN ('1m', '5m', '15m', '1h', '4h', '1d', '1w')", name="ck_ta_signals_timeframe_valid"
        ),
        sa.CheckConstraint(
            "direction IN ('bullish', 'bearish', 'neutral')", name="ck_ta_signals_direction_valid"
        ),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('ta_signals', by_range('open_time', INTERVAL '30 days'), "
            "create_default_indexes => false)"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE ta_signals SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'market_id, timeframe, name, detector_version', "
            "timescaledb.compress_orderby = 'open_time DESC')"
        )
    )
    op.execute(sa.text("SELECT add_compression_policy('ta_signals', compress_after => INTERVAL '30 days')"))
    op.execute(sa.text("SELECT add_retention_policy('ta_signals', drop_after => INTERVAL '365 days')"))

    op.create_table(
        "paper_trades",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("rule_name", sa.Text(), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("params_hash", sa.Text(), nullable=False),
        sa.Column("cost_model", sa.Text(), nullable=False),
        sa.Column("entry_signal_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", sa.Double(), nullable=False),
        sa.Column("exit_signal_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_price", sa.Double(), nullable=True),
        sa.Column("exit_reason", sa.Text(), nullable=True),
        sa.Column("ret_gross", sa.Double(), nullable=True),
        sa.Column("ret_net", sa.Double(), nullable=True),
        sa.Column("mae", sa.Double(), nullable=True),
        sa.Column("mfe", sa.Double(), nullable=True),
        sa.Column("candles_held", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_paper_trades"),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_paper_trades_market_id_markets", ondelete="RESTRICT"
        ),
        sa.CheckConstraint("source IN ('opportunity', 'shadow')", name="ck_paper_trades_source_valid"),
        sa.CheckConstraint("status IN ('open', 'closed')", name="ck_paper_trades_status_valid"),
        sa.CheckConstraint(
            "exit_reason IS NULL OR exit_reason IN ('signal', 'invalidation', 'horizon')",
            name="ck_paper_trades_exit_reason_valid",
        ),
        sa.CheckConstraint(
            "(status = 'open' AND exit_time IS NULL AND exit_price IS NULL AND ret_net IS NULL) OR "
            "(status = 'closed' AND exit_time IS NOT NULL AND exit_price IS NOT NULL "
            "AND ret_net IS NOT NULL)",
            name="ck_paper_trades_exit_complete",
        ),
        sa.CheckConstraint(
            "entry_price > 0 AND (exit_price IS NULL OR exit_price > 0)", name="ck_paper_trades_prices_valid"
        ),
    )
    op.create_index(
        "uq_paper_trades_open_position",
        "paper_trades",
        ["market_id", "rule_name", "rule_version", "source"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index("ix_paper_trades_entry_time", "paper_trades", ["entry_time"])

    op.create_table(
        "signal_stats",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("params_hash", sa.Text(), nullable=False),
        sa.Column("dataset_hash", sa.Text(), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("split", sa.Text(), nullable=False),
        sa.Column("horizon", sa.Text(), nullable=False),
        sa.Column("cost_model", sa.Text(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False),
        sa.Column("hit_rate", sa.Double(), nullable=True),
        sa.Column("wilson_lo", sa.Double(), nullable=True),
        sa.Column("wilson_hi", sa.Double(), nullable=True),
        sa.Column("mean_net", sa.Double(), nullable=True),
        sa.Column("median_net", sa.Double(), nullable=True),
        sa.Column("mae_mean", sa.Double(), nullable=True),
        sa.Column("mfe_mean", sa.Double(), nullable=True),
        sa.Column("profit_factor", sa.Double(), nullable=True),
        sa.Column("baseline_hit_rate", sa.Double(), nullable=True),
        sa.Column("baseline_mean_net", sa.Double(), nullable=True),
        sa.Column("p_value", sa.Double(), nullable=True),
        sa.Column("bh_q", sa.Double(), nullable=True),
        sa.Column("passes_claim_rule", sa.Boolean(), nullable=True),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_signal_stats"),
        sa.CheckConstraint(
            "split IN ('full', 'in_sample', 'out_of_sample', 'walk_forward')", name="ck_signal_stats_split_valid"
        ),
        sa.CheckConstraint("n >= 0 AND hits >= 0 AND hits <= n", name="ck_signal_stats_counts_valid"),
    )
    op.create_index(
        "ix_signal_stats_name_version_computed_at",
        "signal_stats",
        ["name", "detector_version", sa.text("computed_at DESC")],
    )
    op.create_index("ix_signal_stats_run_id", "signal_stats", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_signal_stats_run_id", table_name="signal_stats")
    op.drop_index("ix_signal_stats_name_version_computed_at", table_name="signal_stats")
    op.drop_table("signal_stats")
    op.drop_index("ix_paper_trades_entry_time", table_name="paper_trades")
    op.drop_index("uq_paper_trades_open_position", table_name="paper_trades")
    op.drop_table("paper_trades")
    op.execute(sa.text("SELECT remove_retention_policy('ta_signals', if_exists => true)"))
    op.execute(sa.text("SELECT remove_compression_policy('ta_signals', if_exists => true)"))
    op.drop_table("ta_signals")

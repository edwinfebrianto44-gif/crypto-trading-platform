"""Paper trading validation: runs, accounts, decisions, fills, equity, universe sources, events.

Plain tables (no hypertables, no retention) so the daily critical backup holds them. Decisions, fills,
equity marks, universe sources and events are append-only for the application role (docs/paper-trading).

Revision ID: 0012_paper_trading
Revises: 0011_valuation
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_paper_trading"
down_revision: str | None = "0011_valuation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IDR = sa.Numeric(24, 2)
PRICE = sa.Numeric(30, 10)
QUANTITY = sa.Numeric(38, 18)
RATE = sa.Numeric(20, 6)
APPEND_ONLY = ("paper_events", "paper_universe_sources", "paper_decisions", "paper_fills", "paper_equity")
APP_ROLE = "crypto_intel_app"


def _uuid_pk() -> sa.Column[object]:
    return sa.Column(
        "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
    )


def _created() -> sa.Column[object]:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _jsonb(name: str) -> sa.Column[object]:
    return sa.Column(name, postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False)


def _run_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["run_id"], ["paper_runs.id"], name=f"fk_{table}_run_id_paper_runs")


def _account_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["account_id"], ["paper_accounts.id"], name=f"fk_{table}_account_id_paper_accounts"
    )


def upgrade() -> None:
    op.create_table(
        "paper_runs",
        _uuid_pk(),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("capital_idr", IDR, nullable=False),
        sa.Column("t0", sa.DateTime(timezone=True), nullable=False),
        sa.Column("t_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assets", postgresql.ARRAY(sa.Text()), nullable=True),
        _jsonb("config"),
        sa.Column("config_sha256", sa.Text(), nullable=True),
        sa.Column("code_sha256", sa.Text(), nullable=True),
        _created(),
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_paper_runs"),
        sa.UniqueConstraint("code", name="uq_paper_runs_code"),
        sa.CheckConstraint("kind IN ('forward', 'backtest')", name="ck_paper_runs_kind_valid"),
        sa.CheckConstraint(
            "status IN ('draft', 'frozen', 'running', 'closed', 'aborted')", name="ck_paper_runs_status_valid"
        ),
        sa.CheckConstraint("capital_idr > 0", name="ck_paper_runs_capital_positive"),
        sa.CheckConstraint("t_end > t0", name="ck_paper_runs_period_valid"),
        sa.CheckConstraint(
            "status IN ('draft', 'aborted') OR "
            "(config_sha256 IS NOT NULL AND code_sha256 IS NOT NULL AND assets IS NOT NULL)",
            name="ck_paper_runs_frozen_complete",
        ),
    )
    # At most one forward run is active at a time.
    op.create_index(
        "uq_paper_runs_one_active_forward",
        "paper_runs",
        ["kind"],
        unique=True,
        postgresql_where=sa.text("kind = 'forward' AND status IN ('frozen', 'running')"),
    )

    op.create_table(
        "paper_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        _jsonb("details"),
        sa.Column("approved_by", sa.Text(), nullable=True),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_paper_events"),
        _run_fk("paper_events"),
        sa.CheckConstraint(
            "kind IN ('created', 'selection', 'frozen', 'started', 'closed', 'aborted', 'code_accepted', "
            "'config_change', 'strategy_change', 'incident', 'fill_cancelled', 'daily_check', 'note')",
            name="ck_paper_events_kind_valid",
        ),
    )
    op.create_index("ix_paper_events_run_id_at", "paper_events", ["run_id", "at"])

    op.create_table(
        "paper_universe_sources",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_paper_universe_sources"),
        _run_fk("paper_universe_sources"),
    )

    op.create_table(
        "paper_accounts",
        _uuid_pk(),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("strategy", sa.Text(), nullable=True),
        sa.Column("initial_cash_idr", IDR, nullable=False),
        _jsonb("sleeves"),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_paper_accounts"),
        _run_fk("paper_accounts"),
        sa.UniqueConstraint("run_id", "code", name="uq_paper_accounts_run_id_code"),
        sa.CheckConstraint("kind IN ('strategy', 'benchmark')", name="ck_paper_accounts_kind_valid"),
        sa.CheckConstraint("initial_cash_idr > 0", name="ck_paper_accounts_initial_cash_positive"),
    )

    op.create_table(
        "paper_decisions",
        _uuid_pk(),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("decision_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("late_s", sa.Float(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column(
            "reasons", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False
        ),
        _jsonb("checks"),
        _jsonb("features"),
        sa.Column("data_cutoff", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inputs_sha256", sa.Text(), nullable=True),
        sa.Column("code_sha256", sa.Text(), nullable=False),
        sa.Column("strategy", sa.Text(), nullable=False),
        sa.Column("fill_due_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_paper_decisions"),
        _run_fk("paper_decisions"),
        _account_fk("paper_decisions"),
        sa.UniqueConstraint(
            "account_id", "asset", "decision_time", name="uq_paper_decisions_account_id_asset_decision_time"
        ),
        sa.CheckConstraint(
            "action IN ('hold', 'enter', 'exit', 'skip')", name="ck_paper_decisions_action_valid"
        ),
        sa.CheckConstraint(
            "data_cutoff IS NULL OR data_cutoff <= decision_time", name="ck_paper_decisions_no_look_ahead"
        ),
        sa.CheckConstraint(
            "(action IN ('enter', 'exit')) = (fill_due_at IS NOT NULL)",
            name="ck_paper_decisions_fill_due_set",
        ),
        sa.CheckConstraint(
            "fill_due_at IS NULL OR fill_due_at > decision_time",
            name="ck_paper_decisions_fill_after_decision",
        ),
        sa.CheckConstraint(
            "processed_at >= decision_time", name="ck_paper_decisions_processed_after_decision"
        ),
    )
    op.create_index("ix_paper_decisions_run_id_decision_time", "paper_decisions", ["run_id", "decision_time"])

    op.create_table(
        "paper_fills",
        _uuid_pk(),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("decision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("fill_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("price_usdt", PRICE, nullable=False),
        sa.Column("usdt_idr", RATE, nullable=False),
        sa.Column("mid_price_idr", PRICE, nullable=False),
        sa.Column("fill_price_idr", PRICE, nullable=False),
        sa.Column("quantity", QUANTITY, nullable=False),
        sa.Column("gross_idr", IDR, nullable=False),
        sa.Column("fee_idr", IDR, nullable=False),
        sa.Column("tax_idr", IDR, nullable=False),
        sa.Column("slippage_idr", IDR, nullable=False),
        sa.Column("cash_idr", IDR, nullable=False),
        sa.Column("cash_before_idr", IDR, nullable=False),
        sa.Column("cash_after_idr", IDR, nullable=False),
        sa.Column("idx_price_idr", PRICE, nullable=True),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_paper_fills"),
        _run_fk("paper_fills"),
        _account_fk("paper_fills"),
        sa.ForeignKeyConstraint(
            ["decision_id"], ["paper_decisions.id"], name="fk_paper_fills_decision_id_paper_decisions"
        ),
        sa.UniqueConstraint("decision_id", name="uq_paper_fills_decision_id"),
        sa.CheckConstraint("side IN ('buy', 'sell')", name="ck_paper_fills_side_valid"),
        sa.CheckConstraint("quantity > 0", name="ck_paper_fills_quantity_positive"),
        sa.CheckConstraint(
            "gross_idr >= 0 AND fee_idr >= 0 AND tax_idr >= 0 AND slippage_idr >= 0 AND cash_idr >= 0",
            name="ck_paper_fills_amounts_not_negative",
        ),
        sa.CheckConstraint(
            "cash_before_idr >= 0 AND cash_after_idr >= 0", name="ck_paper_fills_cash_not_negative"
        ),
        sa.CheckConstraint(
            "mid_price_idr > 0 AND fill_price_idr > 0 AND usdt_idr > 0", name="ck_paper_fills_prices_positive"
        ),
    )
    op.create_index("ix_paper_fills_account_id_fill_time", "paper_fills", ["account_id", "fill_time"])

    op.create_table(
        "paper_equity",
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cash_idr", IDR, nullable=False),
        sa.Column("market_value_idr", IDR, nullable=False),
        sa.Column("liquidation_value_idr", IDR, nullable=False),
        _jsonb("positions"),
        _created(),
        sa.PrimaryKeyConstraint("account_id", "ts", name="pk_paper_equity"),
        _run_fk("paper_equity"),
        _account_fk("paper_equity"),
        sa.CheckConstraint(
            "cash_idr >= 0 AND market_value_idr >= 0 AND liquidation_value_idr >= 0",
            name="ck_paper_equity_values_valid",
        ),
    )

    # Append-only for the services: the owner (migrations, tests) keeps full rights.
    tables = ", ".join(APPEND_ONLY)
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            REVOKE UPDATE, DELETE, TRUNCATE ON {tables} FROM {APP_ROLE};
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("paper_equity")
    op.drop_index("ix_paper_fills_account_id_fill_time", table_name="paper_fills")
    op.drop_table("paper_fills")
    op.drop_index("ix_paper_decisions_run_id_decision_time", table_name="paper_decisions")
    op.drop_table("paper_decisions")
    op.drop_table("paper_accounts")
    op.drop_table("paper_universe_sources")
    op.drop_index("ix_paper_events_run_id_at", table_name="paper_events")
    op.drop_table("paper_events")
    op.drop_index("uq_paper_runs_one_active_forward", table_name="paper_runs")
    op.drop_table("paper_runs")

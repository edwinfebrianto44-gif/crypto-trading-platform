"""Foundation: reference tables (assets, markets, watchlist) and system tables (job_runs, system_events).

Revision ID: 0001_foundation
Revises:
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_foundation"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    has_timescale = bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'")).scalar()
    if not has_timescale:
        raise RuntimeError(
            "TimescaleDB extension is missing. It is installed by the timescale/timescaledb image on first "
            "start; a superuser must run CREATE EXTENSION timescaledb on other servers."
        )

    op.create_table(
        "assets",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("coingecko_id", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_assets"),
        sa.UniqueConstraint("symbol", name="uq_assets_symbol"),
        sa.CheckConstraint("symbol = upper(symbol)", name="ck_assets_symbol_upper"),
    )

    op.create_table(
        "markets",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("asset_id", sa.BigInteger(), nullable=False),
        sa.Column("exchange", sa.Text(), nullable=False),
        sa.Column("exchange_symbol", sa.Text(), nullable=False),
        sa.Column("base", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_markets"),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name="fk_markets_asset_id_assets", ondelete="RESTRICT"
        ),
    )
    op.create_index("ix_markets_asset_id", "markets", ["asset_id"])
    op.create_index(
        "uq_markets_exchange_exchange_symbol", "markets", ["exchange", "exchange_symbol"], unique=True
    )
    op.create_index(
        "uq_markets_primary_per_asset",
        "markets",
        ["asset_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
    )

    op.create_table(
        "watchlist",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("asset_id", sa.BigInteger(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_watchlist"),
        sa.UniqueConstraint("asset_id", name="uq_watchlist_asset_id"),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name="fk_watchlist_asset_id_assets", ondelete="RESTRICT"
        ),
    )

    op.create_table(
        "job_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("service", sa.Text(), nullable=False),
        sa.Column("job", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_job_runs"),
        sa.CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="ck_job_runs_status_valid"),
    )
    op.create_index("ix_job_runs_job_started_at", "job_runs", ["job", sa.text("started_at DESC")])

    op.create_table(
        "system_events",
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("service", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.CheckConstraint(
            "level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')", name="ck_system_events_level_valid"
        ),
    )
    op.execute(sa.text("SELECT create_hypertable('system_events', by_range('ts', INTERVAL '7 days'))"))
    op.create_index("uq_system_events_event_id_ts", "system_events", ["event_id", "ts"], unique=True)
    op.create_index("ix_system_events_service_ts", "system_events", ["service", sa.text("ts DESC")])
    op.execute(sa.text("SELECT add_retention_policy('system_events', drop_after => INTERVAL '90 days')"))


def downgrade() -> None:
    op.execute(sa.text("SELECT remove_retention_policy('system_events', if_exists => true)"))
    op.drop_table("system_events")
    op.drop_index("ix_job_runs_job_started_at", table_name="job_runs")
    op.drop_table("job_runs")
    op.drop_table("watchlist")
    op.drop_index("uq_markets_primary_per_asset", table_name="markets")
    op.drop_index("uq_markets_exchange_exchange_symbol", table_name="markets")
    op.drop_index("ix_markets_asset_id", table_name="markets")
    op.drop_table("markets")
    op.drop_table("assets")

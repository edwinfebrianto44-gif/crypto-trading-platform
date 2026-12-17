"""Risk agent (M7): portfolio alerts.

``portfolio_alerts`` is a regular, permanent table (one row per stored evaluation change of a held asset).
``dedupe_key`` is unique so a restarted runner cannot insert the same change twice. ``previous_level`` is NULL
for the first evaluation of an asset. A deleted notification sets ``notification_id`` to NULL.

CHECK names are passed through ``op.f`` so they are stored exactly as written (see 0014).

Revision ID: 0017_risk
Revises: 0016_research
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017_risk"
down_revision: str | None = "0016_research"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEVELS = "'NORMAL', 'WATCH', 'ELEVATED', 'HIGH', 'CRITICAL', 'INSUFFICIENT'"


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "portfolio_alerts",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("created_at", timestamp, server_default=sa.func.now(), nullable=False),
        sa.Column("evaluated_at", timestamp, nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("previous_level", sa.Text(), nullable=True),
        sa.Column("rules_version", sa.Integer(), nullable=False),
        sa.Column("checklist", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("scenarios", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("price_refs", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("outcome_4h", postgresql.JSONB(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_portfolio_alerts"),
        sa.ForeignKeyConstraint(
            ["portfolio_id"], ["portfolios.id"], name="fk_portfolio_alerts_portfolio_id_portfolios"
        ),
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name="fk_portfolio_alerts_notification_id_notifications",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("dedupe_key", name="uq_portfolio_alerts_dedupe_key"),
        sa.CheckConstraint(
            "kind IN ('risk_level', 'scenario_level', 'data_gap', 'news_impact')",
            name=op.f("ck_portfolio_alerts_kind_valid"),
        ),
        sa.CheckConstraint(f"level IN ({LEVELS})", name=op.f("ck_portfolio_alerts_level_valid")),
        sa.CheckConstraint(
            f"previous_level IN ({LEVELS})", name=op.f("ck_portfolio_alerts_previous_level_valid")
        ),
        sa.CheckConstraint(
            "status IN ('recorded', 'notified', 'suppressed')", name=op.f("ck_portfolio_alerts_status_valid")
        ),
    )
    op.create_index(
        "ix_portfolio_alerts_portfolio_id_asset_symbol_created_at",
        "portfolio_alerts",
        ["portfolio_id", "asset_symbol", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_portfolio_alerts_portfolio_id_asset_symbol_created_at", table_name="portfolio_alerts")
    op.drop_table("portfolio_alerts")

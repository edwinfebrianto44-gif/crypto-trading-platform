"""Market alerts with the gate's decision (alerts #2 and #3, shadow mode).

Revision ID: 0006_alerts
Revises: 0005_candles_optional_fields
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_alerts"
down_revision: str | None = "0005_candles_optional_fields"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alerts",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("candle_open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("suppression_reason", sa.Text(), nullable=True),
        sa.Column("confirm_by", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metrics", postgresql.JSONB(), nullable=False),
        sa.Column("confirmation", postgresql.JSONB(), nullable=True),
        sa.Column("notification_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_alerts"),
        sa.ForeignKeyConstraint(["market_id"], ["markets.id"], name="fk_alerts_market_id_markets", ondelete="RESTRICT"),
        sa.CheckConstraint("kind IN ('price_movement', 'volume_anomaly')", name="ck_alerts_kind_valid"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SENT', 'SHADOW', 'SUPPRESSED')", name="ck_alerts_status_valid"
        ),
        sa.CheckConstraint("severity IN ('MODERATE', 'HIGH', 'EXTREME')", name="ck_alerts_severity_valid"),
        sa.CheckConstraint("direction IN ('up', 'down')", name="ck_alerts_direction_valid"),
    )
    op.create_index(
        "uq_alerts_kind_market_id_timeframe_candle_open_time",
        "alerts",
        ["kind", "market_id", "timeframe", "candle_open_time"],
        unique=True,
    )
    op.create_index("ix_alerts_created_at", "alerts", [sa.text("created_at DESC")])
    op.create_index("ix_alerts_pending", "alerts", ["market_id"], postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index(
        "ix_alerts_unpublished",
        "alerts",
        ["decided_at"],
        postgresql_where=sa.text("status = 'SENT' AND published_at IS NULL"),
    )
    op.create_index("ix_alerts_asset_kind_decided_at", "alerts", ["asset", "kind", sa.text("decided_at DESC")])


def downgrade() -> None:
    op.drop_index("ix_alerts_asset_kind_decided_at", table_name="alerts")
    op.drop_index("ix_alerts_unpublished", table_name="alerts")
    op.drop_index("ix_alerts_pending", table_name="alerts")
    op.drop_index("ix_alerts_created_at", table_name="alerts")
    op.drop_index("uq_alerts_kind_market_id_timeframe_candle_open_time", table_name="alerts")
    op.drop_table("alerts")

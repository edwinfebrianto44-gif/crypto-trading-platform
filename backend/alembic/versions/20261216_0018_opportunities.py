"""Universe, watchlist and opportunity scanner (M8).

New permanent tables ``opportunities`` (one plan per signal: unique market, timeframe, signal candle, setup
and detector version) and ``universe_snapshots`` (every evaluated pair per discovery day and venue).
``watchlist`` gains ``source`` (NOT NULL DEFAULT 'seed', so every existing row and every row of today's
seeding becomes 'seed'), ``pinned`` (default false) and ``removed_at``. ``paper_trades.opportunity_id``
(column and index from 0016) gets its FK to ``opportunities``.

The downgrade drops the FK, sets ``paper_trades.opportunity_id`` to NULL (its targets are dropped), drops the
watchlist columns (the source information is lost, the rows stay) and both tables.

CHECK names are passed through ``op.f`` so they are stored exactly as written (see 0014).

Revision ID: 0018_opportunities
Revises: 0017_risk
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_opportunities"
down_revision: str | None = "0017_risk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPPORTUNITY_FK = "fk_paper_trades_opportunity_id_opportunities"
WATCHLIST_SOURCE_CHECK = "ck_watchlist_source_valid"


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    price = sa.Numeric(30, 10)
    op.create_table(
        "opportunities",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("created_at", timestamp, server_default=sa.func.now(), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("market_id", sa.BigInteger(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("setup_name", sa.Text(), nullable=False),
        sa.Column("signal_open_time", timestamp, nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("price_refs", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("watch_zone_low", price, nullable=False),
        sa.Column("watch_zone_high", price, nullable=False),
        sa.Column("invalidation_price", price, nullable=False),
        sa.Column("chase_limit_price", price, nullable=False),
        sa.Column(
            "reference_levels", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("costs", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("evidence_grade", sa.Text(), nullable=False),
        sa.Column("stats_id", sa.BigInteger(), nullable=True),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("closed_at", timestamp, nullable=True),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rules_version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_opportunities"),
        sa.ForeignKeyConstraint(
            ["market_id"], ["markets.id"], name="fk_opportunities_market_id_markets", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["stats_id"],
            ["signal_stats.id"],
            name="fk_opportunities_stats_id_signal_stats",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name="fk_opportunities_notification_id_notifications",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "market_id",
            "timeframe",
            "signal_open_time",
            "setup_name",
            "detector_version",
            name="uq_opportunities_signal",
        ),
        sa.CheckConstraint(
            "evidence_grade IN ('A', 'B', 'C', 'D')", name=op.f("ck_opportunities_evidence_grade_valid")
        ),
        sa.CheckConstraint(
            "status IN ('open', 'expired', 'invalidated', 'reached_level')",
            name=op.f("ck_opportunities_status_valid"),
        ),
    )
    op.create_index("ix_opportunities_status_expires_at", "opportunities", ["status", "expires_at"])

    op.create_table(
        "universe_snapshots",
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("venue", sa.Text(), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("exchange_symbol", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("quote_volume_usd", sa.Double(), nullable=True),
        sa.Column("spread_bps", sa.Double(), nullable=True),
        sa.Column("listing_age_days", sa.Integer(), nullable=True),
        sa.Column(
            "filters_failed",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("included", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("snapshot_date", "venue", "asset_symbol", name="pk_universe_snapshots"),
        sa.CheckConstraint("venue IN ('binance', 'indodax')", name=op.f("ck_universe_snapshots_venue_valid")),
    )

    op.add_column(
        "watchlist", sa.Column("source", sa.Text(), server_default=sa.text("'seed'"), nullable=False)
    )
    op.add_column(
        "watchlist", sa.Column("pinned", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )
    op.add_column("watchlist", sa.Column("removed_at", timestamp, nullable=True))
    op.create_check_constraint(
        op.f(WATCHLIST_SOURCE_CHECK), "watchlist", "source IN ('seed', 'user', 'holding', 'universe')"
    )

    op.create_foreign_key(OPPORTUNITY_FK, "paper_trades", "opportunities", ["opportunity_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint(OPPORTUNITY_FK, "paper_trades", type_="foreignkey")
    # The referenced rows are dropped below; dangling ids would block the FK of a later upgrade.
    op.execute("UPDATE paper_trades SET opportunity_id = NULL WHERE opportunity_id IS NOT NULL")
    op.drop_constraint(op.f(WATCHLIST_SOURCE_CHECK), "watchlist", type_="check")
    for name in ("removed_at", "pinned", "source"):
        op.drop_column("watchlist", name)
    op.drop_table("universe_snapshots")
    op.drop_index("ix_opportunities_status_expires_at", table_name="opportunities")
    op.drop_table("opportunities")

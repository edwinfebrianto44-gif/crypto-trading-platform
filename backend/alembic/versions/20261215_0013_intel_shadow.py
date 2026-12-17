"""Intel shadow mode: news sources and items, community metrics, Fear & Greed history, paper observations.

``community_metrics`` is a hypertable (7-day chunks, compressed after 7 days, kept 180 days). ``news_items``
stays a regular table because ``url_canonical`` is unique; the intel runner deletes items older than 180 days.
``fear_greed_daily`` and ``paper_observations`` are permanent; ``paper_observations`` is append-only for the
application role, like the audit tables of migration 0012.

Revision ID: 0013_intel_shadow
Revises: 0012_paper_trading
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_intel_shadow"
down_revision: str | None = "0012_paper_trading"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _text_array(name: str) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "news_sources",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("tier", sa.Text(), nullable=False),
        sa.Column("owner_group", sa.Text(), nullable=False),
        sa.Column("lang", sa.Text(), nullable=False),
        _text_array("categories"),
        sa.Column("poll_interval_s", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("etag", sa.Text(), nullable=True),
        sa.Column("last_modified", sa.Text(), nullable=True),
        sa.Column("last_fetch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.Text(), nullable=True),
        sa.Column("parser", sa.Text(), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_news_sources"),
        sa.UniqueConstraint("code", name="uq_news_sources_code"),
        sa.CheckConstraint("kind IN ('rss', 'gdelt', 'html')", name="ck_news_sources_kind_valid"),
        sa.CheckConstraint(
            "tier IN ('official', 'major', 'crypto_media', 'aggregator', 'community')",
            name="ck_news_sources_tier_valid",
        ),
        sa.CheckConstraint("poll_interval_s >= 60", name="ck_news_sources_poll_interval_valid"),
    )

    op.create_table(
        "news_items",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("url_canonical", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lang", sa.Text(), nullable=False),
        _text_array("categories"),
        _text_array("assets"),
        _text_array("exchanges"),
        sa.Column("sentiment", sa.Text(), nullable=False),
        sa.Column("impact", sa.Text(), nullable=False),
        sa.Column("assessed_by", sa.Text(), nullable=False),
        sa.Column("relevant", sa.Boolean(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("verification", sa.Text(), nullable=False),
        sa.Column("title_key", sa.Text(), nullable=False),
        sa.Column("cluster_id", sa.BigInteger(), nullable=True),
        sa.Column("confirmations", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("official", sa.Boolean(), nullable=False),
        sa.Column("price_reaction", postgresql.JSONB(), nullable=True),
        sa.Column("priority", sa.Text(), nullable=True),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rules_version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_news_items"),
        sa.ForeignKeyConstraint(
            ["source_id"], ["news_sources.id"], name="fk_news_items_source_id_news_sources"
        ),
        # A cleaned-up notification must not block or delete the news item.
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name="fk_news_items_notification_id_notifications",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("url_canonical", name="uq_news_items_url_canonical"),
        sa.CheckConstraint("length(title) <= 300", name="ck_news_items_title_length"),
        sa.CheckConstraint("length(summary) <= 1000", name="ck_news_items_summary_length"),
        sa.CheckConstraint(
            "sentiment IN ('negative', 'neutral', 'positive', 'uncertain')",
            name="ck_news_items_sentiment_valid",
        ),
        sa.CheckConstraint(
            "impact IN ('VERY_NEGATIVE', 'NEGATIVE', 'NEUTRAL', 'POSITIVE', 'VERY_POSITIVE', 'UNCERTAIN')",
            name="ck_news_items_impact_valid",
        ),
        sa.CheckConstraint(
            "assessed_by IN ('rules', 'llm', 'rules+llm')", name="ck_news_items_assessed_by_valid"
        ),
        sa.CheckConstraint("confidence IN ('low', 'medium', 'high')", name="ck_news_items_confidence_valid"),
        sa.CheckConstraint(
            "verification IN ('unverified', 'confirmed', 'official')", name="ck_news_items_verification_valid"
        ),
        sa.CheckConstraint("priority IN ('P0', 'P1', 'P2', 'P3')", name="ck_news_items_priority_valid"),
    )
    op.create_index("ix_news_items_first_seen_at", "news_items", [sa.text("first_seen_at DESC")])
    op.create_index("ix_news_items_cluster_id", "news_items", ["cluster_id"])
    op.create_index("ix_news_items_assets", "news_items", ["assets"], postgresql_using="gin")
    op.create_index("ix_news_items_title_key_first_seen_at", "news_items", ["title_key", "first_seen_at"])

    op.create_table(
        "community_metrics",
        sa.Column("bucket", sa.DateTime(timezone=True), nullable=False),
        sa.Column("asset_symbol", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("mentions", sa.Integer(), nullable=False),
        sa.Column("unique_authors", sa.Integer(), nullable=False),
        sa.Column("spam_filtered", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("value", sa.Double(), nullable=True),
        sa.Column("baseline_mean", sa.Double(), nullable=True),
        sa.Column("baseline_std", sa.Double(), nullable=True),
        sa.Column("z", sa.Double(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("bucket", "asset_symbol", "source", name="pk_community_metrics"),
        sa.CheckConstraint("source IN ('bluesky')", name="ck_community_metrics_source_valid"),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('community_metrics', by_range('bucket', INTERVAL '7 days'), "
            "create_default_indexes => false)"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE community_metrics SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'asset_symbol, source', "
            "timescaledb.compress_orderby = 'bucket DESC')"
        )
    )
    op.execute(
        sa.text("SELECT add_compression_policy('community_metrics', compress_after => INTERVAL '7 days')")
    )
    op.execute(sa.text("SELECT add_retention_policy('community_metrics', drop_after => INTERVAL '180 days')"))

    op.create_table(
        "fear_greed_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("value", sa.SmallInteger(), nullable=False),
        sa.Column("classification", sa.Text(), nullable=False),
        sa.Column("source_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("source", sa.Text(), server_default=sa.text("'alternative.me'"), nullable=False),
        sa.PrimaryKeyConstraint("day", name="pk_fear_greed_daily"),
        sa.CheckConstraint("value BETWEEN 0 AND 100", name="ck_fear_greed_daily_value_valid"),
    )

    op.create_table(
        "paper_observations",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_paper_observations"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["paper_runs.id"], name="fk_paper_observations_run_id_paper_runs"
        ),
        sa.UniqueConstraint("run_id", "kind", "as_of", name="uq_paper_observations_run_id_kind_as_of"),
        sa.CheckConstraint(
            "kind IN ('risk', 'news', 'sentiment', 'alert_quality')", name="ck_paper_observations_kind_valid"
        ),
    )

    # Append-only for the services, like APPEND_ONLY in 0012: the owner (migrations, tests) keeps full rights.
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'crypto_intel_app') THEN
            REVOKE UPDATE, DELETE, TRUNCATE ON paper_observations FROM crypto_intel_app;
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("paper_observations")
    op.drop_table("fear_greed_daily")
    op.execute(sa.text("SELECT remove_retention_policy('community_metrics', if_exists => true)"))
    op.execute(sa.text("SELECT remove_compression_policy('community_metrics', if_exists => true)"))
    op.drop_table("community_metrics")
    op.drop_index("ix_news_items_title_key_first_seen_at", table_name="news_items")
    op.drop_index("ix_news_items_assets", table_name="news_items")
    op.drop_index("ix_news_items_cluster_id", table_name="news_items")
    op.drop_index("ix_news_items_first_seen_at", table_name="news_items")
    op.drop_table("news_items")
    op.drop_table("news_sources")

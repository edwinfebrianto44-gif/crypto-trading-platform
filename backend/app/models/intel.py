"""Market intelligence: news sources and items, community metrics, Fear & Greed (migrations 0013, 0019).

``news_sources`` rows are upserted from ``feeds.yaml`` at start. ``news_items`` is a regular table (the unique
``url_canonical`` needs it); the intel runner deletes items older than 180 days. ``community_metrics`` is a
TimescaleDB hypertable (Core ``Table``; chunks, compression and 180-day retention live in the migration).
``fear_greed_daily`` is permanent: the history back to 2018-02-01 is needed.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    Table,
    Text,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

SOURCE_KINDS = ("rss", "gdelt", "html")
SOURCE_TIERS = ("official", "major", "crypto_media", "aggregator", "community")
MIN_POLL_INTERVAL_S = 60
SENTIMENTS = ("negative", "neutral", "positive", "uncertain")
IMPACTS = ("VERY_NEGATIVE", "NEGATIVE", "NEUTRAL", "POSITIVE", "VERY_POSITIVE", "UNCERTAIN")
ASSESSORS = ("rules", "llm", "rules+llm")
CONFIDENCES = ("low", "medium", "high")
VERIFICATIONS = ("unverified", "confirmed", "official")
PRIORITIES = ("P0", "P1", "P2", "P3")
COMMUNITY_SOURCES = ("bluesky",)
DIVERGENCES = ("attention_without_price", "price_without_attention")
TITLE_MAX_CHARS = 300
SUMMARY_MAX_CHARS = 1000


def _one_of(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def _text_array() -> Mapped[list[str]]:
    return mapped_column(ARRAY(Text), server_default=sql_text("'{}'::text[]"), nullable=False)


class NewsSource(Base):
    """One feed from ``feeds.yaml`` plus its polling state (conditional GET headers, failures)."""

    __tablename__ = "news_sources"
    __table_args__ = (
        CheckConstraint(_one_of("kind", SOURCE_KINDS), name="kind_valid"),
        CheckConstraint(_one_of("tier", SOURCE_TIERS), name="tier_valid"),
        CheckConstraint(f"poll_interval_s >= {MIN_POLL_INTERVAL_S}", name="poll_interval_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str] = mapped_column(Text, nullable=False)
    # The publisher: items count as independent confirmations only across owner groups.
    owner_group: Mapped[str] = mapped_column(Text, nullable=False)
    lang: Mapped[str] = mapped_column(Text, nullable=False)
    categories: Mapped[list[str]] = _text_array()
    poll_interval_s: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    etag: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_modified: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_fetch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    parser: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, server_default=sql_text("0"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class NewsItem(Base):
    """One news item, deduplicated by canonical URL, with its rules (or LLM) assessment and verification."""

    __tablename__ = "news_items"
    __table_args__ = (
        CheckConstraint(f"length(title) <= {TITLE_MAX_CHARS}", name="title_length"),
        CheckConstraint(f"length(summary) <= {SUMMARY_MAX_CHARS}", name="summary_length"),
        CheckConstraint(_one_of("sentiment", SENTIMENTS), name="sentiment_valid"),
        CheckConstraint(_one_of("impact", IMPACTS), name="impact_valid"),
        CheckConstraint(_one_of("assessed_by", ASSESSORS), name="assessed_by_valid"),
        CheckConstraint(_one_of("confidence", CONFIDENCES), name="confidence_valid"),
        CheckConstraint(_one_of("verification", VERIFICATIONS), name="verification_valid"),
        CheckConstraint(_one_of("priority", PRIORITIES), name="priority_valid"),
        CheckConstraint(_one_of("llm_sentiment", SENTIMENTS), name="llm_sentiment_valid"),
        Index("ix_news_items_first_seen_at", sql_text("first_seen_at DESC")),
        Index("ix_news_items_cluster_id", "cluster_id"),
        Index("ix_news_items_assets", "assets", postgresql_using="gin"),
        Index("ix_news_items_title_key_first_seen_at", "title_key", "first_seen_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("news_sources.id"), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_canonical: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    # Stored only for relevant items; the runner caps it at 500 characters.
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lang: Mapped[str] = mapped_column(Text, nullable=False)
    categories: Mapped[list[str]] = _text_array()
    assets: Mapped[list[str]] = _text_array()
    exchanges: Mapped[list[str]] = _text_array()
    sentiment: Mapped[str] = mapped_column(Text, nullable=False)
    impact: Mapped[str] = mapped_column(Text, nullable=False)
    assessed_by: Mapped[str] = mapped_column(Text, nullable=False)
    relevant: Mapped[bool] = mapped_column(Boolean, nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    verification: Mapped[str] = mapped_column(Text, nullable=False)
    # Hash of the normalised title; finds the same story from other sources.
    title_key: Mapped[str] = mapped_column(Text, nullable=False)
    cluster_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    confirmations: Mapped[int] = mapped_column(Integer, server_default=sql_text("0"), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    official: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price_reaction: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    priority: Mapped[str | None] = mapped_column(Text, nullable=True)
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    rules_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Gemini batch answer (migration 0019); NULL/empty when the item was not sent or the answer was invalid.
    llm_sentiment: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_assets: Mapped[list[str]] = _text_array()
    # The llm_calls row of the answer (no FK: llm_calls is a hypertable with a 90-day retention).
    llm_call_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


# Mentions of one asset per time bucket and source (Bluesky Jetstream), with the rolling baseline and z-score.
community_metrics = Table(
    "community_metrics",
    Base.metadata,
    Column("bucket", DateTime(timezone=True), nullable=False),
    Column("asset_symbol", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("mentions", Integer, nullable=False),
    Column("unique_authors", Integer, nullable=False),
    Column("spam_filtered", Integer, server_default=sql_text("0"), nullable=False),
    Column("value", Double, nullable=True),
    Column("baseline_mean", Double, nullable=True),
    Column("baseline_std", Double, nullable=True),
    Column("z", Double, nullable=True),
    Column("observed_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    # M10 (migration 0019): attention vs price divergence of the bucket, and the 1h move in ATR14(1h) units.
    Column("divergence", Text, nullable=True),
    Column("price_move_atr", Double, nullable=True),
    PrimaryKeyConstraint("bucket", "asset_symbol", "source", name="pk_community_metrics"),
    CheckConstraint(_one_of("source", COMMUNITY_SOURCES), name="source_valid"),
    CheckConstraint(_one_of("divergence", DIVERGENCES), name="divergence_valid"),
)


class FearGreedDaily(Base):
    """The daily Crypto Fear & Greed Index (alternative.me), one row per UTC day."""

    __tablename__ = "fear_greed_daily"
    __table_args__ = (CheckConstraint("value BETWEEN 0 AND 100", name="value_valid"),)

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    classification: Mapped[str] = mapped_column(Text, nullable=False)
    source_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    source: Mapped[str] = mapped_column(Text, server_default=sql_text("'alternative.me'"), nullable=False)

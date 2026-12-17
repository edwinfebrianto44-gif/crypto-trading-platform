"""News agent and community agent (M9, M10): Gemini call audit, LLM answers on news items, divergences.

``llm_calls`` is a hypertable (7-day chunks, kept 90 days, not compressed); its primary key includes the
time column, as TimescaleDB requires. ``news_items`` gains the Gemini answer (``llm_sentiment`` with the
same values as ``sentiment``, ``llm_assets`` default '{}', ``llm_call_id`` without FK: the referenced rows
are dropped after 90 days). ``community_metrics`` (compressed hypertable) gains ``divergence`` and
``price_move_atr``. All new columns on existing tables are nullable or have a default.

CHECK names are passed through ``op.f`` so they are stored exactly as written (see 0014).

Revision ID: 0019_intel
Revises: 0018_opportunities
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019_intel"
down_revision: str | None = "0018_opportunities"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LLM_SENTIMENT_CHECK = "ck_news_items_llm_sentiment_valid"
DIVERGENCE_CHECK = "ck_community_metrics_divergence_valid"


def upgrade() -> None:
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", "called_at", name="pk_llm_calls"),
        sa.CheckConstraint(
            "purpose IN ('news_batch', 'nl_parse', 'report_summary')", name=op.f("ck_llm_calls_purpose_valid")
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'invalid_output', 'rate_limited', 'server_error', 'timeout', "
            "'budget_exhausted', 'permanent_error')",
            name=op.f("ck_llm_calls_status_valid"),
        ),
        sa.CheckConstraint("length(error) <= 300", name=op.f("ck_llm_calls_error_length")),
    )
    op.execute(
        sa.text(
            "SELECT create_hypertable('llm_calls', by_range('called_at', INTERVAL '7 days'), "
            "create_default_indexes => false)"
        )
    )
    op.execute(sa.text("SELECT add_retention_policy('llm_calls', drop_after => INTERVAL '90 days')"))

    op.add_column("news_items", sa.Column("llm_sentiment", sa.Text(), nullable=True))
    op.add_column(
        "news_items",
        sa.Column(
            "llm_assets", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False
        ),
    )
    op.add_column("news_items", sa.Column("llm_call_id", sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        op.f(LLM_SENTIMENT_CHECK),
        "news_items",
        "llm_sentiment IN ('negative', 'neutral', 'positive', 'uncertain')",
    )

    op.add_column("community_metrics", sa.Column("divergence", sa.Text(), nullable=True))
    op.add_column("community_metrics", sa.Column("price_move_atr", sa.Double(), nullable=True))
    op.create_check_constraint(
        op.f(DIVERGENCE_CHECK),
        "community_metrics",
        "divergence IN ('attention_without_price', 'price_without_attention')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f(DIVERGENCE_CHECK), "community_metrics", type_="check")
    op.drop_column("community_metrics", "price_move_atr")
    op.drop_column("community_metrics", "divergence")
    op.drop_constraint(op.f(LLM_SENTIMENT_CHECK), "news_items", type_="check")
    for name in ("llm_call_id", "llm_assets", "llm_sentiment"):
        op.drop_column("news_items", name)
    op.execute(sa.text("SELECT remove_retention_policy('llm_calls', if_exists => true)"))
    op.drop_table("llm_calls")

"""Notification orchestrator (M4): priority, category, dedupe and group keys, held queue, audit columns.

Every new column is nullable or has a default, so the pre-M4 notifier keeps inserting rows unchanged.
``priority`` defaults to 'P3' (SPEC gives no default): with the new CHECK "priority IS NULL exactly for
category 'reply'" a legacy insert (category default 'system', no priority) would otherwise be rejected.
Writers of reply rows must therefore set ``priority`` to NULL explicitly.

Existing rows are backfilled from the kind policy (SPEC B.3): category and priority per kind, and
``dedupe_key = 'event:' || outbox_event_id``. ``price_movement`` gets P2 because holdings at the time are
unknown; kinds outside the table keep the defaults ('system', 'P3'). The downgrade maps ``queued`` to
``pending`` and ``suppressed``/``aggregated`` to ``expired`` before restoring the four-status CHECK.

CHECK names are passed through ``op.f`` so they are stored exactly as written (the metadata naming convention
``ck_%(table_name)s_%(constraint_name)s`` would otherwise prefix a full name a second time, which is how 0002
stored ``ck_notifications_ck_notifications_status_valid``). The status CHECK is recreated under the model's
name ``ck_notifications_status_valid``; the downgrade restores the old name.

Revision ID: 0014_orchestrator
Revises: 0013_intel_shadow
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014_orchestrator"
down_revision: str | None = "0013_intel_shadow"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES_V1 = "status IN ('pending', 'sent', 'failed', 'expired')"
STATUSES_V2 = "status IN ('pending', 'queued', 'sent', 'failed', 'expired', 'suppressed', 'aggregated')"
STATUS_CHECK_V1 = "ck_notifications_ck_notifications_status_valid"  # as stored by 0002
STATUS_CHECK_V2 = "ck_notifications_status_valid"

# The 32 pre-M4 kinds (SPEC B.3 kind policy, "Kinds (existing, 32)").
BACKFILL_CATEGORY_PRIORITY = """
UPDATE notifications AS n
SET category = p.category, priority = p.priority
FROM (VALUES
  ('service_down', 'system', 'P1'),
  ('data_source_down', 'system', 'P1'),
  ('database_down', 'system', 'P1'),
  ('backup_failed', 'system', 'P1'),
  ('bot_polling_blocked', 'system', 'P1'),
  ('paper_incident', 'system', 'P1'),
  ('system_online', 'system', 'P3'),
  ('service_recovered', 'system', 'P3'),
  ('data_source_recovered', 'system', 'P3'),
  ('database_recovered', 'system', 'P3'),
  ('backup_recovered', 'system', 'P3'),
  ('bot_polling_resumed', 'system', 'P3'),
  ('system_health_report', 'system', 'P3'),
  ('test', 'system', 'P3'),
  ('price_movement', 'analysis', 'P2'),
  ('volume_anomaly', 'analysis', 'P3'),
  ('news_digest', 'news', 'P2'),
  ('paper_started', 'analysis', 'P2'),
  ('paper_trade', 'analysis', 'P2'),
  ('paper_daily', 'analysis', 'P2'),
  ('paper_weekly', 'analysis', 'P2'),
  ('paper_closed', 'analysis', 'P2'),
  ('reply_help', 'reply', NULL),
  ('reply_status', 'reply', NULL),
  ('reply_notice', 'reply', NULL),
  ('reply_portfolio_recorded', 'reply', NULL),
  ('reply_portfolio_confirm', 'reply', NULL),
  ('reply_portfolio_done', 'reply', NULL),
  ('reply_portfolio_problem', 'reply', NULL),
  ('reply_portfolio_history', 'reply', NULL),
  ('reply_portfolio_positions', 'reply', NULL),
  ('reply_paper', 'reply', NULL)
) AS p (kind, category, priority)
WHERE n.kind = p.kind
"""

NEW_CHECKS = (
    ("ck_notifications_priority_valid", "priority IN ('P0', 'P1', 'P2', 'P3')"),
    (
        "ck_notifications_category_valid",
        "category IN ('reply', 'portfolio', 'analysis', 'news', 'system')",
    ),
    ("ck_notifications_priority_null_iff_reply", "(category = 'reply') = (priority IS NULL)"),
    (
        "ck_notifications_aggregated_into_iff_aggregated",
        "(status = 'aggregated') = (aggregated_into IS NOT NULL)",
    ),
    (
        "ck_notifications_suppressed_reason_required",
        "status <> 'suppressed' OR suppressed_reason IS NOT NULL",
    ),
)

NEW_COLUMNS = (
    "priority",
    "category",
    "dedupe_key",
    "group_key",
    "span_start",
    "span_end",
    "level_rank",
    "expires_at",
    "deliver_after",
    "suppressed_reason",
    "aggregated_into",
    "template",
    "template_version",
    "data",
    "buttons",
    "silent",
    "reply_to_message_id",
)


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    columns = (
        sa.Column("priority", sa.Text(), server_default=sa.text("'P3'"), nullable=True),
        sa.Column("category", sa.Text(), server_default=sa.text("'system'"), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("group_key", sa.Text(), nullable=True),
        sa.Column("span_start", timestamp, nullable=True),
        sa.Column("span_end", timestamp, nullable=True),
        sa.Column("level_rank", sa.SmallInteger(), nullable=True),
        sa.Column("expires_at", timestamp, nullable=True),
        sa.Column("deliver_after", timestamp, nullable=True),
        sa.Column("suppressed_reason", sa.Text(), nullable=True),
        sa.Column("aggregated_into", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("template", sa.Text(), nullable=True),
        sa.Column("template_version", sa.Integer(), nullable=True),
        sa.Column("data", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("buttons", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("silent", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("reply_to_message_id", sa.BigInteger(), nullable=True),
    )
    for column in columns:
        op.add_column("notifications", column)
    op.create_foreign_key(
        "fk_notifications_aggregated_into_notifications",
        "notifications",
        "notifications",
        ["aggregated_into"],
        ["id"],
        ondelete="SET NULL",
    )

    op.execute(BACKFILL_CATEGORY_PRIORITY)
    op.execute("UPDATE notifications SET dedupe_key = 'event:' || outbox_event_id::text")

    op.drop_constraint(op.f(STATUS_CHECK_V1), "notifications", type_="check")
    op.create_check_constraint(op.f(STATUS_CHECK_V2), "notifications", STATUSES_V2)
    for name, condition in NEW_CHECKS:
        op.create_check_constraint(op.f(name), "notifications", condition)

    op.create_index(
        "ix_notifications_dedupe_key_requested_at",
        "notifications",
        ["dedupe_key", sa.text("requested_at DESC")],
        postgresql_where=sa.text("dedupe_key IS NOT NULL"),
    )
    op.create_index(
        "ix_notifications_status_priority_requested_at",
        "notifications",
        ["status", "priority", "requested_at"],
    )
    op.create_index(
        "ix_notifications_group_key_requested_at",
        "notifications",
        ["group_key", "requested_at"],
        postgresql_where=sa.text("group_key IS NOT NULL"),
    )
    op.create_index(
        "ix_notifications_queued",
        "notifications",
        ["deliver_after"],
        postgresql_where=sa.text("status = 'queued'"),
    )


def downgrade() -> None:
    for name, _ in reversed(NEW_CHECKS):
        op.drop_constraint(op.f(name), "notifications", type_="check")
    op.drop_constraint(op.f(STATUS_CHECK_V2), "notifications", type_="check")
    op.execute(
        "UPDATE notifications SET status = CASE status WHEN 'queued' THEN 'pending' ELSE 'expired' END "
        "WHERE status IN ('queued', 'suppressed', 'aggregated')"
    )
    op.drop_index("ix_notifications_queued", table_name="notifications")
    op.drop_index("ix_notifications_group_key_requested_at", table_name="notifications")
    op.drop_index("ix_notifications_status_priority_requested_at", table_name="notifications")
    op.drop_index("ix_notifications_dedupe_key_requested_at", table_name="notifications")
    op.drop_constraint("fk_notifications_aggregated_into_notifications", "notifications", type_="foreignkey")
    for name in reversed(NEW_COLUMNS):
        op.drop_column("notifications", name)
    op.create_check_constraint(op.f(STATUS_CHECK_V1), "notifications", STATUSES_V1)

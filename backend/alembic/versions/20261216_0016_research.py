"""Research (M6): opportunity paper trade columns and the walk-forward fold.

All new columns are nullable, so the existing paper and backtest writers are unaffected.
``paper_trades.opportunity_id`` gets its FK in 0018, when ``opportunities`` exists. The existing CHECKs
already allow ``source = 'opportunity'`` and ``exit_reason IN ('signal', 'invalidation', 'horizon')``.

Revision ID: 0016_research
Revises: 0015_ta_patterns
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_research"
down_revision: str | None = "0015_ta_patterns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRANSACTION_FK = "fk_paper_trades_portfolio_transaction_id_portfolio_transactions"


def upgrade() -> None:
    op.add_column("paper_trades", sa.Column("notional_idr", sa.Numeric(24, 2), nullable=True))
    op.add_column(
        "paper_trades", sa.Column("portfolio_transaction_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.add_column("paper_trades", sa.Column("opportunity_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("paper_trades", sa.Column("invalidation_price", sa.Double(), nullable=True))
    op.add_column("paper_trades", sa.Column("shortfall_bps", sa.Double(), nullable=True))
    op.create_foreign_key(
        TRANSACTION_FK, "paper_trades", "portfolio_transactions", ["portfolio_transaction_id"], ["id"]
    )
    op.create_index("ix_paper_trades_opportunity_id", "paper_trades", ["opportunity_id"])
    op.add_column("signal_stats", sa.Column("fold", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("signal_stats", "fold")
    op.drop_index("ix_paper_trades_opportunity_id", table_name="paper_trades")
    op.drop_constraint(TRANSACTION_FK, "paper_trades", type_="foreignkey")
    for name in (
        "shortfall_bps",
        "invalidation_price",
        "opportunity_id",
        "portfolio_transaction_id",
        "notional_idr",
    ):
        op.drop_column("paper_trades", name)

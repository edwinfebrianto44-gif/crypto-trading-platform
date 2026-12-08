"""Candle fields that some exchanges do not report become nullable (IDR markets from Indodax).

Indodax OHLC history has no quote volume, trade count or taker volumes. They are stored as NULL rather
than estimated. The CHECK constraints already treat NULL as passing.

Revision ID: 0005_candles_optional_fields
Revises: 0004_orderbook
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_candles_optional_fields"
down_revision: str | None = "0004_orderbook"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPTIONAL = ("quote_volume", "trades", "taker_buy_base", "taker_buy_quote")


def upgrade() -> None:
    for column in OPTIONAL:
        op.execute(sa.text(f"ALTER TABLE candles ALTER COLUMN {column} DROP NOT NULL"))


def downgrade() -> None:
    # Rows without these values cannot satisfy NOT NULL again; they come from exchanges that never report
    # them and are fetched again if this migration is re-applied.
    condition = " OR ".join(f"{column} IS NULL" for column in OPTIONAL)
    op.execute(sa.text(f"DELETE FROM candles WHERE {condition}"))  # noqa: S608  # constant column names
    for column in OPTIONAL:
        op.execute(sa.text(f"ALTER TABLE candles ALTER COLUMN {column} SET NOT NULL"))

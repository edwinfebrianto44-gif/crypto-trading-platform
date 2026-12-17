"""Daily universe discovery snapshots (migration 0018, SPEC B.7 M8).

``universe_snapshots`` stores every evaluated pair of a discovery day per venue, with the first failed filter
and whether it entered the watchlist universe. Permanent (about 540 rows per day).
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import Boolean, CheckConstraint, Date, Double, Integer, Text
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

UNIVERSE_VENUES = ("binance", "indodax")


class UniverseSnapshot(Base):
    """One evaluated pair of one discovery day."""

    __tablename__ = "universe_snapshots"
    __table_args__ = (CheckConstraint("venue IN ('binance', 'indodax')", name="venue_valid"),)

    snapshot_date: Mapped[date] = mapped_column(Date, primary_key=True)
    venue: Mapped[str] = mapped_column(Text, primary_key=True)
    asset_symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    exchange_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    # Position by 24 h quote volume among the pairs that passed every filter (1 = highest).
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quote_volume_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    spread_bps: Mapped[float | None] = mapped_column(Double, nullable=True)
    listing_age_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The first failed filter (empty when all passed).
    filters_failed: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=sql_text("'{}'::text[]"), nullable=False
    )
    included: Mapped[bool] = mapped_column(Boolean, nullable=False)

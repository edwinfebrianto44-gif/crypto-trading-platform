"""Reference data: assets, the exchange markets that quote them, and the watchlist."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class Asset(TimestampMixin, Base):
    __tablename__ = "assets"
    __table_args__ = (CheckConstraint("symbol = upper(symbol)", name="symbol_upper"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    symbol: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    coingecko_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)


class Market(TimestampMixin, Base):
    __tablename__ = "markets"
    __table_args__ = (
        Index("uq_markets_exchange_exchange_symbol", "exchange", "exchange_symbol", unique=True),
        # At most one primary market per asset; it is the default source for that asset's analysis.
        Index(
            "uq_markets_primary_per_asset",
            "asset_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assets.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    exchange: Mapped[str] = mapped_column(Text, nullable=False)
    exchange_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    base: Mapped[str] = mapped_column(Text, nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)


WATCHLIST_SOURCES = ("seed", "user", "holding", "universe")


class WatchlistItem(Base):
    __tablename__ = "watchlist"
    __table_args__ = (
        CheckConstraint("source IN ('seed', 'user', 'holding', 'universe')", name="source_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assets.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Dynamic watchlist (migration 0018). ``source``: why the asset is watched (one row per asset;
    # precedence user > holding > seed > universe); rows from before 0018 and from seeding are 'seed'.
    # ``pinned`` rows are never deactivated by discovery; ``removed_at`` is set when the row is switched off.
    source: Mapped[str] = mapped_column(Text, server_default=text("'seed'"), nullable=False)
    pinned: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

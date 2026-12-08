"""Market data tables. ``candles`` is a TimescaleDB hypertable (settings in migration 0003)."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Double,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    Table,
    Text,
    func,
)

from app.models.base import Base

TIMEFRAMES_SQL = "'1m', '5m', '15m', '1h', '4h', '1d', '1w'"

candles = Table(
    "candles",
    Base.metadata,
    Column("market_id", BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False),
    Column("timeframe", Text, nullable=False),
    Column("open_time", DateTime(timezone=True), nullable=False),
    Column("close_time", DateTime(timezone=True), nullable=False),
    Column("open", Double, nullable=False),
    Column("high", Double, nullable=False),
    Column("low", Double, nullable=False),
    Column("close", Double, nullable=False),
    Column("volume", Double, nullable=False),
    Column("quote_volume", Double, nullable=False),
    Column("trades", Integer, nullable=False),
    Column("taker_buy_base", Double, nullable=False),
    Column("taker_buy_quote", Double, nullable=False),
    # "rest" (backfill and gap repair) or "ws" (live stream).
    Column("source", Text, nullable=False),
    Column("ingested_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("market_id", "timeframe", "open_time", name="pk_candles"),
    CheckConstraint(f"timeframe IN ({TIMEFRAMES_SQL})", name="timeframe_valid"),
    CheckConstraint("source IN ('rest', 'ws')", name="source_valid"),
    CheckConstraint(
        "low > 0 AND high >= greatest(open, close, low) AND low <= least(open, close, high)",
        name="ohlc_valid",
    ),
    CheckConstraint("volume >= 0 AND quote_volume >= 0 AND trades >= 0", name="volume_valid"),
)

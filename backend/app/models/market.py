"""Market data tables, all TimescaleDB hypertables (settings in migrations 0003, 0004 and 0007)."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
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
    # NULL when the exchange does not report the value (Indodax; migration 0005).
    Column("quote_volume", Double, nullable=True),
    Column("trades", Integer, nullable=True),
    Column("taker_buy_base", Double, nullable=True),
    Column("taker_buy_quote", Double, nullable=True),
    # "rest" (backfill and gap repair), "ws" (live stream) or "bulk" (data.binance.vision archives, 0015).
    Column("source", Text, nullable=False),
    Column("ingested_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("market_id", "timeframe", "open_time", name="pk_candles"),
    CheckConstraint(f"timeframe IN ({TIMEFRAMES_SQL})", name="timeframe_valid"),
    CheckConstraint("source IN ('rest', 'ws', 'bulk')", name="source_valid"),
    CheckConstraint(
        "low > 0 AND high >= greatest(open, close, low) AND low <= least(open, close, high)",
        name="ohlc_valid",
    ),
    CheckConstraint("volume >= 0 AND quote_volume >= 0 AND trades >= 0", name="volume_valid"),
)


# One row per order book sample. "ws": top 20 levels from the partial book stream (every 30 s).
# "rest": deep REST snapshot (every 5 min) that also yields depth within +-1% and +-2% of mid; those depth
# columns are NULL when the snapshot does not reach that far.
orderbook_snapshots = Table(
    "orderbook_snapshots",
    Base.metadata,
    Column("market_id", BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("source", Text, nullable=False),
    Column("last_update_id", BigInteger, nullable=False),
    Column("best_bid", Double, nullable=False),
    Column("best_ask", Double, nullable=False),
    Column("best_bid_qty", Double, nullable=False),
    Column("best_ask_qty", Double, nullable=False),
    Column("mid", Double, nullable=False),
    Column("spread_bps", Double, nullable=False),
    Column("bid_levels", Integer, nullable=False),
    Column("ask_levels", Integer, nullable=False),
    Column("bid_notional", Double, nullable=False),
    Column("ask_notional", Double, nullable=False),
    Column("bid_reach_pct", Double, nullable=False),
    Column("ask_reach_pct", Double, nullable=False),
    Column("bid_depth_1pct", Double, nullable=True),
    Column("ask_depth_1pct", Double, nullable=True),
    Column("bid_depth_2pct", Double, nullable=True),
    Column("ask_depth_2pct", Double, nullable=True),
    Column("ingested_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("market_id", "source", "ts", name="pk_orderbook_snapshots"),
    CheckConstraint("source IN ('rest', 'ws')", name="source_valid"),
    CheckConstraint("best_bid > 0 AND best_ask > best_bid", name="prices_valid"),
    CheckConstraint("bid_levels > 0 AND ask_levels > 0", name="levels_valid"),
)


# Binance price compared with another source (blueprint §4.3): OKX every 30 s, CoinGecko every 5 min.
# ``reference_price`` is the Binance mid; ``divergent`` means |deviation_bps| > threshold_bps.
price_checks = Table(
    "price_checks",
    Base.metadata,
    Column("market_id", BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("source", Text, nullable=False),
    Column("price", Double, nullable=False),
    Column("reference_price", Double, nullable=False),
    Column("deviation_bps", Double, nullable=False),
    Column("threshold_bps", Double, nullable=False),
    Column("divergent", Boolean, nullable=False),
    Column("ingested_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("market_id", "source", "ts", name="pk_price_checks"),
    CheckConstraint("source IN ('okx', 'coingecko')", name="source_valid"),
    CheckConstraint("price > 0 AND reference_price > 0 AND threshold_bps > 0", name="values_valid"),
)

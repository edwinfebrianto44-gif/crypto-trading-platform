"""Signals, paper trades and validation statistics (migrations 0008, 0015, 0016, 0018; docs/SIGNALS.md).

``ta_signals`` and ``signal_outcomes`` are TimescaleDB hypertables, so they are Core ``Table`` objects.
Returns, MAE and MFE are fractions: 0.01 means 1%.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    Table,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin
from app.models.market import TIMEFRAMES_SQL

ta_signals = Table(
    "ta_signals",
    Base.metadata,
    Column("market_id", BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False),
    Column("timeframe", Text, nullable=False),
    # Open time of the evaluated candle; the evaluation uses candles up to and including its close.
    Column("open_time", DateTime(timezone=True), nullable=False),
    Column("name", Text, nullable=False),
    Column("detector_version", Integer, nullable=False),
    Column("direction", Text, nullable=False),
    Column("params_hash", Text, nullable=False),
    # Every input and condition of the decision.
    Column("context", JSONB, server_default=text("'{}'::jsonb"), nullable=False),
    Column("checks_passed", Integer, nullable=False),
    # True while the rule is in paper trading: recorded, never sent.
    Column("shadow", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint(
        "market_id", "timeframe", "open_time", "name", "detector_version", name="pk_ta_signals"
    ),
    CheckConstraint(f"timeframe IN ({TIMEFRAMES_SQL})", name="timeframe_valid"),
    CheckConstraint("direction IN ('bullish', 'bearish', 'neutral')", name="direction_valid"),
)

# Live outcome of a ``ta_signals`` row (migration 0015): entry at the next open, exit at the close of the
# signal candle + ``horizon`` candles, net of ``cost_model``. No FK to the ta_signals hypertable.
signal_outcomes = Table(
    "signal_outcomes",
    Base.metadata,
    Column("market_id", BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False),
    Column("timeframe", Text, nullable=False),
    # Open time of the signal candle (the ta_signals row).
    Column("open_time", DateTime(timezone=True), nullable=False),
    Column("name", Text, nullable=False),
    Column("detector_version", Integer, nullable=False),
    Column("horizon", Integer, nullable=False),  # candles
    Column("cost_model", Text, nullable=False),
    Column("entry_time", DateTime(timezone=True), nullable=False),
    Column("entry_price", Double, nullable=False),
    Column("exit_time", DateTime(timezone=True), nullable=False),
    Column("exit_price", Double, nullable=False),
    Column("ret_gross", Double, nullable=False),
    Column("ret_net", Double, nullable=False),
    Column("mae", Double, nullable=False),
    Column("mfe", Double, nullable=False),
    Column("computed_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint(
        "market_id",
        "timeframe",
        "open_time",
        "name",
        "detector_version",
        "horizon",
        "cost_model",
        name="pk_signal_outcomes",
    ),
    CheckConstraint(f"timeframe IN ({TIMEFRAMES_SQL})", name="timeframe_valid"),
)


class PaperTrade(TimestampMixin, Base):
    """Virtual trade: filled at the open after a signal, never sent to any exchange."""

    __tablename__ = "paper_trades"
    __table_args__ = (
        CheckConstraint("source IN ('opportunity', 'shadow')", name="source_valid"),
        CheckConstraint("status IN ('open', 'closed')", name="status_valid"),
        CheckConstraint(
            "exit_reason IS NULL OR exit_reason IN ('signal', 'invalidation', 'horizon')",
            name="exit_reason_valid",
        ),
        CheckConstraint(
            "(status = 'open' AND exit_time IS NULL AND exit_price IS NULL AND ret_net IS NULL) OR "
            "(status = 'closed' AND exit_time IS NOT NULL AND exit_price IS NOT NULL "
            "AND ret_net IS NOT NULL)",
            name="exit_complete",
        ),
        CheckConstraint("entry_price > 0 AND (exit_price IS NULL OR exit_price > 0)", name="prices_valid"),
        # At most one open paper position per market and rule version.
        Index(
            "uq_paper_trades_open_position",
            "market_id",
            "rule_name",
            "rule_version",
            "source",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_paper_trades_entry_time", "entry_time"),
        Index("ix_paper_trades_opportunity_id", "opportunity_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    market_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False
    )
    asset_symbol: Mapped[str] = mapped_column(Text, nullable=False)
    timeframe: Mapped[str] = mapped_column(Text, nullable=False)
    rule_name: Mapped[str] = mapped_column(Text, nullable=False)
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    params_hash: Mapped[str] = mapped_column(Text, nullable=False)
    cost_model: Mapped[str] = mapped_column(Text, nullable=False)
    entry_signal_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entry_price: Mapped[float] = mapped_column(Double, nullable=False)
    exit_signal_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ret_gross: Mapped[float | None] = mapped_column(Double, nullable=True)
    ret_net: Mapped[float | None] = mapped_column(Double, nullable=True)
    mae: Mapped[float | None] = mapped_column(Double, nullable=True)
    mfe: Mapped[float | None] = mapped_column(Double, nullable=True)
    candles_held: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # Opportunity paper trades (migration 0016; the ``opportunity_id`` FK is from 0018).
    notional_idr: Mapped[Decimal | None] = mapped_column(Numeric(24, 2), nullable=True)
    portfolio_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolio_transactions.id"), nullable=True
    )
    opportunity_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("opportunities.id"), nullable=True
    )
    invalidation_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    shortfall_bps: Mapped[float | None] = mapped_column(Double, nullable=True)


class SignalStat(Base):
    """One test result of a backtest run; the only source for statistics quoted in messages."""

    __tablename__ = "signal_stats"
    __table_args__ = (
        CheckConstraint(
            "split IN ('full', 'in_sample', 'out_of_sample', 'walk_forward')", name="split_valid"
        ),
        CheckConstraint("n >= 0 AND hits >= 0 AND hits <= n", name="counts_valid"),
        Index(
            "ix_signal_stats_name_version_computed_at", "name", "detector_version", text("computed_at DESC")
        ),
        Index("ix_signal_stats_run_id", "run_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    detector_version: Mapped[int] = mapped_column(Integer, nullable=False)
    timeframe: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    params_hash: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_hash: Mapped[str] = mapped_column(Text, nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    split: Mapped[str] = mapped_column(Text, nullable=False)
    fold: Mapped[int | None] = mapped_column(Integer, nullable=True)  # walk-forward fold (migration 0016)
    horizon: Mapped[str] = mapped_column(Text, nullable=False)
    cost_model: Mapped[str] = mapped_column(Text, nullable=False)
    n: Mapped[int] = mapped_column(Integer, nullable=False)
    hits: Mapped[int] = mapped_column(Integer, nullable=False)
    hit_rate: Mapped[float | None] = mapped_column(Double, nullable=True)
    wilson_lo: Mapped[float | None] = mapped_column(Double, nullable=True)
    wilson_hi: Mapped[float | None] = mapped_column(Double, nullable=True)
    mean_net: Mapped[float | None] = mapped_column(Double, nullable=True)
    median_net: Mapped[float | None] = mapped_column(Double, nullable=True)
    mae_mean: Mapped[float | None] = mapped_column(Double, nullable=True)
    mfe_mean: Mapped[float | None] = mapped_column(Double, nullable=True)
    profit_factor: Mapped[float | None] = mapped_column(Double, nullable=True)
    baseline_hit_rate: Mapped[float | None] = mapped_column(Double, nullable=True)
    baseline_mean_net: Mapped[float | None] = mapped_column(Double, nullable=True)
    p_value: Mapped[float | None] = mapped_column(Double, nullable=True)
    bh_q: Mapped[float | None] = mapped_column(Double, nullable=True)
    passes_claim_rule: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    code_version: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

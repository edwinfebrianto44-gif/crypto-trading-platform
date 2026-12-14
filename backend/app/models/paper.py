"""Paper trading validation (migration 0012, docs/paper-trading/BLUEPRINT.md §12). Virtual money only.

Decisions, fills, equity marks, universe sources and events are append-only: the application role has no
UPDATE or DELETE on them (migration 0012). Cash and holdings are always rebuilt from ``paper_fills``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

IDR = Numeric(24, 2)
PRICE = Numeric(30, 10)
QUANTITY = Numeric(38, 18)
RATE = Numeric(20, 6)

RUN_KINDS = ("forward", "backtest")
RUN_STATUSES = ("draft", "frozen", "running", "closed", "aborted")
EVENT_KINDS = (
    "created",
    "selection",
    "frozen",
    "started",
    "closed",
    "aborted",
    "code_accepted",
    "config_change",
    "strategy_change",
    "incident",
    "fill_cancelled",
    "daily_check",
    "note",
)
ACTIONS = ("hold", "enter", "exit", "skip")


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()"))


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PaperRun(Base):
    """One validation run: a forward test (T0 to T0 + 30 days) or a labelled backtest."""

    __tablename__ = "paper_runs"
    __table_args__ = (
        CheckConstraint("kind IN ('forward', 'backtest')", name="kind_valid"),
        CheckConstraint("status IN ('draft', 'frozen', 'running', 'closed', 'aborted')", name="status_valid"),
        CheckConstraint("capital_idr > 0", name="capital_positive"),
        CheckConstraint("t_end > t0", name="period_valid"),
        CheckConstraint(
            "status IN ('draft', 'aborted') OR "
            "(config_sha256 IS NOT NULL AND code_sha256 IS NOT NULL AND assets IS NOT NULL)",
            name="frozen_complete",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    capital_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    t0: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    t_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    assets: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    config_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    code_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created()
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class PaperEvent(Base):
    """Audit trail of the run: freeze, start, documented changes, incidents, daily checks, closing."""

    __tablename__ = "paper_events"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('created', 'selection', 'frozen', 'started', 'closed', 'aborted', 'code_accepted', "
            "'config_change', 'strategy_change', 'incident', 'fill_cancelled', 'daily_check', 'note')",
            name="kind_valid",
        ),
        Index("ix_paper_events_run_id_at", "run_id", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    approved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created()


class PaperUniverseSource(Base):
    """One raw response used by the asset selection, kept byte for byte with its SHA-256."""

    __tablename__ = "paper_universe_sources"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created()


class PaperAccount(Base):
    """The strategy account (``utama``) and the benchmarks. ``sleeves`` maps asset to its starting cash."""

    __tablename__ = "paper_accounts"
    __table_args__ = (
        CheckConstraint("kind IN ('strategy', 'benchmark')", name="kind_valid"),
        CheckConstraint("initial_cash_idr > 0", name="initial_cash_positive"),
        UniqueConstraint("run_id", "code", name="uq_paper_accounts_run_id_code"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    strategy: Mapped[str | None] = mapped_column(Text, nullable=True)
    initial_cash_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    sleeves: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    created_at: Mapped[datetime] = _created()


class PaperDecision(Base):
    """One decision per account, asset and decision time, including HOLD and SKIP."""

    __tablename__ = "paper_decisions"
    __table_args__ = (
        CheckConstraint("action IN ('hold', 'enter', 'exit', 'skip')", name="action_valid"),
        CheckConstraint("data_cutoff IS NULL OR data_cutoff <= decision_time", name="no_look_ahead"),
        CheckConstraint("(action IN ('enter', 'exit')) = (fill_due_at IS NOT NULL)", name="fill_due_set"),
        CheckConstraint("fill_due_at IS NULL OR fill_due_at > decision_time", name="fill_after_decision"),
        CheckConstraint("processed_at >= decision_time", name="processed_after_decision"),
        UniqueConstraint(
            "account_id", "asset", "decision_time", name="uq_paper_decisions_account_id_asset_decision_time"
        ),
        Index("ix_paper_decisions_run_id_decision_time", "run_id", "decision_time"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_accounts.id"), nullable=False)
    asset: Mapped[str] = mapped_column(Text, nullable=False)
    decision_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    late_s: Mapped[float] = mapped_column(Float, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=sql_text("'{}'::text[]"), nullable=False
    )
    checks: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    features: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    data_cutoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    inputs_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    code_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    strategy: Mapped[str] = mapped_column(Text, nullable=False)
    fill_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()


class PaperFill(Base):
    """A simulated fill at the open of one minute: Binance USDT price x USDT/IDR, fee, tax and slippage."""

    __tablename__ = "paper_fills"
    __table_args__ = (
        CheckConstraint("side IN ('buy', 'sell')", name="side_valid"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "gross_idr >= 0 AND fee_idr >= 0 AND tax_idr >= 0 AND slippage_idr >= 0 AND cash_idr >= 0",
            name="amounts_not_negative",
        ),
        CheckConstraint("cash_before_idr >= 0 AND cash_after_idr >= 0", name="cash_not_negative"),
        CheckConstraint("mid_price_idr > 0 AND fill_price_idr > 0 AND usdt_idr > 0", name="prices_positive"),
        UniqueConstraint("decision_id", name="uq_paper_fills_decision_id"),
        Index("ix_paper_fills_account_id_fill_time", "account_id", "fill_time"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_accounts.id"), nullable=False)
    decision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_decisions.id"), nullable=False)
    asset: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    fill_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    price_usdt: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    usdt_idr: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    mid_price_idr: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    fill_price_idr: Mapped[Decimal] = mapped_column(PRICE, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(QUANTITY, nullable=False)
    gross_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    fee_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    tax_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    slippage_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    cash_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    cash_before_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    cash_after_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    idx_price_idr: Mapped[Decimal | None] = mapped_column(PRICE, nullable=True)
    created_at: Mapped[datetime] = _created()


class PaperEquity(Base):
    """Hourly mark of one account: cash, market value and liquidation value (after exit costs)."""

    __tablename__ = "paper_equity"
    __table_args__ = (
        CheckConstraint(
            "cash_idr >= 0 AND market_value_idr >= 0 AND liquidation_value_idr >= 0", name="values_valid"
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_accounts.id"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_runs.id"), nullable=False)
    cash_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    market_value_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    liquidation_value_idr: Mapped[Decimal] = mapped_column(IDR, nullable=False)
    positions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb"), nullable=False
    )
    created_at: Mapped[datetime] = _created()

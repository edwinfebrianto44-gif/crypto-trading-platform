"""
Order model — order lifecycle tracking with state machine.

Orders go through: PENDING → QUEUED → PROCESSING → SUBMITTED → FILLED
Each execution attempt is logged in OrderExecution for audit.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class Order(BaseModel):
    __tablename__ = "orders"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    signal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("trading_signals.id", ondelete="SET NULL"),
        nullable=True,
    )
    exchange_order_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True, index=True,
    )
    symbol: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    side: Mapped[str] = mapped_column(
        String(10), nullable=False  # BUY, SELL
    )
    order_type: Mapped[str] = mapped_column(
        String(20), nullable=False  # MARKET, LIMIT
    )
    market_type: Mapped[str] = mapped_column(
        String(20), nullable=False  # SPOT, FUTURES
    )
    position_side: Mapped[str | None] = mapped_column(
        String(10), nullable=True  # LONG, SHORT (futures only)
    )
    quantity: Mapped[str] = mapped_column(
        String(30), nullable=False,
        comment="Order quantity as string for Decimal precision",
    )
    price: Mapped[str | None] = mapped_column(
        String(30), nullable=True,
        comment="Limit price — null for market orders",
    )
    filled_quantity: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False,
    )
    average_fill_price: Mapped[str | None] = mapped_column(
        String(30), nullable=True,
    )
    commission: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(20), default="PENDING", nullable=False, index=True,
        comment="Order state machine: PENDING → QUEUED → PROCESSING → SUBMITTED → FILLED",
    )
    trading_mode: Mapped[str] = mapped_column(
        String(10), default="PAPER", nullable=False  # REAL, PAPER
    )
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    exchange_response: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    filled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="orders")
    strategy: Mapped["Strategy | None"] = relationship(back_populates="orders")
    signal: Mapped["TradingSignal | None"] = relationship(back_populates="order")
    executions: Mapped[list["OrderExecution"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    trades: Mapped[list["Trade"]] = relationship(back_populates="order")


class OrderExecution(BaseModel):
    __tablename__ = "order_executions"

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_type: Mapped[str] = mapped_column(
        String(20), nullable=False  # SUBMIT, CANCEL, RETRY, STATUS_CHECK
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False  # SUCCESS, FAILED
    )
    attempt_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    request_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    response_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    # Relationships
    order: Mapped["Order"] = relationship(back_populates="executions")

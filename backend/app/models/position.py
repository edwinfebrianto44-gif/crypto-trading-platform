"""
Position and Trade models — tracking open/closed positions and trade fills.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class Position(BaseModel):
    __tablename__ = "positions"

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
    symbol: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    side: Mapped[str] = mapped_column(
        String(10), nullable=False  # LONG, SHORT
    )
    market_type: Mapped[str] = mapped_column(
        String(20), nullable=False  # SPOT, FUTURES
    )
    entry_price: Mapped[str] = mapped_column(String(30), nullable=False)
    current_price: Mapped[str] = mapped_column(String(30), default="0", nullable=False)
    quantity: Mapped[str] = mapped_column(String(30), nullable=False)
    unrealized_pnl: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False
    )
    realized_pnl: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False
    )
    margin_used: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False
    )
    leverage: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="OPEN", nullable=False, index=True
        # OPEN, CLOSED, LIQUIDATED
    )
    trading_mode: Mapped[str] = mapped_column(
        String(10), default="PAPER", nullable=False
    )
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="positions")
    strategy: Mapped["Strategy | None"] = relationship(back_populates="positions")
    trades: Mapped[list["Trade"]] = relationship(back_populates="position")


class Trade(BaseModel):
    __tablename__ = "trades"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    position_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("positions.id", ondelete="SET NULL"),
        nullable=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
    )
    symbol: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(10), nullable=False)
    price: Mapped[str] = mapped_column(String(30), nullable=False)
    quantity: Mapped[str] = mapped_column(String(30), nullable=False)
    commission: Mapped[str] = mapped_column(String(30), default="0", nullable=False)
    realized_pnl: Mapped[str] = mapped_column(String(30), default="0", nullable=False)
    trading_mode: Mapped[str] = mapped_column(
        String(10), default="PAPER", nullable=False
    )
    traded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    # Relationships
    position: Mapped["Position | None"] = relationship(back_populates="trades")
    order: Mapped["Order | None"] = relationship(back_populates="trades")

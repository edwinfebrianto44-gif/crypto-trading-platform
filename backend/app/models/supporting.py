"""
Supporting models — Risk Settings, Paper Account, Audit Log, Subscription, Payment.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class RiskSetting(BaseModel):
    __tablename__ = "risk_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=True,
    )
    position_sizing_type: Mapped[str] = mapped_column(
        String(20), default="FIXED", nullable=False
        # FIXED, PERCENTAGE, RISK_BASED
    )
    max_position_size: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False
    )
    max_daily_loss: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False
    )
    max_drawdown_percent: Mapped[str] = mapped_column(
        String(20), default="0", nullable=False
    )
    max_open_positions: Mapped[int] = mapped_column(
        Integer, default=5, nullable=False
    )
    risk_per_trade_percent: Mapped[str] = mapped_column(
        String(20), default="2", nullable=False
    )
    parameters: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Relationships
    user: Mapped["User"] = relationship(back_populates="risk_settings")
    strategy: Mapped["Strategy | None"] = relationship(back_populates="risk_settings")


class PaperAccount(BaseModel):
    __tablename__ = "paper_accounts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    initial_balance: Mapped[str] = mapped_column(
        String(30), default="10000", nullable=False
    )
    current_balance: Mapped[str] = mapped_column(
        String(30), default="10000", nullable=False
    )
    total_pnl: Mapped[str] = mapped_column(
        String(30), default="0", nullable=False
    )
    total_trades: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    win_rate: Mapped[str] = mapped_column(
        String(10), default="0", nullable=False
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="paper_accounts")


class AuditLog(BaseModel):
    __tablename__ = "audit_logs"

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True,
    )
    entity_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    old_values: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    new_values: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(
        "metadata", JSONB, nullable=True
    )

    # Relationships
    user: Mapped["User | None"] = relationship(back_populates="audit_logs")


class Subscription(BaseModel):
    __tablename__ = "subscriptions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan: Mapped[str] = mapped_column(
        String(20), default="FREE", nullable=False  # FREE, PRO, ENTERPRISE
    )
    status: Mapped[str] = mapped_column(
        String(20), default="ACTIVE", nullable=False  # ACTIVE, CANCELLED, EXPIRED
    )
    max_strategies: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    max_orders_per_day: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    paper_trading_enabled: Mapped[bool] = mapped_column(default=True, nullable=False)
    futures_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="subscriptions")
    payments: Mapped[list["Payment"]] = relationship(
        back_populates="subscription", cascade="all, delete-orphan"
    )


class Payment(BaseModel):
    __tablename__ = "payments"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("subscriptions.id", ondelete="CASCADE"),
        nullable=False,
    )
    amount: Mapped[str] = mapped_column(String(30), nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="USD", nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="PENDING", nullable=False
        # PENDING, COMPLETED, FAILED, REFUNDED
    )
    payment_method: Mapped[str | None] = mapped_column(String(50), nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    subscription: Mapped["Subscription"] = relationship(back_populates="payments")

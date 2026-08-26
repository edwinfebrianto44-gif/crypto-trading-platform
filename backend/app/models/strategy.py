"""
Strategy model — trading strategy configuration.

Each strategy defines market, symbol, leverage, margin type,
order parameters, and links to risk rules and webhook processing.
"""

import uuid

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel, SoftDeleteMixin


class Strategy(BaseModel, SoftDeleteMixin):
    __tablename__ = "strategies"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("exchange_credentials.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    exchange: Mapped[str] = mapped_column(
        String(50), default="BINANCE", nullable=False
    )
    market_type: Mapped[str] = mapped_column(
        String(20), nullable=False  # SPOT, FUTURES
    )
    symbol: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    leverage: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    margin_type: Mapped[str | None] = mapped_column(
        String(20), nullable=True  # ISOLATED, CROSS
    )
    order_type: Mapped[str] = mapped_column(
        String(20), default="MARKET", nullable=False  # MARKET, LIMIT
    )
    position_side: Mapped[str] = mapped_column(
        String(10), default="LONG", nullable=False  # LONG, SHORT
    )
    trading_mode: Mapped[str] = mapped_column(
        String(10), default="PAPER", nullable=False  # REAL, PAPER
    )
    status: Mapped[str] = mapped_column(
        String(20), default="DRAFT", nullable=False, index=True
        # DRAFT, ACTIVE, PAUSED, ARCHIVED
    )
    webhook_secret: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    metadata_json: Mapped[dict | None] = mapped_column(
        "metadata", JSONB, nullable=True
    )

    # Relationships
    user: Mapped["User"] = relationship(back_populates="strategies")
    credential: Mapped["ExchangeCredential | None"] = relationship(
        back_populates="strategies"
    )
    rules: Mapped[list["StrategyRule"]] = relationship(
        back_populates="strategy", cascade="all, delete-orphan"
    )
    webhook_events: Mapped[list["WebhookEvent"]] = relationship(
        back_populates="strategy"
    )
    signals: Mapped[list["TradingSignal"]] = relationship(
        back_populates="strategy"
    )
    orders: Mapped[list["Order"]] = relationship(
        back_populates="strategy"
    )
    positions: Mapped[list["Position"]] = relationship(
        back_populates="strategy"
    )
    risk_settings: Mapped[list["RiskSetting"]] = relationship(
        back_populates="strategy"
    )


class StrategyRule(BaseModel):
    __tablename__ = "strategy_rules"

    strategy_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rule_type: Mapped[str] = mapped_column(
        String(20), nullable=False  # ENTRY, TAKE_PROFIT, STOP_LOSS
    )
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    target_price: Mapped[str | None] = mapped_column(
        String(30), nullable=True  # Stored as string for Decimal precision
    )
    percentage: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )
    quantity_percent: Mapped[str | None] = mapped_column(
        String(20), nullable=True  # Partial close percentage
    )
    parameters: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)

    # Relationships
    strategy: Mapped["Strategy"] = relationship(back_populates="rules")

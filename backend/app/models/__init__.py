"""
Models package — import all models for Alembic auto-discovery.

All models must be imported here so SQLAlchemy's metadata
can discover them during migration generation.
"""

from app.models.base import Base, BaseModel, SoftDeleteMixin, TimestampMixin
from app.models.exchange_credential import ExchangeCredential
from app.models.order import Order, OrderExecution
from app.models.position import Position, Trade
from app.models.strategy import Strategy, StrategyRule
from app.models.supporting import (
    AuditLog,
    PaperAccount,
    Payment,
    RiskSetting,
    Subscription,
)
from app.models.user import User, UserSession
from app.models.webhook_event import TradingSignal, WebhookEvent

__all__ = [
    "Base",
    "BaseModel",
    "TimestampMixin",
    "SoftDeleteMixin",
    "User",
    "UserSession",
    "ExchangeCredential",
    "Strategy",
    "StrategyRule",
    "WebhookEvent",
    "TradingSignal",
    "Order",
    "OrderExecution",
    "Position",
    "Trade",
    "RiskSetting",
    "PaperAccount",
    "AuditLog",
    "Subscription",
    "Payment",
]

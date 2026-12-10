"""Database models. Import everything here so Alembic and tests see the complete metadata."""

from app.models.alerts import Alert
from app.models.base import Base
from app.models.market import candles, orderbook_snapshots, price_checks
from app.models.notifications import Notification
from app.models.reference import Asset, Market, WatchlistItem
from app.models.signals import PaperTrade, SignalStat, ta_signals
from app.models.system import JobRun, system_events
from app.models.telegram import BotState, TelegramUpdate

__all__ = [
    "Alert",
    "Asset",
    "Base",
    "BotState",
    "JobRun",
    "Market",
    "Notification",
    "PaperTrade",
    "SignalStat",
    "TelegramUpdate",
    "WatchlistItem",
    "candles",
    "orderbook_snapshots",
    "price_checks",
    "system_events",
    "ta_signals",
]

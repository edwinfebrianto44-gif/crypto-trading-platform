"""Database models. Import everything here so Alembic and tests see the complete metadata."""

from app.models.alerts import Alert
from app.models.base import Base
from app.models.market import candles, orderbook_snapshots, price_checks
from app.models.notifications import Notification
from app.models.reference import Asset, Market, WatchlistItem
from app.models.system import JobRun, system_events

__all__ = [
    "Alert",
    "Asset",
    "Base",
    "JobRun",
    "Market",
    "Notification",
    "WatchlistItem",
    "candles",
    "orderbook_snapshots",
    "price_checks",
    "system_events",
]

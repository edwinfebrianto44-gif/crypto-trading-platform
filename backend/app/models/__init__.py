"""Database models. Import everything here so Alembic and tests see the complete metadata."""

from app.models.alerts import Alert
from app.models.base import Base
from app.models.intel import FearGreedDaily, NewsItem, NewsSource, community_metrics
from app.models.llm import llm_calls
from app.models.market import candles, orderbook_snapshots, price_checks
from app.models.notifications import Notification
from app.models.observations import PaperObservation
from app.models.opportunity import Opportunity
from app.models.paper import (
    PaperAccount,
    PaperDecision,
    PaperEquity,
    PaperEvent,
    PaperFill,
    PaperRun,
    PaperUniverseSource,
)
from app.models.portfolio import (
    PendingAction,
    Portfolio,
    PortfolioNote,
    PortfolioPosition,
    PortfolioTransaction,
)
from app.models.reference import Asset, Market, WatchlistItem
from app.models.risk import PortfolioAlert
from app.models.signals import PaperTrade, SignalStat, signal_outcomes, ta_signals
from app.models.system import JobRun, system_events
from app.models.telegram import BotState, TelegramUpdate
from app.models.universe import UniverseSnapshot
from app.models.valuation import FxRate, PortfolioPrice, PortfolioSnapshot

__all__ = [
    "Alert",
    "Asset",
    "Base",
    "BotState",
    "FearGreedDaily",
    "FxRate",
    "JobRun",
    "Market",
    "NewsItem",
    "NewsSource",
    "Notification",
    "Opportunity",
    "PaperAccount",
    "PaperDecision",
    "PaperEquity",
    "PaperEvent",
    "PaperFill",
    "PaperObservation",
    "PaperRun",
    "PaperTrade",
    "PaperUniverseSource",
    "PendingAction",
    "Portfolio",
    "PortfolioAlert",
    "PortfolioNote",
    "PortfolioPosition",
    "PortfolioPrice",
    "PortfolioSnapshot",
    "PortfolioTransaction",
    "SignalStat",
    "TelegramUpdate",
    "UniverseSnapshot",
    "WatchlistItem",
    "candles",
    "community_metrics",
    "llm_calls",
    "orderbook_snapshots",
    "price_checks",
    "signal_outcomes",
    "system_events",
    "ta_signals",
]

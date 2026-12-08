"""Market data persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.models import Asset, Market, WatchlistItem
from app.models.market import candles, orderbook_snapshots

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.market.candles import Candle
    from app.market.orderbook import BookMetrics
    from app.market.timeframes import Timeframe

_BATCH = 1000


@dataclass(frozen=True, slots=True)
class MarketRef:
    market_id: int
    asset: str
    exchange_symbol: str


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    market_id: int
    ts: datetime
    source: str  # "ws" or "rest"
    last_update_id: int
    metrics: BookMetrics


def ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def dt_to_ms(moment: datetime) -> int:
    return round(moment.timestamp() * 1000)


async def active_markets(session: AsyncSession, exchange: str) -> list[MarketRef]:
    """Active markets of active, watched assets on one exchange."""
    rows = (
        await session.execute(
            select(Market.id, Asset.symbol, Market.exchange_symbol)
            .join(Asset, Asset.id == Market.asset_id)
            .join(WatchlistItem, WatchlistItem.asset_id == Asset.id)
            .where(
                Market.exchange == exchange,
                Market.is_active.is_(True),
                Asset.is_active.is_(True),
                WatchlistItem.is_active.is_(True),
            )
            .order_by(Asset.id)
        )
    ).all()
    return [MarketRef(market_id=r.id, asset=r.symbol, exchange_symbol=r.exchange_symbol) for r in rows]


async def upsert_candles(
    session: AsyncSession, market_id: int, items: Sequence[Candle], *, source: str
) -> int:
    """Insert or replace candles (a later value for the same open time wins). Returns rows written."""
    written = 0
    for start in range(0, len(items), _BATCH):
        batch = items[start : start + _BATCH]
        stmt = insert(candles).values(
            [
                {
                    "market_id": market_id,
                    "timeframe": c.timeframe.value,
                    "open_time": ms_to_dt(c.open_time),
                    "close_time": ms_to_dt(c.close_time),
                    "open": c.open,
                    "high": c.high,
                    "low": c.low,
                    "close": c.close,
                    "volume": c.volume,
                    "quote_volume": c.quote_volume,
                    "trades": c.trades,
                    "taker_buy_base": c.taker_buy_base,
                    "taker_buy_quote": c.taker_buy_quote,
                    "source": source,
                }
                for c in batch
            ]
        )
        excluded = stmt.excluded
        stmt = stmt.on_conflict_do_update(
            index_elements=["market_id", "timeframe", "open_time"],
            set_={
                name: getattr(excluded, name)
                for name in (
                    "close_time",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "quote_volume",
                    "trades",
                    "taker_buy_base",
                    "taker_buy_quote",
                    "source",
                )
            }
            | {"ingested_at": func.now()},
        )
        await session.execute(stmt)
        written += len(batch)
    return written


async def latest_open_time(session: AsyncSession, market_id: int, timeframe: Timeframe) -> int | None:
    value = (
        await session.execute(
            select(func.max(candles.c.open_time)).where(
                candles.c.market_id == market_id, candles.c.timeframe == timeframe.value
            )
        )
    ).scalar_one()
    return dt_to_ms(value) if value is not None else None


async def candle_open_times(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, start_ms: int, end_ms: int
) -> list[int]:
    rows = (
        await session.execute(
            select(candles.c.open_time)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time >= ms_to_dt(start_ms),
                candles.c.open_time <= ms_to_dt(end_ms),
            )
            .order_by(candles.c.open_time)
        )
    ).scalars()
    return [dt_to_ms(value) for value in rows]


async def insert_book_snapshots(session: AsyncSession, snapshots: Sequence[BookSnapshot]) -> int:
    """Store order book samples; a sample already stored for the same market, source and time is kept."""
    if not snapshots:
        return 0
    stmt = (
        insert(orderbook_snapshots)
        .values(
            [
                {
                    "market_id": s.market_id,
                    "ts": s.ts,
                    "source": s.source,
                    "last_update_id": s.last_update_id,
                    "best_bid": s.metrics.best_bid,
                    "best_ask": s.metrics.best_ask,
                    "best_bid_qty": s.metrics.best_bid_qty,
                    "best_ask_qty": s.metrics.best_ask_qty,
                    "mid": s.metrics.mid,
                    "spread_bps": s.metrics.spread_bps,
                    "bid_levels": s.metrics.bid_levels,
                    "ask_levels": s.metrics.ask_levels,
                    "bid_notional": s.metrics.bid_notional,
                    "ask_notional": s.metrics.ask_notional,
                    "bid_reach_pct": s.metrics.bid_reach_pct,
                    "ask_reach_pct": s.metrics.ask_reach_pct,
                    "bid_depth_1pct": s.metrics.bid_depth_1pct,
                    "ask_depth_1pct": s.metrics.ask_depth_1pct,
                    "bid_depth_2pct": s.metrics.bid_depth_2pct,
                    "ask_depth_2pct": s.metrics.ask_depth_2pct,
                }
                for s in snapshots
            ]
        )
        .on_conflict_do_nothing(index_elements=["market_id", "source", "ts"])
    )
    result = await session.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)

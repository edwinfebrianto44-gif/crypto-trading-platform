"""Market data persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.models import Asset, Market, WatchlistItem
from app.models.market import candles, orderbook_snapshots, price_checks

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.market.candles import Candle
    from app.market.crosscheck import PriceCheck
    from app.market.orderbook import BookMetrics
    from app.market.timeframes import Timeframe

_BATCH = 1000

# Binance USDT/IDR, the exchange rate behind simulated IDR prices (docs/paper-trading/BLUEPRINT.md section 5).
# It is not on the watchlist, so nothing that works on watched markets sees it.
FX_EXCHANGE = "binance"
FX_SYMBOL = "USDTIDR"
_FX_BASE = "USDT"
_FX_QUOTE = "IDR"
_FX_ASSET_NAME = "Tether"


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


async def ensure_fx_market(session: AsyncSession) -> MarketRef:
    """Create the USDT/IDR market if needed and return it, in the caller's transaction.

    No watchlist entry is created, so ``active_markets`` (analysis, news, signals, streams, price checks)
    never returns this market. The market row belongs to this function: every call resets it to base USDT,
    quote IDR, not primary, active (the feed is switched with ``INGEST_FX_ENABLED``, not with ``is_active``).
    An existing USDT asset is left as it is. A new one gets no CoinGecko ID, because ``coingecko_ids`` reads
    every asset, watched or not.
    """
    await session.execute(
        insert(Asset)
        .values(symbol=_FX_BASE, name=_FX_ASSET_NAME)
        .on_conflict_do_nothing(index_elements=[Asset.symbol])
    )
    asset_id = (await session.execute(select(Asset.id).where(Asset.symbol == _FX_BASE))).scalar_one()
    stmt = (
        insert(Market)
        .values(
            asset_id=asset_id,
            exchange=FX_EXCHANGE,
            exchange_symbol=FX_SYMBOL,
            base=_FX_BASE,
            quote=_FX_QUOTE,
            is_primary=False,
            is_active=True,
        )
        .on_conflict_do_update(
            index_elements=[Market.exchange, Market.exchange_symbol],
            set_={
                "asset_id": asset_id,
                "base": _FX_BASE,
                "quote": _FX_QUOTE,
                "is_primary": False,
                "is_active": True,
                "updated_at": func.now(),
            },
        )
        .returning(Market.id)
    )
    market_id = (await session.execute(stmt)).scalar_one()
    return MarketRef(market_id=market_id, asset=_FX_BASE, exchange_symbol=FX_SYMBOL)


async def fx_market(session: AsyncSession) -> MarketRef | None:
    """The USDT/IDR market, or None before the ingestor has created it. Read only."""
    row = (
        await session.execute(
            select(Market.id, Asset.symbol, Market.exchange_symbol)
            .join(Asset, Asset.id == Market.asset_id)
            .where(Market.exchange == FX_EXCHANGE, Market.exchange_symbol == FX_SYMBOL)
        )
    ).one_or_none()
    if row is None:
        return None
    return MarketRef(market_id=row.id, asset=row.symbol, exchange_symbol=row.exchange_symbol)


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


async def coingecko_ids(session: AsyncSession) -> dict[str, str]:
    """CoinGecko ID per asset symbol, for assets that have one."""
    rows = (
        await session.execute(select(Asset.symbol, Asset.coingecko_id).where(Asset.coingecko_id.is_not(None)))
    ).all()
    return {r.symbol: r.coingecko_id for r in rows}


async def typical_spread_bps(session: AsyncSession, market_id: int, *, since: datetime) -> float | None:
    """Median spread of the stream order book samples since ``since``."""
    value = (
        await session.execute(
            select(func.percentile_cont(0.5).within_group(orderbook_snapshots.c.spread_bps)).where(
                orderbook_snapshots.c.market_id == market_id,
                orderbook_snapshots.c.source == "ws",
                orderbook_snapshots.c.ts >= since,
            )
        )
    ).scalar_one_or_none()
    return float(value) if value is not None else None


async def insert_price_checks(session: AsyncSession, checks: Sequence[PriceCheck]) -> int:
    if not checks:
        return 0
    stmt = (
        insert(price_checks)
        .values(
            [
                {
                    "market_id": c.market_id,
                    "ts": c.ts,
                    "source": c.source,
                    "price": c.price,
                    "reference_price": c.reference_price,
                    "deviation_bps": c.deviation_bps,
                    "threshold_bps": c.threshold_bps,
                    "divergent": c.divergent,
                }
                for c in checks
            ]
        )
        .on_conflict_do_nothing(index_elements=["market_id", "source", "ts"])
    )
    result = await session.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)


async def latest_price_checks(
    session: AsyncSession, market_id: int, *, since: dict[str, datetime]
) -> dict[str, dict[str, float | bool | str]]:
    """Newest check per source that is younger than that source's limit in ``since``."""
    found: dict[str, dict[str, float | bool | str]] = {}
    for source, after in since.items():
        row = (
            await session.execute(
                select(
                    price_checks.c.ts,
                    price_checks.c.deviation_bps,
                    price_checks.c.threshold_bps,
                    price_checks.c.divergent,
                )
                .where(
                    price_checks.c.market_id == market_id,
                    price_checks.c.source == source,
                    price_checks.c.ts >= after,
                )
                .order_by(price_checks.c.ts.desc())
                .limit(1)
            )
        ).one_or_none()
        if row is not None:
            found[source] = {
                "ts": row.ts.isoformat(),
                "deviation_bps": row.deviation_bps,
                "threshold_bps": row.threshold_bps,
                "divergent": row.divergent,
            }
    return found

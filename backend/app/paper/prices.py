"""Point-in-time prices for simulated fills and hourly marks (docs/paper-trading/BLUEPRINT.md §5).

Only candles stored in the database are used; nothing is interpolated or guessed. A fill uses the opens of
one exact minute; a mark uses the closes of the last minute before the mark time, or an older minute within
``max_age`` when that one is missing. Indodax (IDX) prices are kept for comparison only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.market.timeframes import Timeframe
from app.models import Asset, Market
from app.models.market import candles

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

MINUTE = timedelta(minutes=1)
QUANTUM_PRICE = Decimal("1e-10")
_CONTEXT = Context(prec=60, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True, slots=True)
class MarketIds:
    asset: str
    usdt: int  # Binance <ASSET>USDT
    idr: int | None  # Indodax <ASSET>IDR, comparison only


@dataclass(frozen=True, slots=True)
class Quote:
    asset: str
    minute: datetime  # open time of the 1m candles used
    price_usdt: Decimal
    usdt_idr: Decimal
    mid_idr: Decimal  # price_usdt x usdt_idr, to 1e-10
    idx_idr: Decimal | None
    fx_minute: datetime  # open time of the USDTIDR candle used (older than ``minute`` only for marks)


def to_decimal(value: float) -> Decimal:
    """Exact and reproducible: the shortest repr of the stored double."""
    return Decimal(repr(float(value)))


def mid_price(price_usdt: Decimal, usdt_idr: Decimal) -> Decimal:
    return _CONTEXT.multiply(price_usdt, usdt_idr).quantize(QUANTUM_PRICE, context=_CONTEXT)


async def market_ids(session: AsyncSession, assets: tuple[str, ...] | list[str]) -> dict[str, MarketIds]:
    """Binance USDT and Indodax IDR markets per asset; an asset without a Binance USDT market is left out."""
    rows = (
        await session.execute(
            select(Asset.symbol, Market.id, Market.exchange, Market.exchange_symbol)
            .join(Asset, Asset.id == Market.asset_id)
            .where(Asset.symbol.in_(list(assets)), Market.is_active.is_(True))
        )
    ).all()
    usdt: dict[str, int] = {}
    idr: dict[str, int] = {}
    for row in rows:
        if row.exchange == "binance" and row.exchange_symbol == f"{row.symbol}USDT":
            usdt[row.symbol] = row.id
        elif row.exchange == "indodax" and row.exchange_symbol == f"{row.symbol}IDR":
            idr[row.symbol] = row.id
    return {a: MarketIds(a, usdt[a], idr.get(a)) for a in assets if a in usdt}


async def _minute(session: AsyncSession, market_id: int, minute: datetime) -> tuple[float, float] | None:
    row = (
        await session.execute(
            select(candles.c.open, candles.c.close).where(
                candles.c.market_id == market_id,
                candles.c.timeframe == Timeframe.M1.value,
                candles.c.open_time == minute,
            )
        )
    ).first()
    return None if row is None else (float(row.open), float(row.close))


async def _latest_minute(
    session: AsyncSession, market_id: int, *, last: datetime, oldest: datetime
) -> tuple[datetime, float] | None:
    """(open time, close) of the newest 1m candle with ``oldest <= open_time <= last``."""
    row = (
        await session.execute(
            select(candles.c.open_time, candles.c.close)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == Timeframe.M1.value,
                candles.c.open_time <= last,
                candles.c.open_time >= oldest,
            )
            .order_by(candles.c.open_time.desc())
            .limit(1)
        )
    ).first()
    return None if row is None else (row.open_time, float(row.close))


async def fill_quote(
    session: AsyncSession, ids: MarketIds, fx_market_id: int, minute: datetime
) -> Quote | None:
    """Opens of the minute starting at ``minute``; None until both candles are stored."""
    asset = await _minute(session, ids.usdt, minute)
    fx = await _minute(session, fx_market_id, minute)
    if asset is None or fx is None:
        return None
    idx = await _minute(session, ids.idr, minute) if ids.idr is not None else None
    price, rate = to_decimal(asset[0]), to_decimal(fx[0])
    return Quote(
        asset=ids.asset,
        minute=minute,
        price_usdt=price,
        usdt_idr=rate,
        mid_idr=mid_price(price, rate),
        idx_idr=None if idx is None else to_decimal(idx[0]),
        fx_minute=minute,
    )


async def mark_quote(
    session: AsyncSession, ids: MarketIds, fx_market_id: int, at: datetime, *, max_age: timedelta
) -> Quote | None:
    """Closes of the last minute before ``at`` (or an older minute within ``max_age``)."""
    last = at - MINUTE
    found = await _latest_minute(session, ids.usdt, last=last, oldest=last - max_age)
    if found is None:
        return None
    minute, close = found
    fx = await _minute(session, fx_market_id, minute)
    fx_minute = minute
    if fx is None:
        older = await _latest_minute(session, fx_market_id, last=minute, oldest=last - max_age)
        if older is None:
            return None
        fx_minute, rate = older[0], to_decimal(older[1])
    else:
        rate = to_decimal(fx[1])
    idx = await _minute(session, ids.idr, minute) if ids.idr is not None else None
    price = to_decimal(close)
    return Quote(
        asset=ids.asset,
        minute=minute,
        price_usdt=price,
        usdt_idr=rate,
        mid_idr=mid_price(price, rate),
        idx_idr=None if idx is None else to_decimal(idx[1]),
        fx_minute=fx_minute,
    )

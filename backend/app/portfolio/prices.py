"""IDR prices for valuations (docs/PORTFOLIO.md, docs/upgrade/DATA_FLOW.md §6).

Two references per asset, each with the time it was observed at the source:

- ``IDX``: Indodax ``<ASSET>IDR``, close of the newest 1m candle (the ingestor polls Indodax every minute).
- ``BUSD``: Binance ``<ASSET>USDT`` (newest order book mid from the stream, else the newest 1m close) times
  USDT/IDR from Binance ``USDTIDR`` (book ticker mid, fetched when a valuation needs it, at most once a
  minute, and kept in ``fx_rates``).

A price older than ``FRESH_S`` is stale: it is still shown, with its age, but only used as the primary
reference when no fresh one exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

import httpx
import structlog
from sqlalchemy import select, text

from app.models import FxRate

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.clock import Clock

log = structlog.get_logger(__name__)

FRESH_S = 180.0
FX_REUSE_S = 60.0
FX_MAX_AGE = timedelta(hours=6)
USDT_IDR = "USDT/IDR"


@dataclass(frozen=True, slots=True)
class Price:
    ref: str  # "IDX" or "BUSD"
    price_idr: Decimal
    observed_at: datetime
    native_price: Decimal | None = None
    native_quote: str | None = None
    usdt_idr: Decimal | None = None

    def age_s(self, now: datetime) -> float:
        return max(0.0, (now - self.observed_at).total_seconds())

    def stale(self, now: datetime) -> bool:
        return self.age_s(now) > FRESH_S


@dataclass(frozen=True, slots=True)
class Rate:
    rate: Decimal
    observed_at: datetime
    bid: Decimal | None = None
    ask: Decimal | None = None


class RateSource(Protocol):
    async def usdt_idr(self) -> Rate | None: ...


class BinanceUsdtIdr:
    """USDT/IDR mid from Binance's public market data endpoint (no API key)."""

    def __init__(self, http: httpx.AsyncClient, base_url: str, *, clock: Clock) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._clock = clock

    async def usdt_idr(self) -> Rate | None:
        try:
            response = await self._http.get(
                f"{self._base}/api/v3/ticker/bookTicker", params={"symbol": "USDTIDR"}, timeout=5.0
            )
            response.raise_for_status()
            body = response.json()
            bid, ask = Decimal(str(body["bidPrice"])), Decimal(str(body["askPrice"]))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            # ArithmeticError: decimal.InvalidOperation for a non-numeric price.
            log.warning("USDT/IDR not available", error=f"{type(exc).__name__}: {exc}"[:200])
            return None
        if not (bid.is_finite() and ask.is_finite()) or bid <= 0 or ask <= 0:
            log.warning("USDT/IDR not available", error=f"unusable quote bid={bid} ask={ask}"[:200])
            return None
        return Rate(rate=(bid + ask) / 2, observed_at=self._clock.now(), bid=bid, ask=ask)


async def usdt_idr(session: AsyncSession, source: RateSource | None, *, now: datetime) -> Rate | None:
    """Reuse a quote younger than a minute; otherwise fetch one and store it. Falls back to the newest stored
    quote younger than six hours (it is then shown with its age)."""
    newest = (
        await session.execute(
            select(FxRate).where(FxRate.pair == USDT_IDR).order_by(FxRate.observed_at.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if newest is not None and (now - newest.observed_at).total_seconds() < FX_REUSE_S:
        return Rate(newest.rate, newest.observed_at, newest.bid, newest.ask)
    fetched = await source.usdt_idr() if source is not None else None
    if fetched is not None:
        session.add(
            FxRate(
                observed_at=fetched.observed_at,
                pair=USDT_IDR,
                source="binance",
                rate=fetched.rate,
                bid=fetched.bid,
                ask=fetched.ask,
            )
        )
        return fetched
    if newest is not None and now - newest.observed_at <= FX_MAX_AGE:
        return Rate(newest.rate, newest.observed_at, newest.bid, newest.ask)
    return None


_IDX_SQL = text(
    """
    SELECT DISTINCT ON (m.base) m.base AS asset, c.close, c.close_time
      FROM candles c JOIN markets m ON m.id = c.market_id
     WHERE m.exchange = 'indodax' AND m.quote = 'IDR' AND m.base = ANY(:assets)
       AND c.timeframe = '1m' AND c.open_time > :since
     ORDER BY m.base, c.open_time DESC
    """
)
_USDT_CANDLE_SQL = text(
    """
    SELECT DISTINCT ON (m.base) m.base AS asset, c.close AS price, c.close_time AS observed_at
      FROM candles c JOIN markets m ON m.id = c.market_id
     WHERE m.exchange = 'binance' AND m.quote = 'USDT' AND m.base = ANY(:assets)
       AND c.timeframe = '1m' AND c.open_time > :since
     ORDER BY m.base, c.open_time DESC
    """
)
_USDT_BOOK_SQL = text(
    """
    SELECT DISTINCT ON (m.base) m.base AS asset, b.mid AS price, b.ts AS observed_at
      FROM orderbook_snapshots b JOIN markets m ON m.id = b.market_id
     WHERE m.exchange = 'binance' AND m.quote = 'USDT' AND m.base = ANY(:assets) AND b.ts > :since
     ORDER BY m.base, b.ts DESC
    """
)


async def latest_prices(
    session: AsyncSession, assets: list[str], *, now: datetime, rate: Rate | None
) -> dict[str, dict[str, Price]]:
    """{asset: {ref: price}} for the assets that have data in the last day."""
    since = now - timedelta(days=1)
    prices: dict[str, dict[str, Price]] = {asset: {} for asset in assets}
    if not assets:
        return prices
    for row in await session.execute(_IDX_SQL, {"assets": assets, "since": since}):
        prices[row.asset]["IDX"] = Price("IDX", Decimal(str(row.close)), row.close_time)
    usdt: dict[str, tuple[Decimal, datetime]] = {}
    for query in (_USDT_CANDLE_SQL, _USDT_BOOK_SQL):
        for row in await session.execute(query, {"assets": assets, "since": since}):
            current = usdt.get(row.asset)
            if current is None or row.observed_at > current[1]:
                usdt[row.asset] = (Decimal(str(row.price)), row.observed_at)
    if rate is not None:
        for asset, (native, observed) in usdt.items():
            # The value is only as recent as its older input.
            prices[asset]["BUSD"] = Price(
                "BUSD",
                native * rate.rate,
                min(observed, rate.observed_at),
                native_price=native,
                native_quote="USDT",
                usdt_idr=rate.rate,
            )
    return prices

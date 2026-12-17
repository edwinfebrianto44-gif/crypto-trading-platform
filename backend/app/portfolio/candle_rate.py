"""USDT/IDR from stored candles, for services without network access to the rate (SPEC M4: report C).

The ingestor's ``fx_sync`` loop stores Binance ``USDTIDR`` candles. The rate is the close of the newest 1m
candle that closed at or before ``now`` and within ``max_age``; its observation time is the candle's close
time, so the valuation shows the real age. Nothing is written and nothing is fetched.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import text

from app.portfolio.prices import FX_MAX_AGE, Rate
from app.repositories.market import FX_EXCHANGE, FX_SYMBOL

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock

_NEWEST_SQL = text(
    """
    SELECT c.close, c.close_time
      FROM candles c JOIN markets m ON m.id = c.market_id
     WHERE m.exchange = :exchange AND m.exchange_symbol = :symbol AND c.timeframe = '1m'
       AND c.close_time <= :now AND c.close_time > :since
     ORDER BY c.open_time DESC
     LIMIT 1
    """
)


async def candle_usdt_idr(
    session: AsyncSession, *, now: datetime, max_age: timedelta = FX_MAX_AGE
) -> Rate | None:
    """The newest stored USDTIDR 1m close no older than ``max_age``; None without a usable candle."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    row = (
        await session.execute(
            _NEWEST_SQL, {"exchange": FX_EXCHANGE, "symbol": FX_SYMBOL, "now": now, "since": now - max_age}
        )
    ).first()
    if row is None:
        return None
    rate = Decimal(str(row.close))
    if not rate.is_finite() or rate <= 0:
        return None
    return Rate(rate=rate, observed_at=row.close_time)


class CandleUsdtIdr:
    """``RateSource`` backed by the stored USDTIDR candles (no network)."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], clock: Clock, *, max_age: timedelta = FX_MAX_AGE
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._max_age = max_age

    async def usdt_idr(self) -> Rate | None:
        async with self._sessions() as session:
            return await candle_usdt_idr(session, now=self._clock.now(), max_age=self._max_age)

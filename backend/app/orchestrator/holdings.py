"""Held assets for the orchestrator's holding rule: open positions of portfolio ``utama``, cached briefly.

``portfolio_positions`` is the ledger cache (``app.portfolio.ledger.rebuild``); a position is held while its
status is ``open``. The cache keeps one database query per ``NOTIFY_HOLDINGS_CACHE_S`` at most.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlalchemy import select

from app.models.portfolio import Portfolio, PortfolioPosition

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock

HOLDINGS_PORTFOLIO: Final = "utama"


async def open_assets(session: AsyncSession, *, portfolio: str = HOLDINGS_PORTFOLIO) -> frozenset[str]:
    """Asset symbols with an open position in ``portfolio``."""
    rows = await session.execute(
        select(PortfolioPosition.asset_symbol)
        .join(Portfolio, Portfolio.id == PortfolioPosition.portfolio_id)
        .where(Portfolio.code == portfolio, PortfolioPosition.status == "open")
    )
    return frozenset(rows.scalars())


class HoldingsCache:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        *,
        ttl_s: float,
        portfolio: str = HOLDINGS_PORTFOLIO,
    ) -> None:
        if ttl_s < 0:
            raise ValueError("ttl_s must not be negative")
        self._sessions = sessions
        self._clock = clock
        self._ttl_s = ttl_s
        self._portfolio = portfolio
        self._value: frozenset[str] | None = None
        self._loaded_at = 0.0

    async def get(self) -> frozenset[str]:
        now = self._clock.monotonic()
        if self._value is None or now - self._loaded_at >= self._ttl_s:
            async with self._sessions() as session:
                self._value = await open_assets(session, portfolio=self._portfolio)
            self._loaded_at = now
        return self._value

    def invalidate(self) -> None:
        self._value = None

"""One round of the cross-source price check, run by the ingestor every ``crosscheck_interval_s``.

Reference: the mid of the newest Binance order book from the stream (at most ``book_max_age_s`` old; no fresh
book means no check). OKX is asked every round, CoinGecko only when ``coingecko_due`` is true. Results go to
``price_checks``; the data source heartbeats ``src:okx.rest`` and ``src:coingecko`` are refreshed when the
source answered.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Protocol

import structlog

from app.connectors.coingecko.rest import AggregatePrice, CoinGeckoRequestError
from app.connectors.okx.rest import OkxRequestError, Quote
from app.core.resilience.backoff import RetryExhaustedError, TransientError
from app.core.resilience.circuit_breaker import CircuitOpenError
from app.core.resilience.rate_limiter import RateLimitTimeoutError
from app.market.crosscheck import PriceCheck, make_check, split_pair
from app.notifier.health import SOURCE_HEARTBEAT_PREFIX
from app.repositories.market import insert_price_checks, typical_spread_bps

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.market.books import LatestBooks
    from app.repositories.market import MarketRef

log = structlog.get_logger(__name__)

OKX_SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}okx.rest"
COINGECKO_SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}coingecko"
TETHER_ID = "tether"
# An aggregate older than this is not compared (R5): CoinGecko lags up to ~100 s, which reads as a divergence
# when the market moves fast.
COINGECKO_MAX_AGE_S = 60.0
SPREAD_REFRESH_S = 3600.0
SPREAD_LOOKBACK = timedelta(hours=24)
SOURCE_ERRORS = (TransientError, RetryExhaustedError, CircuitOpenError, RateLimitTimeoutError)


class OkxSource(Protocol):
    async def ticker(self, inst_id: str) -> Quote: ...


class CoinGeckoSource(Protocol):
    async def simple_price(self, ids: list[str]) -> dict[str, AggregatePrice]: ...


@dataclass(slots=True)
class PriceChecker:
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    clock: Clock
    okx: OkxSource
    coingecko: CoinGeckoSource
    markets: list[MarketRef]
    books: LatestBooks
    coingecko_ids: dict[str, str]
    # Called for every market in a round, so a slow round keeps the watchdog informed (R13).
    beat: Callable[[], None] = lambda: None
    _spreads: dict[int, tuple[float | None, float]] = field(default_factory=dict)

    async def run_round(self, *, coingecko_due: bool) -> list[PriceCheck]:
        fresh = {b.book.symbol: b.book for b in self.books.fresh()}
        references: dict[int, float] = {}
        for market in self.markets:
            book = fresh.get(market.exchange_symbol)
            if book is not None:
                references[market.market_id] = (book.bids[0][0] + book.asks[0][0]) / 2
        checks = await self._okx_checks(references)
        if coingecko_due:
            checks += await self._coingecko_checks(references)
        if checks:
            async with self.sessions() as session, session.begin():
                await insert_price_checks(session, checks)
            divergent = [c for c in checks if c.divergent]
            for check in divergent:
                log.warning(
                    "price divergence",
                    source=check.source,
                    market_id=check.market_id,
                    deviation_bps=round(check.deviation_bps, 1),
                    threshold_bps=check.threshold_bps,
                )
        return checks

    async def _okx_checks(self, references: dict[int, float]) -> list[PriceCheck]:
        """OKX is asked even without a Binance reference (R6): its heartbeat must not depend on the Binance
        book stream. Only markets with a reference produce a check."""
        checks: list[PriceCheck] = []
        answered = 0
        for market in self.markets:
            self.beat()
            pair = split_pair(market)
            reference = references.get(market.market_id)
            if pair is None:
                continue
            try:
                quote = await self.okx.ticker(f"{pair[0]}-{pair[1]}")
            except SOURCE_ERRORS as exc:
                log.warning(
                    "okx ticker failed", symbol=market.exchange_symbol, error=f"{type(exc).__name__}: {exc}"
                )
                if isinstance(exc, CircuitOpenError):
                    break
                continue
            except OkxRequestError as exc:
                log.warning("okx ticker rejected", symbol=market.exchange_symbol, error=str(exc))
                continue
            answered += 1
            if reference is None:
                continue
            checks.append(
                make_check(
                    market.market_id,
                    source="okx",
                    ts=self.clock.now(),
                    price=quote.mid,
                    reference_price=reference,
                    typical_spread_bps=await self._typical_spread(market.market_id),
                )
            )
        if answered:
            await self._heartbeat(OKX_SOURCE_KEY, markets=answered)
        return checks

    async def _coingecko_checks(self, references: dict[int, float]) -> list[PriceCheck]:
        ids = sorted({*self.coingecko_ids.values(), TETHER_ID})
        self.beat()
        try:
            prices = await self.coingecko.simple_price(ids)
        except (*SOURCE_ERRORS, CoinGeckoRequestError) as exc:
            log.warning("coingecko price request failed", error=f"{type(exc).__name__}: {exc}")
            return []
        self.beat()
        # Only a usable answer counts as the source being up (R10).
        if prices:
            await self._heartbeat(COINGECKO_SOURCE_KEY, markets=len(prices))
        else:
            log.warning("coingecko returned no prices")
        tether = prices.get(TETHER_ID)
        if tether is None:
            log.warning("coingecko returned no USDT price; skipping comparison")
            return []
        checks: list[PriceCheck] = []
        now_s = self.clock.time()
        for market in self.markets:
            pair = split_pair(market)
            reference = references.get(market.market_id)
            price = prices.get(self.coingecko_ids.get(market.asset, ""))
            if pair is None or pair[1] != "USDT" or reference is None or price is None:
                continue
            if now_s - price.updated_at_s > COINGECKO_MAX_AGE_S:
                continue
            checks.append(
                make_check(
                    market.market_id,
                    source="coingecko",
                    ts=self.clock.now(),
                    price=price.usd / tether.usd,
                    reference_price=reference,
                    typical_spread_bps=await self._typical_spread(market.market_id),
                )
            )
        return checks

    async def _typical_spread(self, market_id: int) -> float | None:
        cached = self._spreads.get(market_id)
        if cached is not None and self.clock.monotonic() - cached[1] < SPREAD_REFRESH_S:
            return cached[0]
        async with self.sessions() as session:
            value = await typical_spread_bps(session, market_id, since=self.clock.now() - SPREAD_LOOKBACK)
        self._spreads[market_id] = (value, self.clock.monotonic())
        return value

    async def _heartbeat(self, key: str, *, markets: int) -> None:
        with contextlib.suppress(Exception):
            await self.redis.hset(key, mapping={"ts": f"{self.clock.time():.3f}", "markets": str(markets)})

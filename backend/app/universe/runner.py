"""Daily universe discovery (M8, SPEC §B.7 "Discovery"): Binance responses -> snapshot -> watchlist.

``UniverseDiscovery.run_once(apply=True)`` fetches ``exchangeInfo``, ``ticker/24hr``, ``bookTicker`` and the
first 1d kline of the pairs that need their listing age, evaluates every USDT pair
(``app.universe.discovery.evaluate``), and in one transaction stores the snapshot and applies the watchlist
plan (``app.universe.watchlist.plan_watchlist``). ``apply=False`` only evaluates (dry run, nothing stored).
Always included: open positions, user entries, seed assets and the assets of the active paper run.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

import structlog

from app.connectors.binance.rest import BinanceRequestError
from app.core.timefmt import WIB
from app.repositories.universe import (
    apply_watch_plan,
    holding_assets,
    paper_run_assets,
    store_snapshot,
    watch_entries,
)
from app.universe.discovery import (
    Candidate,
    evaluate,
    idr_pairs_from_indodax,
    pairs_from_binance,
    pairs_needing_first_open,
    with_first_opens,
)
from app.universe.watchlist import plan_watchlist

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.universe.filters import UniverseRules

log = structlog.get_logger(__name__)


class DiscoveryRest(Protocol):
    async def exchange_info(self) -> Any: ...
    async def ticker_24hr(self) -> Any: ...
    async def book_ticker(self) -> Any: ...
    async def first_daily_open(self, symbol: str) -> int | None: ...


class UniverseDiscovery:
    """``indodax_tickers``: fetches Indodax ``/api/ticker_all`` (None: no IDR markets are created)."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        rest: DiscoveryRest,
        rules: UniverseRules,
        *,
        seed: frozenset[str],
        indodax_tickers: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._rest = rest
        self._rules = rules
        self._seed = seed
        self._indodax = indodax_tickers
        # The first 1d open of a symbol never changes; keep it for the next days.
        self._first_opens: dict[str, int] = {}

    async def run_once(self, *, apply: bool) -> list[Candidate]:
        now = self._clock.now()
        today = now.astimezone(WIB).date()
        pairs = pairs_from_binance(
            await self._rest.exchange_info(), await self._rest.ticker_24hr(), await self._rest.book_ticker()
        )
        pairs = with_first_opens(pairs, self._first_opens)
        for symbol in pairs_needing_first_open(pairs, self._rules, today=today):
            try:
                first = await self._rest.first_daily_open(symbol)
            except BinanceRequestError as exc:
                # This pair keeps an unknown listing age (it fails that filter); the others go on.
                log.warning("first daily kline rejected", symbol=symbol, error=str(exc))
                continue
            if first is not None:
                self._first_opens[symbol] = first
        pairs = with_first_opens(pairs, self._first_opens)
        idr_listed = (
            idr_pairs_from_indodax(await self._indodax()) if self._indodax is not None else frozenset()
        )
        async with self._sessions() as session, session.begin():
            current = await watch_entries(session, lock=apply)
            holdings = await holding_assets(session)
            protected = await paper_run_assets(session)
            users = frozenset(e.asset for e in current if e.active and e.source == "user")
            always = holdings | users | self._seed | protected
            candidates = evaluate(pairs, self._rules, today=today, always=always)
            if not apply:
                return candidates
            await store_snapshot(session, today, candidates)
            plan = plan_watchlist(
                current,
                universe=[c.asset for c in candidates if c.included],
                holdings=holdings,
                seed=self._seed,
                protected=protected,
            )
            await apply_watch_plan(session, plan, now=now, idr_listed=idr_listed)
        log.info(
            "universe discovery applied",
            evaluated=len(candidates),
            included=sum(c.included for c in candidates),
            activated=[e.asset for e in plan.activate],
            deactivated=list(plan.deactivate),
            source_changed=[e.asset for e in plan.update_source],
        )
        return candidates

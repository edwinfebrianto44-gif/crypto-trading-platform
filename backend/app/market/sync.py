"""Candle backfill and gap repair from the REST API.

Per market and timeframe:
1. No data yet: fetch history back to the configured depth.
2. First sync in a process: if stored data starts later than the configured depth, ask Binance for the
   older range once (completes an interrupted backfill, a deeper history setting, or a series whose first
   candles came from the live stream; for a recently listed market the answer is empty). Then scan the
   whole stored range for holes.
3. Later syncs: scan the last ``REPAIR_WINDOW`` closed candles, extended back to the newest stored candle
   after a long outage. A live candle written right after a reconnect can sit after a gap, so "fetch
   everything after the newest candle" would miss it.
Holes that Binance itself cannot fill (trading halts) are remembered and not requested again.

The source only needs ``klines(symbol, timeframe, start_ms=, end_ms=)`` returning the first candles with
``start_ms <= open_time <= end_ms`` in order (Binance REST, Indodax OHLC history).

``on_stored`` (optional) is awaited after each committed upsert with the candles it filled in: the candles
that were missing before, not the stored ones a fetch range re-wrote between two holes. The ingestor uses it
to announce gap-repaired candles to the analysis (R14). A failing hook is logged and never stops the sync.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

import structlog
from sqlalchemy import func, select

from app.market.timeframes import DAY_MS, Timeframe, floor_open_time, last_closed_open_time
from app.models.market import candles
from app.repositories.market import candle_open_times, dt_to_ms, ms_to_dt, upsert_candles

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.market.candles import Candle
    from app.repositories.market import MarketRef

log = structlog.get_logger(__name__)

REPAIR_WINDOW = 1000

DEFAULT_HISTORY_DAYS: dict[Timeframe, int] = {
    Timeframe.M1: 35,
    Timeframe.M5: 180,
    Timeframe.M15: 365,
    Timeframe.H1: 730,
    Timeframe.H4: 1095,
    Timeframe.D1: 3650,
    Timeframe.W1: 3650,
}

SeriesKey = tuple[int, Timeframe]
StoredHook = Callable[["MarketRef", Timeframe, list["Candle"]], Awaitable[None]]


class KlineSource(Protocol):
    async def klines(
        self, symbol: str, timeframe: Timeframe, *, start_ms: int, end_ms: int
    ) -> list[Candle]: ...


def _ranges(missing: list[int], duration: int) -> list[tuple[int, int]]:
    """Group sorted missing open times into fetch ranges; holes closer than one page share a request."""
    ranges: list[tuple[int, int]] = []
    for t in missing:
        if ranges and t - ranges[-1][0] < REPAIR_WINDOW * duration:
            ranges[-1] = (ranges[-1][0], t)
        else:
            ranges.append((t, t))
    return ranges


@dataclass(slots=True)
class SyncResult:
    fetched: int = 0
    requests: int = 0
    missing_before: int = 0
    unfillable: int = 0


@dataclass(slots=True)
class CandleSync:
    rest: KlineSource
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock
    history_days: dict[Timeframe, int] = field(default_factory=lambda: dict(DEFAULT_HISTORY_DAYS))
    on_progress: Callable[[], None] = lambda: None
    on_stored: StoredHook | None = None
    _known_gaps: dict[SeriesKey, set[int]] = field(default_factory=dict)
    _history_checked: set[SeriesKey] = field(default_factory=set)

    async def sync(self, market: MarketRef, timeframe: Timeframe) -> SyncResult:
        now_ms = int(self.clock.time() * 1000)
        last_closed = last_closed_open_time(now_ms, timeframe)
        history_start = floor_open_time(now_ms - self.history_days[timeframe] * DAY_MS, timeframe)
        duration = timeframe.duration_ms
        key: SeriesKey = (market.market_id, timeframe)
        result = SyncResult()

        earliest = await self._earliest(market, timeframe)
        if earliest is None:
            await self._fetch_range(market, timeframe, history_start, last_closed, result)
            self._history_checked.add(key)
            return self._report(market, timeframe, result)

        if key not in self._history_checked:
            # First sync in this process: complete the history once. Older data is only probed: empty
            # answers before the listing date are normal and are not counted as exchange gaps.
            self._history_checked.add(key)
            if earliest > history_start:
                await self._fetch_range(market, timeframe, history_start, earliest - duration, result)
                earliest = await self._earliest(market, timeframe) or earliest
            scan_start = max(history_start, earliest)
        else:
            scan_start = max(history_start, earliest, last_closed - (REPAIR_WINDOW - 1) * duration)
            # If the stream was down longer than the window, extend back to the last stored candle.
            newest_before = await self._newest_before(market, timeframe, scan_start)
            if newest_before is not None and newest_before < scan_start - duration:
                scan_start = newest_before + duration

        async with self.sessions() as session:
            existing = set(
                await candle_open_times(
                    session, market.market_id, timeframe, start_ms=scan_start, end_ms=last_closed
                )
            )
        known = self._known_gaps.get(key, set())
        missing = [
            t for t in range(scan_start, last_closed + 1, duration) if t not in existing and t not in known
        ]
        result.missing_before = len(missing)
        fetched: set[int] = set()
        holes = set(missing)
        for range_start, range_end in _ranges(missing, duration):
            fetched |= await self._fetch_range(
                market, timeframe, range_start, range_end, result, missing=holes
            )
        if missing:
            newest_known = max(existing | fetched, default=None)
            self._remember_unfillable(key, market, missing, fetched, newest_known, result)
        return self._report(market, timeframe, result)

    async def _newest_before(self, market: MarketRef, timeframe: Timeframe, before_ms: int) -> int | None:
        async with self.sessions() as session:
            value = (
                await session.execute(
                    select(func.max(candles.c.open_time)).where(
                        candles.c.market_id == market.market_id,
                        candles.c.timeframe == timeframe.value,
                        candles.c.open_time < ms_to_dt(before_ms),
                    )
                )
            ).scalar_one()
        return dt_to_ms(value) if value is not None else None

    async def _earliest(self, market: MarketRef, timeframe: Timeframe) -> int | None:
        async with self.sessions() as session:
            value = (
                await session.execute(
                    select(func.min(candles.c.open_time)).where(
                        candles.c.market_id == market.market_id, candles.c.timeframe == timeframe.value
                    )
                )
            ).scalar_one()
        return dt_to_ms(value) if value is not None else None

    async def _fetch_range(
        self,
        market: MarketRef,
        timeframe: Timeframe,
        start: int,
        end: int,
        result: SyncResult,
        *,
        missing: set[int] | None = None,
    ) -> set[int]:
        """Fetch and store closed candles with ``start <= open_time <= end``; return their open times.

        ``missing``: the open times that were holes (None: every candle in the range was missing)."""
        fetched: set[int] = set()
        while start <= end:
            batch = await self.rest.klines(market.exchange_symbol, timeframe, start_ms=start, end_ms=end)
            result.requests += 1
            self.on_progress()
            closed = [c for c in batch if c.open_time <= end]
            if not closed:
                break
            async with self.sessions() as session, session.begin():
                await upsert_candles(session, market.market_id, closed, source="rest")
            result.fetched += len(closed)
            fetched.update(c.open_time for c in closed)
            if self.on_stored is not None:
                filled = closed if missing is None else [c for c in closed if c.open_time in missing]
                await self._announce(market, timeframe, filled)
            next_start = closed[-1].open_time + timeframe.duration_ms
            if next_start <= start:
                break
            start = next_start
        return fetched

    async def _announce(self, market: MarketRef, timeframe: Timeframe, filled: list[Candle]) -> None:
        if self.on_stored is None or not filled:
            return
        try:
            await self.on_stored(market, timeframe, filled)
        except Exception as exc:
            # The candles are stored; only the notice is lost. The sync must go on.
            log.warning(
                "stored-candle hook failed",
                symbol=market.exchange_symbol,
                timeframe=timeframe.value,
                candles=len(filled),
                error=f"{type(exc).__name__}: {exc}",
            )

    def _remember_unfillable(
        self,
        key: SeriesKey,
        market: MarketRef,
        missing: list[int],
        fetched: set[int],
        newest_known: int | None,
        result: SyncResult,
    ) -> None:
        # A requested period that is still missing although later candles exist has no candle on the
        # exchange (trading halt). Holes after the newest candle may simply not be published yet.
        if newest_known is None:
            return
        unfillable = {t for t in missing if t not in fetched and t < newest_known}
        if unfillable:
            self._known_gaps.setdefault(key, set()).update(unfillable)
            result.unfillable = len(unfillable)
            log.warning(
                "exchange has no candles for some periods",
                symbol=market.exchange_symbol,
                timeframe=key[1].value,
                periods=len(unfillable),
            )

    def _report(self, market: MarketRef, timeframe: Timeframe, result: SyncResult) -> SyncResult:
        if result.missing_before and not result.fetched:
            log.debug("no candles available for missing periods", symbol=market.exchange_symbol)
        if result.fetched:
            log.info(
                "candles synced",
                symbol=market.exchange_symbol,
                timeframe=timeframe.value,
                fetched=result.fetched,
                requests=result.requests,
                missing_before=result.missing_before,
            )
        return result

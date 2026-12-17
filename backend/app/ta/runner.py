"""The TA engine's runtime in service ``analysis`` (M5, shadow): ``ta_signals`` rows for closed candles.

``TaRunner.on_candle`` is called by the kline consumer after the alert engine, for every closed candle of a
watched market. Pattern timeframes (``TA_TIMEFRAMES``) get the rows of app/ta/engine_core.evaluate_patterns,
regime timeframes (``TA_REGIME_TIMEFRAMES``) the row of evaluate_regime. A candle that closed more than
``TA_MAX_LAG_S`` ago is left to ``catch_up``, which the ``ta_catchup`` loop runs every
``TA_CATCHUP_INTERVAL_S``: per series it evaluates the stored candles after its progress (``bot_state``
``ta:progress:<market_id>:<tf>``), in order, at most ``TA_CATCHUP_MAX_CANDLES`` per pass. A series without
progress starts at its newest closed candle (no history replay). A missing candle stops its series until the
ingestor's gap repair stores it, or until it has been missing for ``skip_missing_after_s``.

Every evaluation of candle t reads the ``TA_HISTORY_CANDLES`` newest candles of its timeframe up to t and of
15m, 1h, 4h and 1d closed by t's close, so the live path (frames from a ``FrameCache``) and the catch-up path
(frames sliced from one database read per series) give the same rows. Rows are inserted with ON CONFLICT DO
NOTHING, so a candle evaluated twice adds nothing. ``repaired`` is the event's flag on the live path and
"stored by REST" (gap repair) in the catch-up. Nothing is sent: ``on_signals`` (M8) gets the new rows.
"""

from __future__ import annotations

import asyncio
from bisect import bisect_right
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

import structlog

from app.market.timeframes import Timeframe, floor_open_time, last_closed_open_time
from app.repositories.ta import (
    atr_pct_history,
    insert_ta_signals,
    load_frame,
    set_ta_progress,
    stored_candles,
    ta_progress,
)
from app.ta.engine_core import TaSignal, evaluate_patterns, evaluate_regime
from app.ta.frame import CandleFrame, CandleRow, FrameCache
from app.ta.levels import LEVEL_TIMEFRAMES

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.core.config import TaSettings
    from app.repositories.market import MarketRef

log = structlog.get_logger(__name__)

OnSignals = Callable[["MarketRef", Sequence[TaSignal]], Awaitable[None]]

# Frames every pattern evaluation reads besides its own: levels (15m, 1h, 4h), ATR(1h) and pivots (1d).
CONTEXT_TIMEFRAMES: tuple[Timeframe, ...] = (*LEVEL_TIMEFRAMES, Timeframe.D1)
SKIP_MISSING_AFTER_S = 6 * 3600.0
_ATR_MEMO_MAX = 512


def _noop() -> None:
    return None


def _open_time(row: CandleRow) -> int:
    return row.open_time


def newest_closed_open_time(as_of_ms: int, timeframe: Timeframe) -> int:
    """Open time of the newest ``timeframe`` candle that closed at or before ``as_of_ms``."""
    return floor_open_time(as_of_ms, timeframe) - timeframe.duration_ms


def window(frame: CandleFrame, until_ms: int, limit: int) -> CandleFrame:
    """The ``limit`` newest candles of ``frame`` that open at or before ``until_ms``."""
    end = bisect_right(frame.rows, until_ms, key=_open_time)
    start = max(0, end - limit)
    if start == 0 and end == len(frame.rows):
        return frame
    return CandleFrame(frame.timeframe, frame.rows[start:end])


def needed_timeframes(timeframe: Timeframe, *, patterns: bool) -> tuple[Timeframe, ...]:
    """The frames an evaluation of a ``timeframe`` candle reads."""
    if not patterns:
        return (timeframe,)
    return (timeframe, *(tf for tf in CONTEXT_TIMEFRAMES if tf is not timeframe))


def frame_until(timeframe: Timeframe, candle_tf: Timeframe, open_time_ms: int) -> int:
    """Newest open time of ``timeframe`` an evaluation of the ``candle_tf`` candle at ``open_time_ms`` may
    read: the candle itself for its own timeframe, else the newest candle closed by its close."""
    if timeframe is candle_tf:
        return open_time_ms
    return newest_closed_open_time(open_time_ms + candle_tf.duration_ms, timeframe)


class TaRunner:
    """Evaluates closed candles into ``ta_signals`` rows (shadow); one instance per process."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        settings: TaSettings,
        beat: Callable[[], None] = _noop,
        *,
        store: bool = True,
        skip_missing_after_s: float = SKIP_MISSING_AFTER_S,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._beat = beat
        self._store = store
        self._pattern_tfs = frozenset(settings.timeframe_list)
        self._regime_tfs = frozenset(settings.regime_timeframe_list)
        self._timeframes = tuple(sorted(self._pattern_tfs | self._regime_tfs, key=lambda tf: tf.duration_ms))
        self._history = settings.history_candles
        self._lookback_days = settings.regime_lookback_days
        self._max_lag_ms = int(settings.max_lag_s * 1000)
        self._max_candles = settings.catchup_max_candles
        self._skip_missing_ms = int(skip_missing_after_s * 1000)
        self._cache = FrameCache(self._history)
        self._stale: set[tuple[int, Timeframe]] = set()
        self._atr_memo: dict[tuple[int, Timeframe, int], list[float]] = {}
        self._markets: dict[int, MarketRef] = {}
        # M8 hook: awaited with the rows a call inserted, after its commit; a failure is logged.
        self.on_signals: OnSignals | None = None

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return self._timeframes

    def set_markets(self, markets: Sequence[MarketRef]) -> None:
        """The markets ``catch_up()`` works on; cached frames of markets that left are dropped."""
        updated = {market.market_id: market for market in markets}
        if set(self._markets) - set(updated):
            self._cache = FrameCache(self._history)
            self._stale.clear()
            self._atr_memo.clear()
        self._markets = updated

    async def on_candle(
        self, market: MarketRef, timeframe: Timeframe, open_time_ms: int, *, repaired: bool = False
    ) -> int:
        """Evaluate one closed candle; returns the number of rows inserted. Candles older than
        ``TA_MAX_LAG_S`` and timeframes the engine does not use give 0."""
        if timeframe not in self._timeframes:
            return 0
        self._note(market.market_id, timeframe, open_time_ms)
        now_ms = int(self._clock.time() * 1000)
        close_ms = open_time_ms + timeframe.duration_ms
        if close_ms > now_ms or now_ms - close_ms > self._max_lag_ms:
            return 0
        async with self._sessions() as session, session.begin():
            done = await ta_progress(session, market.market_id, timeframe) if self._store else None
            signals, evaluated = await self._evaluate(
                session, market, timeframe, [(open_time_ms, repaired)], live=True
            )
            inserted = await self._insert(session, signals)
            in_order = done is None or open_time_ms == done + timeframe.duration_ms
            if self._store and evaluated and in_order:
                await set_ta_progress(session, market.market_id, timeframe, open_time_ms)
        await self._notify(market, inserted)
        return len(inserted)

    async def catch_up(self, markets: Sequence[MarketRef] | None = None) -> int:
        """One catch-up pass over ``markets`` (default: from ``set_markets``); returns the rows inserted."""
        chosen = list(self._markets.values()) if markets is None else list(markets)
        now_ms = int(self._clock.time() * 1000)
        written = 0
        for market in chosen:
            for timeframe in self._timeframes:
                written += await self._catch_up_series(market, timeframe, now_ms)
                self._beat()
        self._mark_holes(chosen)
        return written

    async def evaluate_range(
        self, market: MarketRef, timeframe: Timeframe, *, start_ms: int, end_ms: int
    ) -> list[TaSignal]:
        """Rows of the stored candles with ``start_ms <= open_time <= end_ms`` (``ta-scan``); stored when the
        runner stores, without touching progress. Returns every row evaluated (inserted or not)."""
        if timeframe not in self._timeframes:
            return []
        signals: list[TaSignal] = []
        after = start_ms - 1
        while after < end_ms:
            async with self._sessions() as session, session.begin():
                stored = await stored_candles(
                    session,
                    market.market_id,
                    timeframe,
                    after_ms=after,
                    until_ms=end_ms,
                    limit=self._max_candles,
                )
                if not stored:
                    break
                targets = [(open_time, source == "rest") for open_time, source in stored]
                batch, _ = await self._evaluate(session, market, timeframe, targets, live=False)
                await self._insert(session, batch)
            signals.extend(batch)
            after = stored[-1][0]
        return signals

    # --- catch-up -------------------------------------------------------------------------------------

    async def _catch_up_series(self, market: MarketRef, timeframe: Timeframe, now_ms: int) -> int:
        duration = timeframe.duration_ms
        last_closed = last_closed_open_time(now_ms, timeframe)
        async with self._sessions() as session, session.begin():
            done = await ta_progress(session, market.market_id, timeframe)
            after = last_closed - duration if done is None else done
            if after >= last_closed:
                return 0
            stored = await stored_candles(
                session,
                market.market_id,
                timeframe,
                after_ms=after,
                until_ms=last_closed,
                limit=self._max_candles,
            )
            targets: list[tuple[int, bool]] = []
            expected = after + duration
            for open_time, source in stored:
                if open_time != expected:
                    if now_ms - (expected + duration) < self._skip_missing_ms:
                        break  # wait for the gap repair
                    log.warning(
                        "candles missing; skipped by the TA engine",
                        asset=market.asset,
                        timeframe=timeframe.value,
                        first_missing=expected,
                        next_stored=open_time,
                    )
                targets.append((open_time, source == "rest"))
                expected = open_time + duration
            if not targets:
                return 0
            signals, _ = await self._evaluate(session, market, timeframe, targets, live=False)
            inserted = await self._insert(session, signals)
            if self._store:
                await set_ta_progress(session, market.market_id, timeframe, targets[-1][0])
        if inserted:
            log.info(
                "ta candles caught up",
                asset=market.asset,
                timeframe=timeframe.value,
                candles=len(targets),
                rows=len(inserted),
            )
        await self._notify(market, inserted)
        return len(inserted)

    # --- evaluation -----------------------------------------------------------------------------------

    async def _evaluate(
        self,
        session: AsyncSession,
        market: MarketRef,
        timeframe: Timeframe,
        targets: Sequence[tuple[int, bool]],
        *,
        live: bool,
    ) -> tuple[list[TaSignal], list[int]]:
        """Rows of the ``(open time, repaired)`` candles of one series (oldest first) and the open times that
        were found and evaluated."""
        patterns = timeframe in self._pattern_tfs
        regime = timeframe in self._regime_tfs
        first, last = targets[0][0], targets[-1][0]
        sources: dict[Timeframe, CandleFrame] = {}
        for tf in needed_timeframes(timeframe, patterns=patterns):
            newest = frame_until(tf, timeframe, last)
            oldest = frame_until(tf, timeframe, first)
            span = (newest - oldest) // tf.duration_ms + 1
            sources[tf] = await self._source(session, market.market_id, tf, newest, span, live=live)
        signals: list[TaSignal] = []
        evaluated: list[int] = []
        own = sources[timeframe]
        for open_time, repaired in targets:
            if own.index_of(open_time) is None:
                log.warning(
                    "candle not stored; not evaluated by the TA engine",
                    asset=market.asset,
                    timeframe=timeframe.value,
                    open_time=open_time,
                )
                continue
            frames = {
                tf: window(frame, frame_until(tf, timeframe, open_time), self._history)
                for tf, frame in sources.items()
            }
            as_of_ms = open_time + timeframe.duration_ms
            try:
                if patterns:
                    history_1h = await self._atr_history(session, market.market_id, Timeframe.H1, as_of_ms)
                    signals.extend(
                        evaluate_patterns(
                            market.market_id,
                            timeframe,
                            open_time,
                            frames,
                            atr_pct_history_1h=history_1h,
                            repaired=repaired,
                        )
                    )
                if regime:
                    history = await self._atr_history(session, market.market_id, timeframe, as_of_ms)
                    row = evaluate_regime(
                        market.market_id, timeframe, open_time, frames[timeframe], atr_pct_history=history
                    )
                    if row is not None:
                        signals.append(row)
            except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
                log.warning(
                    "ta evaluation failed; candle skipped",
                    asset=market.asset,
                    timeframe=timeframe.value,
                    open_time=open_time,
                    error=f"{type(exc).__name__}: {exc}",
                )
            evaluated.append(open_time)
            if not live:
                self._beat()
                await asyncio.sleep(0)  # long passes must not starve the consumer and the watchdog
        return signals, evaluated

    async def _insert(self, session: AsyncSession, signals: list[TaSignal]) -> list[TaSignal]:
        if not self._store or not signals:
            return signals
        return await insert_ta_signals(session, signals)

    async def _notify(self, market: MarketRef, inserted: Sequence[TaSignal]) -> None:
        if self.on_signals is None or not inserted:
            return
        try:
            await self.on_signals(market, inserted)
        except Exception as exc:
            log.warning("ta on_signals hook failed", asset=market.asset, error=f"{type(exc).__name__}: {exc}")

    async def _atr_history(
        self, session: AsyncSession, market_id: int, timeframe: Timeframe, as_of_ms: int
    ) -> list[float]:
        key = (market_id, timeframe, floor_open_time(as_of_ms, timeframe))
        found = self._atr_memo.get(key)
        if found is None:
            if len(self._atr_memo) >= _ATR_MEMO_MAX:
                self._atr_memo.clear()
            found = await atr_pct_history(
                session, market_id, timeframe, as_of_ms=as_of_ms, days=self._lookback_days
            )
            self._atr_memo[key] = found
        return found

    # --- frames ---------------------------------------------------------------------------------------

    async def _source(
        self,
        session: AsyncSession,
        market_id: int,
        timeframe: Timeframe,
        until_ms: int,
        span: int,
        *,
        live: bool,
    ) -> CandleFrame:
        """Candles of ``timeframe`` up to ``until_ms`` holding the ``history`` newest ones before each of the
        ``span`` open times ending there."""
        if live and span == 1:
            frame = await self._cached(session, market_id, timeframe, until_ms)
            if frame is not None:
                return frame
        return await load_frame(session, market_id, timeframe, until_ms=until_ms, limit=self._history + span)

    async def _cached(
        self, session: AsyncSession, market_id: int, timeframe: Timeframe, until_ms: int
    ) -> CandleFrame | None:
        """The newest ``history`` candles up to ``until_ms`` from the cache, refreshed from the database; None
        when the cache is ahead of ``until_ms``."""
        key = (market_id, timeframe)
        cached = None if key in self._stale else self._cache.get(market_id, timeframe)
        if cached is None or not cached.rows:
            return await self._reload(session, market_id, timeframe, until_ms)
        last = cached.rows[-1].open_time
        if last > until_ms:
            return None
        if last == until_ms:
            return cached
        newer = await load_frame(
            session, market_id, timeframe, until_ms=until_ms, limit=self._history, after_ms=last
        )
        if len(newer.rows) >= self._history:
            self._cache.put(market_id, newer)
            return newer
        current = cached
        for row in newer.rows:
            appended = self._cache.append(market_id, row, timeframe)
            if appended is None:  # a gap: reload the series
                return await self._reload(session, market_id, timeframe, until_ms)
            current = appended
        return current

    async def _reload(
        self, session: AsyncSession, market_id: int, timeframe: Timeframe, until_ms: int
    ) -> CandleFrame:
        frame = await load_frame(session, market_id, timeframe, until_ms=until_ms, limit=self._history)
        self._cache.put(market_id, frame)
        self._stale.discard((market_id, timeframe))
        return frame

    def _note(self, market_id: int, timeframe: Timeframe, open_time_ms: int) -> None:
        """A candle inside the cached window that the cache lacks (a repaired hole) makes the series stale."""
        cached = self._cache.get(market_id, timeframe)
        if (
            cached is not None
            and cached.rows
            and open_time_ms <= cached.rows[-1].open_time
            and cached.index_of(open_time_ms) is None
        ):
            self._stale.add((market_id, timeframe))

    def _mark_holes(self, markets: Sequence[MarketRef]) -> None:
        """Cached series with missing candles are reloaded on their next use (a repair may fill them)."""
        for market in markets:
            for timeframe in (*self._timeframes, *CONTEXT_TIMEFRAMES):
                cached = self._cache.get(market.market_id, timeframe)
                if cached is None or len(cached.rows) < 2:
                    continue
                slots = (cached.rows[-1].open_time - cached.rows[0].open_time) // timeframe.duration_ms + 1
                if slots != len(cached.rows):
                    self._stale.add((market.market_id, timeframe))

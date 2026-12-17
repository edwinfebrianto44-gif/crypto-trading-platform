"""Analysis service: market alerts #2 (price movement) and #3 (volume anomaly), in shadow mode by default,
the BELI/JUAL signal rule in paper trading, and the TA engine in shadow (M5).

Loops, each watched by the watchdog:
- ``kline_consumer``: consumer group ``analysis`` on ``md.kline.closed``; runs the alert engine per candle,
  then the TA engine (``TaRunner.on_candle``). A TA failure is logged and never stops the alert path.
- ``alert_publisher``: puts decided alerts on ``alerts.outbox`` (retried until it succeeds) and suppresses
  candidates whose confirming candle never arrived.
- ``signal_runner``: evaluates the signal rule on every closed 4h candle and keeps the paper trades
  (docs/SIGNALS.md). It reads candles from the database, so missed stream events do not matter.
- ``ta_catchup``: every ``TA_CATCHUP_INTERVAL_S``, evaluates the candles the consumer left (late or missed
  events) into ``ta_signals``; rows only, nothing is sent.
- ``signal_outcomes``: every ``RESEARCH_OUTCOMES_INTERVAL_S``, fills ``signal_outcomes`` of due ``ta_signals``
  rows (M6).
- ``risk_runner``: every ``RISK_INTERVAL_S``, evaluates the open positions of ``RISK_PORTFOLIOS`` (M7), stores
  ``portfolio_alerts`` and requests ``risk_level_changed`` / ``risk_reminder`` (shadow unless
  ``NOTIFY_PUSH_KINDS`` lists them).
- ``opportunity_lifecycle`` (``OPPORTUNITY_ENABLED``, M8): every 60 s, moves open opportunities on (closed,
  invalidated, expired). With the TA engine on, new ``ta_signals`` rows reach the scanner through
  ``TaRunner.on_signals``, which stores opportunities and requests ``opportunity_report`` (shadow by default).
- ``watchlist_reload`` (``UNIVERSE_ENABLED``, M8): every ``UNIVERSE_RELOAD_INTERVAL_S``, reloads the watched
  markets when the watchlist version changed.

Each loop starts only when its switch is on; a failure inside a loop is logged and retried.
The notifier stays the only component that talks to Telegram.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from typing import TYPE_CHECKING, Protocol

import structlog

from app.analysis.engine import AlertEngine
from app.core.bus import ConsumerConfig, StreamConsumer
from app.core.config import (
    OpportunitySettings,
    ResearchSettings,
    RiskSettings,
    SignalSettings,
    TaSettings,
    UniverseSettings,
)
from app.core.events import EventTypes, Streams
from app.core.lifecycle import Service
from app.market.timeframes import Timeframe
from app.opportunity.runner import OpportunityRunner
from app.repositories.market import MarketRef, active_markets
from app.repositories.ta import levels_for
from app.repositories.universe import watchlist_version
from app.research.runner import OutcomeFiller
from app.risk.runner import RiskRunner
from app.ta.live import SignalRunner
from app.ta.runner import TaRunner

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.core.config import AnalysisSettings
    from app.core.events import EventEnvelope
    from app.core.lifecycle import ServiceContext

log = structlog.get_logger(__name__)

EXCHANGE = "binance"
_EXPIRE_EVERY_S = 60.0
OPPORTUNITY_LIFECYCLE_S = 60.0


class CandleHandler(Protocol):
    async def on_candle(
        self, market: MarketRef, timeframe: Timeframe, open_time_ms: int, *, repaired: bool = False
    ) -> object: ...


async def handle_kline(
    envelope: EventEnvelope,
    markets: Mapping[int, MarketRef],
    engine: CandleHandler,
    ta: CandleHandler | None,
) -> None:
    """One ``md.kline.closed`` event: the alert engine first, then the TA engine. A TA failure is logged
    (the catch-up loop evaluates the candle later); an alert engine failure propagates as before."""
    if envelope.type != EventTypes.KLINE_CLOSED:
        return
    payload = envelope.payload
    market = markets.get(int(payload["market_id"]))
    if market is None:
        return  # not watched (any more); the watchlist_reload loop (or a restart) updates the markets
    timeframe = Timeframe(payload["timeframe"])
    open_time = int(payload["open_time"])
    repaired = bool(payload.get("repaired", False))
    await engine.on_candle(market, timeframe, open_time, repaired=repaired)
    if ta is None:
        return
    try:
        await ta.on_candle(market, timeframe, open_time, repaired=repaired)
    except Exception as exc:
        log.warning(
            "ta evaluation failed; left to the catch-up",
            asset=market.asset,
            timeframe=timeframe.value,
            open_time=open_time,
            error=f"{type(exc).__name__}: {exc}",
        )


class AnalysisService(Service):
    name = "analysis"

    def __init__(
        self,
        settings: AnalysisSettings,
        signals: SignalSettings | None = None,
        ta: TaSettings | None = None,
        research: ResearchSettings | None = None,
        risk: RiskSettings | None = None,
        opportunity: OpportunitySettings | None = None,
        universe: UniverseSettings | None = None,
    ) -> None:
        self._settings = settings
        self._signals = signals or SignalSettings()
        self._ta = ta or TaSettings()
        self._research = research or ResearchSettings()
        self._risk = risk or RiskSettings()
        self._opportunity = opportunity or OpportunitySettings()
        self._universe = universe or UniverseSettings()
        self._markets: dict[int, MarketRef] = {}

    async def run(self, ctx: ServiceContext) -> None:
        async with ctx.session_factory() as session:
            self._markets = {m.market_id: m for m in await active_markets(session, EXCHANGE)}
        engine = AlertEngine(sessions=ctx.session_factory, clock=ctx.clock, settings=self._settings)
        log.info(
            "market alerts active",
            markets=len(self._markets),
            shadow_mode=self._settings.shadow_mode,
            max_push_per_hour=self._settings.max_push_per_hour,
        )
        ta: TaRunner | None = None
        if self._ta.enabled:
            ta = TaRunner(
                ctx.session_factory, ctx.clock, self._ta, beat=lambda: ctx.watchdog.beat("ta_catchup")
            )
            ta.set_markets(list(self._markets.values()))
            log.info(
                "ta engine active (shadow, nothing is sent)",
                markets=len(self._markets),
                timeframes=[tf.value for tf in ta.timeframes],
            )
        opportunities: OpportunityRunner | None = None
        if self._opportunity.enabled:
            opportunities = OpportunityRunner(
                ctx.session_factory, ctx.clock, self._opportunity, publisher=ctx.publisher, producer=self.name
            )
            opportunities.set_markets(self._markets.values())
            if ta is not None:
                # A failure in the hook is logged by the TA runner and never stops the TA path.
                ta.on_signals = opportunities.signals_hook
            log.info(
                "opportunity scanner active (reports are shadow unless NOTIFY_PUSH_KINDS lists them)",
                fed_by_ta=ta is not None,
            )
        async with asyncio.TaskGroup() as group:
            group.create_task(self._consume(ctx, engine, ta))
            group.create_task(self._publish_loop(ctx, engine))
            if self._signals.enabled:
                group.create_task(self._signal_loop(ctx))
            if ta is not None:
                group.create_task(self._ta_loop(ctx, ta))
            if self._research.outcomes_enabled:
                group.create_task(self._outcome_loop(ctx))
            if self._risk.enabled:
                group.create_task(self._risk_loop(ctx))
            if opportunities is not None:
                group.create_task(self._opportunity_loop(ctx, opportunities))
            if self._universe.enabled:
                group.create_task(self._reload_loop(ctx, ta, opportunities))

    async def _consume(self, ctx: ServiceContext, engine: AlertEngine, ta: TaRunner | None) -> None:
        loop = "kline_consumer"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)

        async def handle(envelope: EventEnvelope) -> None:
            await handle_kline(envelope, self._markets, engine, ta)

        consumer = StreamConsumer(
            ctx.redis,
            ConsumerConfig(stream=Streams.MD_KLINE_CLOSED, group="analysis", consumer=socket.gethostname()),
            handle,
            clock=ctx.clock,
            on_iteration=lambda: ctx.watchdog.beat(loop),
        )
        try:
            await consumer.run(ctx.stopping)
        finally:
            ctx.watchdog.unregister(loop)

    async def _publish_loop(self, ctx: ServiceContext, engine: AlertEngine) -> None:
        loop = "alert_publisher"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        last_expire = float("-inf")
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    if ctx.clock.monotonic() - last_expire >= _EXPIRE_EVERY_S:
                        expired = await engine.expire()
                        last_expire = ctx.clock.monotonic()
                        if expired:
                            log.info("unconfirmed alert candidates suppressed", count=expired)
                    await engine.publish_decided(ctx.publisher, producer=ctx.service_name)
                except Exception as exc:
                    log.warning("alert publishing failed; retrying", error=f"{type(exc).__name__}: {exc}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=self._settings.publish_interval_s)
        finally:
            ctx.watchdog.unregister(loop)

    async def _signal_loop(self, ctx: ServiceContext) -> None:
        loop = "signal_runner"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        runner = SignalRunner(
            sessions=ctx.session_factory,
            clock=ctx.clock,
            history=self._signals.history_candles,
            beat=lambda: ctx.watchdog.beat(loop),
        )
        log.info("signal rule active (paper trading, nothing is sent)", markets=len(self._markets))
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    # Read per pass: the watchlist_reload loop may replace the markets (UNIVERSE_ENABLED).
                    await runner.run_once(list(self._markets.values()))
                except Exception as exc:
                    log.warning("signal evaluation failed; retrying", error=f"{type(exc).__name__}: {exc}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=self._signals.interval_s)
        finally:
            ctx.watchdog.unregister(loop)

    async def _ta_loop(self, ctx: ServiceContext, runner: TaRunner) -> None:
        loop = "ta_catchup"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    written = await runner.catch_up()
                    if written:
                        log.info("ta catch-up stored rows", rows=written)
                except Exception as exc:
                    log.warning("ta catch-up failed; retrying", error=f"{type(exc).__name__}: {exc}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=self._ta.catchup_interval_s)
        finally:
            ctx.watchdog.unregister(loop)

    async def _outcome_loop(self, ctx: ServiceContext) -> None:
        loop = "signal_outcomes"
        filler = OutcomeFiller(ctx.session_factory, ctx.clock)
        interval = self._research.outcomes_interval_s
        ctx.watchdog.register(loop, max(ctx.settings.runtime.watchdog_max_silence_s, 2 * interval))
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    await filler.run_once()
                except Exception as exc:
                    log.warning("signal outcomes failed; retrying", error=f"{type(exc).__name__}: {exc}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=interval)
        finally:
            ctx.watchdog.unregister(loop)

    async def _risk_loop(self, ctx: ServiceContext) -> None:
        loop = "risk_runner"
        runner = RiskRunner(
            ctx.session_factory,
            ctx.redis,
            ctx.publisher,
            ctx.clock,
            self._risk,
            levels_for,
            producer=self.name,
        )
        interval = self._risk.interval_s
        ctx.watchdog.register(loop, max(ctx.settings.runtime.watchdog_max_silence_s, 2 * interval))
        log.info(
            "risk agent active (alerts are shadow unless NOTIFY_PUSH_KINDS lists them)",
            portfolios=list(self._risk.portfolio_list),
            interval_s=interval,
        )
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    recorded = await runner.run_once()
                    if recorded:
                        log.info("risk alerts recorded", rows=recorded)
                except Exception as exc:
                    log.warning("risk evaluation failed; retrying", error=f"{type(exc).__name__}: {exc}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=interval)
        finally:
            ctx.watchdog.unregister(loop)

    async def _opportunity_loop(self, ctx: ServiceContext, runner: OpportunityRunner) -> None:
        loop = "opportunity_lifecycle"
        ctx.watchdog.register(
            loop, max(ctx.settings.runtime.watchdog_max_silence_s, 2 * OPPORTUNITY_LIFECYCLE_S)
        )
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    closed = await runner.lifecycle()
                    if closed:
                        log.info("opportunities closed", count=closed)
                except Exception as exc:
                    log.warning(
                        "opportunity lifecycle failed; retrying", error=f"{type(exc).__name__}: {exc}"
                    )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=OPPORTUNITY_LIFECYCLE_S)
        finally:
            ctx.watchdog.unregister(loop)

    async def _watchlist_version(self, ctx: ServiceContext) -> str | None:
        try:
            async with ctx.session_factory() as session:
                return await watchlist_version(session)
        except Exception as exc:
            log.warning("watchlist version check failed", error=f"{type(exc).__name__}: {exc}")
            return None

    async def _reload_loop(
        self, ctx: ServiceContext, ta: TaRunner | None, opportunities: OpportunityRunner | None
    ) -> None:
        """Reload the watched markets when the watchlist version changes (the ingestor does the same)."""
        loop = "watchlist_reload"
        interval = self._universe.reload_interval_s
        ctx.watchdog.register(loop, max(ctx.settings.runtime.watchdog_max_silence_s, interval * 3))
        try:
            # None (the first read failed): the first successful read reloads once, which is harmless.
            version = await self._watchlist_version(ctx)
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=interval)
                if ctx.stopping.is_set():
                    break
                current = await self._watchlist_version(ctx)
                if current is None or current == version:
                    continue
                try:
                    async with ctx.session_factory() as session:
                        markets = await active_markets(session, EXCHANGE)
                except Exception as exc:
                    log.warning(
                        "watched markets not reloaded; retrying", error=f"{type(exc).__name__}: {exc}"
                    )
                    continue
                version = current
                # handle_kline reads self._markets per event and the signal loop per pass.
                self._markets = {m.market_id: m for m in markets}
                if ta is not None:
                    ta.set_markets(markets)
                if opportunities is not None:
                    opportunities.set_markets(markets)
                log.info("watchlist changed; analysis markets reloaded", markets=len(markets))
        finally:
            ctx.watchdog.unregister(loop)

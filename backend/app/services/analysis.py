"""Analysis service: market alerts #2 (price movement) and #3 (volume anomaly), in shadow mode by default,
and the BELI/JUAL signal rule in paper trading.

Loops, each watched by the watchdog:
- ``kline_consumer``: consumer group ``analysis`` on ``md.kline.closed``; runs the alert engine per candle.
- ``alert_publisher``: puts decided alerts on ``alerts.outbox`` (retried until it succeeds) and suppresses
  candidates whose confirming candle never arrived.
- ``signal_runner``: evaluates the signal rule on every closed 4h candle and keeps the paper trades
  (docs/SIGNALS.md). It reads candles from the database, so missed stream events do not matter.

The notifier stays the only component that talks to Telegram.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from typing import TYPE_CHECKING

import structlog

from app.analysis.engine import AlertEngine
from app.core.bus import ConsumerConfig, StreamConsumer
from app.core.config import SignalSettings
from app.core.events import EventTypes, Streams
from app.core.lifecycle import Service
from app.market.timeframes import Timeframe
from app.repositories.market import MarketRef, active_markets
from app.ta.live import SignalRunner

if TYPE_CHECKING:
    from app.core.config import AnalysisSettings
    from app.core.events import EventEnvelope
    from app.core.lifecycle import ServiceContext

log = structlog.get_logger(__name__)

EXCHANGE = "binance"
_EXPIRE_EVERY_S = 60.0


class AnalysisService(Service):
    name = "analysis"

    def __init__(self, settings: AnalysisSettings, signals: SignalSettings | None = None) -> None:
        self._settings = settings
        self._signals = signals or SignalSettings()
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
        async with asyncio.TaskGroup() as group:
            group.create_task(self._consume(ctx, engine))
            group.create_task(self._publish_loop(ctx, engine))
            if self._signals.enabled:
                group.create_task(self._signal_loop(ctx))

    async def _consume(self, ctx: ServiceContext, engine: AlertEngine) -> None:
        loop = "kline_consumer"
        ctx.watchdog.register(loop, ctx.settings.runtime.watchdog_max_silence_s)

        async def handle(envelope: EventEnvelope) -> None:
            if envelope.type != EventTypes.KLINE_CLOSED:
                return
            market = self._markets.get(int(envelope.payload["market_id"]))
            if market is None:
                return  # not watched (any more); restart the service after changing the watchlist
            await engine.on_candle(
                market, Timeframe(envelope.payload["timeframe"]), int(envelope.payload["open_time"])
            )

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
        markets = list(self._markets.values())
        log.info("signal rule active (paper trading, nothing is sent)", markets=len(markets))
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(loop)
                try:
                    await runner.run_once(markets)
                except Exception as exc:
                    log.warning("signal evaluation failed; retrying", error=f"{type(exc).__name__}: {exc}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=self._signals.interval_s)
        finally:
            ctx.watchdog.unregister(loop)

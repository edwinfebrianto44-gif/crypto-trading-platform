"""Binance combined kline WebSocket stream.

One connection carries every ``<symbol>@kline_<interval>`` stream (Binance allows 1024 per connection).
Only closed candles are forwarded. The connection is replaced when:
- no message arrives for ``silence_s`` (dead connection; Binance pushes kline updates every 1-2 s),
- Binance announces ``serverShutdown``,
- the connection reaches ``max_age_s`` (Binance disconnects every connection at 24 hours).

Failed connections are retried with exponential backoff and jitter. The ``websockets`` library answers the
server's ping frames automatically. ``on_candle`` must return quickly (enqueue only), because a slow reader
stops pong replies and Binance drops the connection after one minute.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any, Protocol

import structlog
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from app.core.clock import Clock, SystemClock
from app.core.resilience.backoff import BackoffPolicy
from app.market.candles import CandleValidationError, parse_ws_kline

if TYPE_CHECKING:
    from app.market.candles import Candle
    from app.market.timeframes import Timeframe

log = structlog.get_logger(__name__)

STABLE_CONNECTION_S = 60.0
_RECV_POLL_S = 1.0


class WsConnection(Protocol):
    async def recv(self) -> str | bytes: ...


WsConnect = Callable[[str], AbstractAsyncContextManager[WsConnection]]
CandleCallback = Callable[["Candle"], Awaitable[None]]
StatusCallback = Callable[[bool, str | None], Awaitable[None]]


def default_connect(url: str) -> AbstractAsyncContextManager[WsConnection]:
    return ws_connect(
        url, open_timeout=15, close_timeout=5, max_size=2**20, ping_interval=20, ping_timeout=20
    )


def stream_names(symbols: Iterable[str], timeframes: Iterable[Timeframe]) -> list[str]:
    timeframe_list = list(timeframes)
    return [f"{symbol.lower()}@kline_{tf.value}" for symbol in symbols for tf in timeframe_list]


class KlineStream:
    def __init__(
        self,
        *,
        ws_base: str,
        streams: list[str],
        silence_s: float = 60.0,
        max_age_s: float = 82_800.0,
        connect: WsConnect = default_connect,
        clock: Clock | None = None,
        backoff: BackoffPolicy | None = None,
    ) -> None:
        if not streams:
            raise ValueError("at least one stream is required")
        if len(streams) > 1024:
            raise ValueError("Binance allows at most 1024 streams per connection")
        self.url = f"{ws_base.rstrip('/')}/stream?streams={'/'.join(streams)}"
        self._stream_count = len(streams)
        self._silence_s = silence_s
        self._max_age_s = max_age_s
        self._connect = connect
        self._clock = clock or SystemClock()
        self._backoff = backoff or BackoffPolicy(base_s=1.0, cap_s=60.0, max_attempts=1_000_000)
        self._rng = random.Random()  # noqa: S311  # jitter only
        self.invalid_messages = 0

    async def run(
        self,
        stop: asyncio.Event,
        on_candle: CandleCallback,
        *,
        on_status: StatusCallback | None = None,
        on_tick: Callable[[], None] | None = None,
    ) -> None:
        tick = on_tick or (lambda: None)
        failures = 0
        while not stop.is_set():
            tick()
            connected_at: float | None = None
            reason = "closed by server"
            try:
                async with self._connect(self.url) as ws:
                    connected_at = self._clock.monotonic()
                    log.info("binance stream connected", streams=self._stream_count)
                    if on_status is not None:
                        await on_status(True, None)
                    reason = await self._receive(ws, stop, on_candle, tick, connected_at)
            except (OSError, TimeoutError, WebSocketException) as exc:
                reason = f"{type(exc).__name__}: {exc}"[:300]
            if stop.is_set():
                return

            if reason in ("server shutdown", "max connection age"):
                delay = 0.0
                failures = 0
            else:
                if connected_at is not None and self._clock.monotonic() - connected_at >= STABLE_CONNECTION_S:
                    failures = 0
                failures += 1
                delay = self._backoff.delay(min(failures, 10), self._rng)
            log.warning("binance stream disconnected", reason=reason, reconnect_in_s=round(delay, 1))
            if on_status is not None:
                await on_status(False, reason)
            await self._sleep(stop, delay, tick)

    async def _receive(
        self,
        ws: WsConnection,
        stop: asyncio.Event,
        on_candle: CandleCallback,
        tick: Callable[[], None],
        connected_at: float,
    ) -> str:
        last_message = self._clock.monotonic()
        while not stop.is_set():
            now = self._clock.monotonic()
            if now - connected_at >= self._max_age_s:
                return "max connection age"
            if now - last_message >= self._silence_s:
                return f"no message for {self._silence_s:.0f}s"
            try:
                # recv() is cancel-safe in websockets >= 13, so polling with a timeout loses no data.
                raw = await asyncio.wait_for(ws.recv(), timeout=_RECV_POLL_S)
            except TimeoutError:
                tick()
                continue
            last_message = self._clock.monotonic()
            tick()
            if await self._handle(raw, on_candle):
                return "server shutdown"
        return "stopping"

    async def _handle(self, raw: str | bytes, on_candle: CandleCallback) -> bool:
        """Process one message. Returns True when the server announced a shutdown."""
        message: Any = None
        try:
            message = json.loads(raw)
            data = message.get("data", message) if isinstance(message, dict) else None
            event = data.get("e") if isinstance(data, dict) else None
        except (ValueError, AttributeError):
            data, event = None, None
        if event == "serverShutdown":
            return True
        if event != "kline" or not isinstance(data, dict):
            if not (isinstance(message, dict) and "result" in message):  # subscription acks are fine
                self._invalid(f"unexpected message: {str(raw)[:120]}")
            return False
        try:
            candle, closed = parse_ws_kline(data)
        except CandleValidationError as exc:
            self._invalid(str(exc))
            return False
        if closed:
            await on_candle(candle)
        return False

    def _invalid(self, detail: str) -> None:
        self.invalid_messages += 1
        log.warning("invalid message on binance stream", detail=detail, total_invalid=self.invalid_messages)

    async def _sleep(self, stop: asyncio.Event, seconds: float, tick: Callable[[], None]) -> None:
        remaining = seconds
        while remaining > 0 and not stop.is_set():
            step = min(remaining, 5.0)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=step)
            remaining -= step
            tick()

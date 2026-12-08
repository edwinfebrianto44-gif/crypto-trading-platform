"""Binance combined WebSocket streams: klines and partial order books.

``CombinedStream`` owns the connection; subclasses only parse the ``data`` of each message:
- ``KlineStream``: every ``<symbol>@kline_<interval>`` stream; only closed candles are forwarded.
- ``BookStream``: every ``<symbol>@depth20@1000ms`` stream (top 20 levels per side, once per second).

One connection carries all streams of a kind (Binance allows 1024 per connection). It is replaced when:
- no message arrives for ``silence_s`` (dead connection; Binance pushes kline updates every 1-2 s),
- Binance announces ``serverShutdown``,
- the connection reaches ``max_age_s`` (Binance disconnects every connection at 24 hours).

Failed connections are retried with exponential backoff and jitter. The ``websockets`` library answers the
server's ping frames automatically. The item callback must return quickly (enqueue or store only), because
a slow reader stops pong replies and Binance drops the connection after one minute.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any, Protocol

import structlog
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from app.core.clock import Clock, SystemClock
from app.core.resilience.backoff import BackoffPolicy
from app.market.candles import Candle, parse_ws_kline
from app.market.orderbook import OrderBook, parse_depth

if TYPE_CHECKING:
    from app.market.timeframes import Timeframe

log = structlog.get_logger(__name__)

STABLE_CONNECTION_S = 60.0
_RECV_POLL_S = 1.0


class WsConnection(Protocol):
    async def recv(self) -> str | bytes: ...


WsConnect = Callable[[str], AbstractAsyncContextManager[WsConnection]]
ItemCallback = Callable[[Any], Awaitable[None]]
StatusCallback = Callable[[bool, str | None], Awaitable[None]]
BOOK_DEPTH_LEVELS = 20


def default_connect(url: str) -> AbstractAsyncContextManager[WsConnection]:
    return ws_connect(
        url, open_timeout=15, close_timeout=5, max_size=2**20, ping_interval=20, ping_timeout=20
    )


def stream_names(symbols: Iterable[str], timeframes: Iterable[Timeframe]) -> list[str]:
    timeframe_list = list(timeframes)
    return [f"{symbol.lower()}@kline_{tf.value}" for symbol in symbols for tf in timeframe_list]


def book_stream_names(symbols: Iterable[str]) -> list[str]:
    return [f"{symbol.lower()}@depth{BOOK_DEPTH_LEVELS}@1000ms" for symbol in symbols]


class CombinedStream(ABC):
    kind = "stream"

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

    @abstractmethod
    def _parse(self, stream: str, data: dict[str, Any]) -> Any | None:
        """Item to forward for one message, or None to skip it. Raises ``ValueError`` for invalid data."""

    async def run(
        self,
        stop: asyncio.Event,
        on_item: ItemCallback,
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
                    log.info("binance stream connected", stream_kind=self.kind, streams=self._stream_count)
                    if on_status is not None:
                        await on_status(True, None)
                    reason = await self._receive(ws, stop, on_item, tick, connected_at)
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
            log.warning(
                "binance stream disconnected",
                stream_kind=self.kind,
                reason=reason,
                reconnect_in_s=round(delay, 1),
            )
            if on_status is not None:
                await on_status(False, reason)
            await self._sleep(stop, delay, tick)

    async def _receive(
        self,
        ws: WsConnection,
        stop: asyncio.Event,
        on_item: ItemCallback,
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
            if await self._handle(raw, on_item):
                return "server shutdown"
        return "stopping"

    async def _handle(self, raw: str | bytes, on_item: ItemCallback) -> bool:
        """Process one message. Returns True when the server announced a shutdown."""
        try:
            message: Any = json.loads(raw)
        except ValueError:
            self._invalid(f"not json: {str(raw)[:120]}")
            return False
        if not isinstance(message, dict):
            self._invalid(f"unexpected message: {str(raw)[:120]}")
            return False
        if "result" in message:  # subscription acknowledgement
            return False
        data = message.get("data", message)
        if isinstance(data, dict) and data.get("e") == "serverShutdown":
            return True
        if not isinstance(data, dict):
            self._invalid(f"unexpected message: {str(raw)[:120]}")
            return False
        try:
            item = self._parse(str(message.get("stream", "")), data)
        except ValueError as exc:
            self._invalid(str(exc)[:300])
            return False
        if item is not None:
            await on_item(item)
        return False

    def _invalid(self, detail: str) -> None:
        self.invalid_messages += 1
        log.warning(
            "invalid message on binance stream",
            stream_kind=self.kind,
            detail=detail,
            total_invalid=self.invalid_messages,
        )

    async def _sleep(self, stop: asyncio.Event, seconds: float, tick: Callable[[], None]) -> None:
        remaining = seconds
        while remaining > 0 and not stop.is_set():
            step = min(remaining, 5.0)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=step)
            remaining -= step
            tick()


class KlineStream(CombinedStream):
    """Forwards closed candles (``Candle``)."""

    kind = "kline"

    def _parse(self, stream: str, data: dict[str, Any]) -> Candle | None:
        if data.get("e") != "kline":
            raise ValueError(f"unexpected message on {stream or 'stream'}: {str(data)[:120]}")
        candle, closed = parse_ws_kline(data)
        return candle if closed else None


class BookStream(CombinedStream):
    """Forwards every partial order book (``OrderBook``) of the subscribed symbols."""

    kind = "book"

    def __init__(self, *, symbols: Iterable[str], **kwargs: Any) -> None:
        symbol_list = [s.upper() for s in symbols]
        super().__init__(streams=book_stream_names(symbol_list), **kwargs)
        self._symbols = frozenset(symbol_list)

    def _parse(self, stream: str, data: dict[str, Any]) -> OrderBook:
        # Partial book payloads carry no symbol; it is part of the stream name.
        symbol = stream.split("@", 1)[0].upper()
        if symbol not in self._symbols:
            raise ValueError(f"book message for unexpected stream {stream!r}")
        return parse_depth(symbol, data)

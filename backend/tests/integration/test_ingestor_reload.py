"""M8 reload against the real database and a local fake WebSocket server: with UNIVERSE_ENABLED=true a
watchlist change restarts the kline and book streams with the new symbol set within the reload interval, an
unchanged watchlist restarts nothing; with UNIVERSE_ENABLED=false nothing is polled and nothing restarts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from websockets.asyncio.server import ServerConnection, serve

from app.core.clock import SystemClock
from app.core.config import IngestorSettings, UniverseSettings
from app.repositories.market import MarketRef
from app.repositories.universe import ensure_markets, set_watch_entry, watchlist_version
from app.services import ingestor as ingestor_module
from app.services.ingestor import IngestorService
from app.universe.watchlist import WatchEntry

pytestmark = pytest.mark.integration

# Everything but the two WebSocket readers and the writer waits for the stop (no REST, no Redis).
IDLE_LOOPS = (
    "_sync_loop",
    "_fx_loop",
    "_book_sample_loop",
    "_depth_loop",
    "_price_check_loop",
    "_idr_loop",
    "_discovery_loop",
)


class FakeBinanceWs:
    """Accepts every connection, records its path and keeps it open without sending data."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.open = 0

    async def handler(self, connection: ServerConnection) -> None:
        self.paths.append(connection.request.path if connection.request is not None else "")
        self.open += 1
        try:
            await connection.wait_closed()
        finally:
            self.open -= 1

    def kline_paths(self) -> list[str]:
        return [p for p in self.paths if "@kline_" in p]

    def book_paths(self) -> list[str]:
        return [p for p in self.paths if "@depth" in p]


class Watchdog:
    def register(self, name: str, max_silence_s: float) -> None: ...
    def beat(self, name: str) -> None: ...
    def unregister(self, name: str) -> None: ...


async def wait_until(condition: Any, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.05)


async def add_universe_asset(sessions: async_sessionmaker[AsyncSession], asset: str) -> None:
    async with sessions() as session, session.begin():
        asset_id = await ensure_markets(session, asset, idr_listed=False)
        await set_watch_entry(
            session,
            asset_id,
            WatchEntry(asset=asset, source="universe", pinned=False, active=True),
            now=datetime.now(UTC),
        )


async def run_service(
    monkeypatch: pytest.MonkeyPatch,
    sessions: async_sessionmaker[AsyncSession],
    universe: UniverseSettings,
    scenario: Any,
) -> tuple[FakeBinanceWs, list[str]]:
    for name in IDLE_LOOPS:

        async def idle(service: IngestorService, ctx: Any, *args: Any, **kwargs: Any) -> None:
            await ctx.stopping.wait()

        monkeypatch.setattr(IngestorService, name, idle)
    polls: list[str] = []

    async def counted(session: AsyncSession) -> str:
        polls.append("watchlist_version")
        return await watchlist_version(session)

    monkeypatch.setattr(ingestor_module, "watchlist_version", counted)
    fake = FakeBinanceWs()
    async with serve(fake.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = IngestorSettings(binance_ws_base=f"ws://127.0.0.1:{port}", fx_enabled=False)
        ctx = SimpleNamespace(
            session_factory=sessions,
            redis=SimpleNamespace(register_script=lambda script: None),
            clock=SystemClock(),
            watchdog=Watchdog(),
            stopping=asyncio.Event(),
            settings=SimpleNamespace(
                runtime=SimpleNamespace(watchdog_max_silence_s=120.0, watchlist_file=Path("unused.yaml"))
            ),
            publisher=SimpleNamespace(),
            service_name="ingestor",
        )
        task = asyncio.create_task(IngestorService(settings, universe).run(ctx))  # type: ignore[arg-type]
        try:
            await wait_until(lambda: len(fake.kline_paths()) == 1 and len(fake.book_paths()) == 1)
            await scenario(fake)
        finally:
            ctx.stopping.set()
            await asyncio.wait_for(task, timeout=15)
    return fake, polls


async def test_watchlist_change_restarts_the_streams(
    monkeypatch: pytest.MonkeyPatch, sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    universe = UniverseSettings.model_construct(enabled=True, reload_interval_s=0.2)

    async def scenario(fake: FakeBinanceWs) -> None:
        assert "zecusdt" not in fake.kline_paths()[0]
        assert "btcusdt@kline_1m" in fake.kline_paths()[0]
        # Unchanged watchlist: several polls, no new connection.
        await asyncio.sleep(1.0)
        assert len(fake.paths) == 2
        await add_universe_asset(sessions, "ZEC")
        # Restarted within the interval (plus connect time) with the new symbol set.
        await wait_until(lambda: len(fake.kline_paths()) == 2 and len(fake.book_paths()) == 2, timeout=5.0)
        assert "zecusdt@kline_1m" in fake.kline_paths()[1]
        assert "zecusdt@depth20@1000ms" in fake.book_paths()[1]
        await wait_until(lambda: fake.open == 2)  # the old connections were closed
        await asyncio.sleep(1.0)
        assert len(fake.paths) == 4  # nothing restarts again while the watchlist stays the same

    _, polls = await run_service(monkeypatch, sessions, universe, scenario)
    assert len(polls) >= 5


async def test_reload_disabled_polls_nothing_and_restarts_nothing(
    monkeypatch: pytest.MonkeyPatch, sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    async def scenario(fake: FakeBinanceWs) -> None:
        await add_universe_asset(sessions, "ZEC")
        await asyncio.sleep(1.5)
        assert len(fake.paths) == 2
        assert all("zecusdt" not in path for path in fake.paths)

    _, polls = await run_service(monkeypatch, sessions, UniverseSettings(enabled=False), scenario)
    assert polls == []

"""M8 discovery and /watchlist against the real database: recorded Binance fixtures (tests/unit/data/universe,
15 Dec 2026) -> universe_snapshots -> watchlist rows, and the /watchlist flows (WatchlistCommands)."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import UniverseSettings
from app.models import Market, PendingAction, UniverseSnapshot
from app.repositories.market import MarketRef, active_markets
from app.repositories.universe import watch_entries, watchlist_version
from app.universe.commands import WatchlistCommands
from app.universe.discovery import first_open_from_klines
from app.universe.filters import load_rules
from app.universe.runner import UniverseDiscovery

pytestmark = pytest.mark.integration

DATA = Path(__file__).resolve().parents[1] / "unit" / "data" / "universe"
UNIVERSE_FILE = next(
    (
        p / "config" / "universe.yaml"
        for p in Path(__file__).resolve().parents[2:4]
        if (p / "config" / "universe.yaml").is_file()
    ),
    Path(__file__).resolve().parents[3] / "config" / "universe.yaml",
)
NOW = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)  # 07:00 WIB on the recording date
SEED = frozenset({"BTC", "ETH", "SOL", "BNB", "XRP"})


@cache
def _load(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


class FixtureRest:
    def __init__(self) -> None:
        self.first_calls: list[str] = []

    async def exchange_info(self) -> Any:
        return _load("binance_exchange_info.json")

    async def ticker_24hr(self) -> Any:
        return _load("binance_ticker_24hr.json")

    async def book_ticker(self) -> Any:
        return _load("binance_book_ticker.json")

    async def first_daily_open(self, symbol: str) -> int | None:
        self.first_calls.append(symbol)
        body = _load("binance_first_klines.json").get(symbol)
        return None if body is None else first_open_from_klines(body)


def discovery(
    sessions: async_sessionmaker[AsyncSession], **rules: Any
) -> tuple[UniverseDiscovery, FixtureRest]:
    rest = FixtureRest()
    found = replace(load_rules(UNIVERSE_FILE, UniverseSettings()), **rules)
    return UniverseDiscovery(sessions, FakeClock(NOW), rest, found, seed=SEED), rest


async def sources(sessions: async_sessionmaker[AsyncSession]) -> dict[str, tuple[str, bool, bool]]:
    async with sessions() as session:
        return {e.asset: (e.source, e.pinned, e.active) for e in await watch_entries(session)}


async def test_discovery_snapshot_and_watchlist(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    async with sessions() as session:
        before = await watchlist_version(session)
    runner, rest = discovery(sessions)

    dry = await runner.run_once(apply=False)
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(UniverseSnapshot)) == 0
        assert await watchlist_version(session) == before
    assert rest.first_calls  # listing age needs the first 1d kline

    candidates = await runner.run_once(apply=True)
    assert [c.asset for c in candidates] == [c.asset for c in dry]
    included = {c.asset for c in candidates if c.included}
    assert included >= SEED
    assert "ZEC" in included
    assert "ADA" not in included
    async with sessions() as session:
        stored = await session.scalar(select(func.count()).select_from(UniverseSnapshot))
        assert stored == len(candidates)
        assert await watchlist_version(session) != before
        zec = (await session.execute(select(Market).where(Market.exchange_symbol == "ZECUSDT"))).scalar_one()
        assert zec.is_primary
        assert zec.exchange == "binance"
        assert zec.quote == "USDT"
        watched = {m.asset for m in await active_markets(session, "binance")}
    assert watched == included
    rows = await sources(sessions)
    assert all(rows[a] == ("seed", False, True) for a in SEED)  # seed rows keep their source
    assert rows["ZEC"] == ("universe", False, True)

    # The next day only the top 5 by volume: universe rows that dropped out are switched off, seed rows stay.
    smaller, _ = discovery(sessions, top_n=5)
    await smaller.run_once(apply=True)
    rows = await sources(sessions)
    assert all(rows[a][2] for a in SEED)
    top5 = {c.asset for c in candidates if c.rank is not None and c.rank <= 5}
    for asset, (source, _pinned, active) in rows.items():
        if source == "universe":
            assert active == (asset in top5), asset
    assert not rows["NEAR"][2]  # rank 8, universe only


async def test_watchlist_commands(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    runner, _ = discovery(sessions, top_n=5)
    await runner.run_once(apply=True)  # snapshot: NEAR and ADA known, not watched
    commands = WatchlistCommands(seed=SEED)
    update = SimpleNamespace(update_id=7)

    async def handle(args: str) -> Any:
        async with sessions() as session, session.begin():
            return await commands.handle(session, args, update, NOW)  # type: ignore[arg-type]

    listed = await handle("")
    assert listed.reply.data["action"] == "list"
    assert {e["asset"] for e in listed.reply.data["entries"]} >= SEED

    added = await handle("tambah near")
    assert (added.reply.data["action"], added.reply.data["asset"]) == ("added", "NEAR")
    assert (await sources(sessions))["NEAR"] == ("user", True, True)
    assert (await handle("tambah NEAR")).reply.data["reason"] == "already_listed"
    assert (await handle("tambah FOOBAR")).reply.data["reason"] == "unknown_asset"
    assert (await handle("tambah b@d")).reply.data["reason"] == "invalid_asset"
    assert (await handle("hapus BTC")).reply.data["reason"] == "not_user_entry"
    assert (await handle("hapus ADA")).reply.data["reason"] == "not_listed"
    assert (await handle("ganti BTC")).reply.data["reason"] == "usage"

    asked = await handle("hapus NEAR")
    assert asked.reply.data["action"] == "confirm_remove"
    ((yes, no),) = asked.reply.buttons
    assert yes.text == "✅ Ya, hapus"
    assert no.text == "❌ Batal"
    pending_id = yes.data.split(":", 1)[1]

    async def press(choice: str, at: datetime = NOW) -> Any:
        async with sessions() as session, session.begin():
            pending = await session.get(PendingAction, uuid.UUID(pending_id), with_for_update=True)
            assert pending is not None
            assert pending.kind == "watchlist_change"
            return await commands.button(session, pending, choice, at)

    removed = await press("ok", NOW + timedelta(minutes=1))
    assert removed.reply.data["action"] == "removed"
    assert removed.keyboard == ()
    rows = await sources(sessions)
    assert rows["NEAR"][2] is False  # no other reason: switched off
    again = await press("ok", NOW + timedelta(minutes=2))  # double press
    assert again.reply.data["reason"] == "expired"
    assert again.outcome == "watchlist_stale"
    assert (await sources(sessions))["NEAR"][2] is False

    # Cancel and expiry leave the user entry.
    await handle("tambah NEAR")
    asked = await handle("hapus NEAR")
    pending_id = asked.reply.buttons[0][0].data.split(":", 1)[1]
    cancelled = await press("no")
    assert cancelled.reply.data["reason"] == "cancelled"
    assert (await sources(sessions))["NEAR"] == ("user", True, True)
    asked = await handle("hapus NEAR")
    pending_id = asked.reply.buttons[0][0].data.split(":", 1)[1]
    late = await press("ok", NOW + timedelta(minutes=11))
    assert late.reply.data["reason"] == "expired"
    assert late.outcome == "watchlist_expired"
    assert (await sources(sessions))["NEAR"] == ("user", True, True)

    # A user entry of a universe asset falls back to "universe" (ZEC is rank 4).
    await handle("tambah ZEC")
    asked = await handle("hapus ZEC")
    pending_id = asked.reply.buttons[0][0].data.split(":", 1)[1]
    await press("ok")
    assert (await sources(sessions))["ZEC"] == ("universe", False, True)

    # A seed asset the user added falls back to its seed reason: protected assets are never switched off.
    await handle("tambah BTC")
    assert (await sources(sessions))["BTC"] == ("user", True, True)
    asked = await handle("hapus BTC")
    pending_id = asked.reply.buttons[0][0].data.split(":", 1)[1]
    await press("ok")
    assert (await sources(sessions))["BTC"] == ("seed", False, True)

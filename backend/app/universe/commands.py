"""``/watchlist`` (M8, SPEC §B.7) and the CLI commands ``universe-discover`` and ``opportunity-replay``.

/watchlist                 list by source (``reply_watchlist``)
/watchlist tambah <ASET>   user entry (``source=user``, ``pinned``) when a Binance ``<ASET>USDT`` market is in
                           ``markets`` or in the latest snapshot, else "aset belum dikenal"
/watchlist hapus <ASET>    only user entries; asks with [✅ Ya, hapus] [❌ Batal] (``pending_actions`` kind
                           ``watchlist_change``, 10 minutes). The row falls back to its next reason (holding,
                           seed, paper run, universe) or is switched off without one; protected assets stay.

universe-discover   one discovery run (``--apply``: store the snapshot and apply the watchlist plan)
opportunity-replay  the stored ``ta20`` pattern rows of the last days through the scanner (``--store``:
                    record opportunities with the current IDR price; no report is sent)
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx

from app.connectors.binance.rest import BinanceRestClient, is_binance_failure
from app.core.clock import SystemClock
from app.core.config import (
    DatabaseSettings,
    IngestorSettings,
    OpportunitySettings,
    RuntimeSettings,
    UniverseSettings,
    load_settings,
)
from app.core.db import create_engine, create_session_factory
from app.core.resilience.circuit_breaker import CircuitBreaker, InMemoryCircuitStore
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.notifier.messages import NotificationKind
from app.opportunity.grade import grade
from app.opportunity.runner import OpportunityRunner, setup_input
from app.opportunity.scanner import eligible
from app.portfolio import store
from app.repositories.market import active_markets
from app.repositories.opportunities import live_net_returns
from app.repositories.research import latest_stats
from app.repositories.ta import recent_ta_signals
from app.repositories.universe import (
    binance_market_exists,
    ensure_markets,
    holding_assets,
    latest_snapshot,
    paper_run_assets,
    set_watch_entry,
    watch_entries,
)
from app.research.outcomes import degraded
from app.schemas.watchlist import load_watchlist
from app.telegram.router import Button, ReplyPlan
from app.universe.discovery import BINANCE
from app.universe.filters import ASSET_SYMBOL, load_rules
from app.universe.runner import UniverseDiscovery
from app.universe.watchlist import WatchEntry, remove_user_entry

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models import PendingAction
    from app.portfolio.bot import Handled
    from app.telegram.updates import IncomingUpdate

PENDING_KIND = "watchlist_change"
CONFIRM_S = 600.0
EXCHANGE = "binance"
# CLI weight budget per minute (the ingestor keeps its own 600); one discovery needs about 104 + 2 per pair.
_CLI_WEIGHT_PER_MINUTE = 300


def _handled(
    data: dict[str, Any],
    outcome: str,
    *,
    buttons: tuple[tuple[Button, ...], ...] = (),
    callback_text: str | None = None,
    keyboard: tuple[tuple[Button, ...], ...] | None = None,
) -> Handled:
    # Imported here: app.portfolio.bot imports this module for its dispatch.
    from app.portfolio.bot import Handled

    return Handled(
        ReplyPlan(NotificationKind.REPLY_WATCHLIST, data, buttons=buttons), outcome, callback_text, keyboard
    )


def _data(
    action: str, entries: list[dict[str, Any]], *, asset: str | None = None, reason: str | None = None
) -> dict[str, Any]:
    return {"action": action, "entries": entries, "asset": asset, "reason": reason}


class WatchlistCommands:
    """``seed``: assets of ``config/watchlist.yaml``, the fallback reason after ``hapus`` (None: read from
    ``RUNTIME_WATCHLIST_FILE`` on first use, so a seed asset added by the user is never switched off)."""

    def __init__(self, *, seed: frozenset[str] | None = None) -> None:
        self._seed = seed

    @property
    def seed(self) -> frozenset[str]:
        if self._seed is None:
            self._seed = seed_assets(load_settings(RuntimeSettings))
        return self._seed

    async def handle(
        self, session: AsyncSession, args: str, update: IncomingUpdate, now: datetime
    ) -> Handled:
        words = args.split()
        if not words or (len(words) == 1 and words[0].lower() in ("list", "daftar")):
            return _handled(_data("list", await self._entries(session)), "watchlist_list")
        op = words[0].lower()
        if op not in ("tambah", "hapus") or len(words) != 2:
            return _handled(_data("problem", [], reason="usage"), "watchlist_usage")
        asset = words[1].upper()
        if not ASSET_SYMBOL.fullmatch(asset):
            return _handled(
                _data("problem", [], asset=asset[:16], reason="invalid_asset"), "watchlist_invalid"
            )
        if op == "tambah":
            return await self._add(session, asset, now)
        return await self._ask_remove(session, asset, update, now)

    async def button(
        self, session: AsyncSession, pending: PendingAction, choice: str, now: datetime
    ) -> Handled:
        """[✅ Ya, hapus] (``ok``) or [❌ Batal] (``no``) of a ``watchlist_change`` question."""
        asset = str(pending.payload.get("asset") or "")
        if pending.status != "pending":
            return _handled(
                _data("problem", [], asset=asset, reason="expired"),
                "watchlist_stale",
                callback_text="Tombol ini sudah tidak berlaku",
                keyboard=(),
            )
        if pending.expires_at <= now:
            store.resolve_pending(pending, status="expired", now=now, result={"by": "button"})
            return _handled(
                _data("problem", [], asset=asset, reason="expired"),
                "watchlist_expired",
                callback_text="Tombol ini sudah kedaluwarsa",
                keyboard=(),
            )
        if choice != "ok":
            store.resolve_pending(pending, status="cancelled", now=now, result={"by": "button"})
            return _handled(
                _data("problem", [], asset=asset, reason="cancelled"),
                "watchlist_cancelled",
                callback_text="Dibatalkan",
                keyboard=(),
            )
        rows = {entry.asset: entry for entry in await watch_entries(session, lock=True)}
        entry = rows.get(asset)
        if entry is None or not (entry.active and entry.source == "user"):
            store.resolve_pending(pending, status="cancelled", now=now, result={"by": "not_user_entry"})
            return _handled(
                _data("problem", [], asset=asset, reason="not_user_entry"),
                "watchlist_not_user_entry",
                callback_text="Bukan entri pengguna",
                keyboard=(),
            )
        snapshot = await latest_snapshot(session)
        after = remove_user_entry(
            entry,
            universe=frozenset(row.asset_symbol for row in snapshot if row.included),
            holdings=await holding_assets(session),
            seed=self.seed,
            protected=await paper_run_assets(session),
        )
        asset_id = await ensure_markets(session, asset, idr_listed=False)
        await set_watch_entry(session, asset_id, after, now=now)
        store.resolve_pending(pending, status="confirmed", now=now, result={"source": after.source})
        return _handled(
            _data("removed", await self._entries(session), asset=asset),
            "watchlist_removed",
            callback_text="Dihapus",
            keyboard=(),
        )

    async def _entries(self, session: AsyncSession) -> list[dict[str, Any]]:
        ranks = {row.asset_symbol: row.rank for row in await latest_snapshot(session) if row.included}
        return [
            {"asset": entry.asset, "source": entry.source, "rank": ranks.get(entry.asset)}
            for entry in await watch_entries(session)
            if entry.active
        ]

    async def _add(self, session: AsyncSession, asset: str, now: datetime) -> Handled:
        rows = {entry.asset: entry for entry in await watch_entries(session, lock=True)}
        current = rows.get(asset)
        if current is not None and current.active and current.source == "user":
            return _handled(_data("problem", [], asset=asset, reason="already_listed"), "watchlist_already")
        in_snapshot = any(
            row.exchange_symbol == f"{asset}USDT" for row in await latest_snapshot(session, BINANCE)
        )
        if not (in_snapshot or await binance_market_exists(session, asset)):
            return _handled(_data("problem", [], asset=asset, reason="unknown_asset"), "watchlist_unknown")
        asset_id = await ensure_markets(session, asset, idr_listed=False)
        await set_watch_entry(
            session, asset_id, WatchEntry(asset=asset, source="user", pinned=True, active=True), now=now
        )
        return _handled(_data("added", await self._entries(session), asset=asset), "watchlist_added")

    async def _ask_remove(
        self, session: AsyncSession, asset: str, update: IncomingUpdate, now: datetime
    ) -> Handled:
        entry = {e.asset: e for e in await watch_entries(session)}.get(asset)
        if entry is None or not entry.active:
            return _handled(_data("problem", [], asset=asset, reason="not_listed"), "watchlist_not_listed")
        if entry.source != "user":
            return _handled(
                _data("problem", [], asset=asset, reason="not_user_entry"), "watchlist_not_user_entry"
            )
        pending = await store.create_pending(
            session,
            kind=PENDING_KIND,
            payload={"op": "remove", "asset": asset},
            expires_at=now + timedelta(seconds=CONFIRM_S),
            source_update_id=update.update_id,
        )
        buttons = ((Button("✅ Ya, hapus", f"ok:{pending.id}"), Button("❌ Batal", f"no:{pending.id}")),)
        return _handled(
            _data("confirm_remove", await self._entries(session), asset=asset),
            "watchlist_confirm_remove",
            buttons=buttons,
        )


# --------------------------------------------------------------------------- CLI


def seed_assets(runtime: RuntimeSettings) -> frozenset[str]:
    return frozenset(asset.symbol for asset in load_watchlist(runtime.watchlist_file).assets)


def _rest(http: httpx.AsyncClient, settings: IngestorSettings, clock: SystemClock) -> BinanceRestClient:
    return BinanceRestClient(
        http,
        base_url=settings.binance_rest_base,
        weight_bucket=TokenBucket(
            "binance.rest.weight.cli",
            InMemoryBucketStore(),
            TokenBucketConfig(capacity=_CLI_WEIGHT_PER_MINUTE, refill_per_s=_CLI_WEIGHT_PER_MINUTE / 60),
            clock=clock,
        ),
        breaker=CircuitBreaker(
            "binance.rest.cli", InMemoryCircuitStore(), clock=clock, is_failure=is_binance_failure
        ),
    )


async def universe_discover(apply: bool = False) -> int:
    """One discovery run; prints the included pairs and the first failed filter counts."""
    universe = load_settings(UniverseSettings)
    rules = load_rules(universe.file, universe)
    seed = seed_assets(load_settings(RuntimeSettings))
    clock = SystemClock()
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as http:
            discovery = UniverseDiscovery(
                create_session_factory(engine),
                clock,
                _rest(http, load_settings(IngestorSettings), clock),
                rules,
                seed=seed,
            )
            candidates = await discovery.run_once(apply=apply)
    finally:
        await engine.dispose()
    included = [c for c in candidates if c.included]
    print(f"Universe discovery: {len(candidates)} USDT pairs evaluated, {len(included)} included")
    for c in included:
        volume = "?" if c.quote_volume_usd is None else f"{c.quote_volume_usd / 1e6:,.1f}M"
        print(f"  {c.rank or '-':>3} {c.asset:10} {volume:>12}  {','.join(c.filters_failed) or 'ok'}")
    failures = Counter(c.filters_failed[0] for c in candidates if c.filters_failed)
    for name, count in sorted(failures.items()):
        print(f"  filter {name:16} {count:5}")
    print("Applied (snapshot stored, watchlist updated)." if apply else "Dry run: nothing stored (--apply).")
    return 0


async def opportunity_replay(days: float = 7.0, assets: Sequence[str] = (), store_rows: bool = False) -> int:
    """Stored ``ta20`` pattern rows of the last ``days`` through the scanner; prints eligible setups and
    grades. ``store_rows``: record them through ``OpportunityRunner`` (current IDR price, no report)."""
    settings = load_settings(OpportunitySettings)
    timeframes = frozenset(tf.value for tf in settings.timeframe_list)
    wanted = {asset.upper() for asset in assets}
    clock = SystemClock()
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    counts: Counter[tuple[str, str]] = Counter()
    stored = 0
    try:
        sessions = create_session_factory(engine)
        runner = OpportunityRunner(sessions, clock, settings)
        since_ms = int((time.time() - days * 86_400) * 1000)
        async with sessions() as session:
            markets = [m for m in await active_markets(session, EXCHANGE) if not wanted or m.asset in wanted]
        for market in markets:
            async with sessions() as session:
                rows = await recent_ta_signals(
                    session, since_ms=since_ms, market_id=market.market_id, prefix="pattern.", limit=10_000
                )
                picked = []
                for row in reversed(rows):
                    setup = setup_input(market, row, idr_factor=Decimal(1))
                    if setup is None or not eligible(setup, timeframes=timeframes):
                        continue
                    stat = await latest_stats(
                        session, name=row.name, timeframe=row.timeframe, detector_version=row.detector_version
                    )
                    live = stat is not None and stat.passes_claim_rule
                    if live:
                        live = degraded(
                            await live_net_returns(
                                session,
                                name=row.name,
                                timeframe=row.timeframe,
                                detector_version=row.detector_version,
                            )
                        )
                    counts[(row.timeframe, grade(stat, live_degraded=live))] += 1
                    picked.append(row)
            if store_rows and picked:
                stored += await runner.on_signals(market, picked)
    finally:
        await engine.dispose()
    print(f"Opportunity replay (shadow, nothing is sent): last {days:g} days, {len(markets)} markets")
    if not counts:
        print("No eligible setups.")
        return 0
    for (timeframe, evidence_grade), count in sorted(counts.items()):
        print(f"  {timeframe:>4} grade {evidence_grade} {count:6}")
    if store_rows:
        print(f"Stored {stored} new opportunities.")
    return 0

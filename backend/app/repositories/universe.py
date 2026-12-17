"""Universe snapshots and the dynamic watchlist in the database (M8, SPEC §B.7).

``watchlist_version`` is the reload signal: ingestor and analysis poll it and reload their markets when it
changes. ``apply_watch_plan`` writes one ``app.universe.watchlist.WatchPlan`` in the caller's transaction:
new assets get their markets (Binance ``<ASSET>USDT``, primary when the asset has no primary yet; Indodax
``<ASSET>IDR`` when listed), rows are (re)activated, switched off (``is_active=false``, ``removed_at``) or get
a new source.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models import Asset, Market, PortfolioPosition, UniverseSnapshot, WatchlistItem
from app.paper.store import active_run
from app.universe.discovery import BINANCE, INDODAX, indodax_symbol
from app.universe.watchlist import WatchEntry, WatchPlan, watchlist_digest

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.universe.discovery import Candidate

USDT = "USDT"
IDR = "IDR"


async def watchlist_version(session: AsyncSession) -> str:
    """SHA-256 of the sorted active ``(market_id, exchange_symbol)`` list of watched assets (any exchange)."""
    rows = await session.execute(
        select(Market.id, Market.exchange_symbol)
        .join(Asset, Asset.id == Market.asset_id)
        .join(WatchlistItem, WatchlistItem.asset_id == Asset.id)
        .where(Market.is_active.is_(True), Asset.is_active.is_(True), WatchlistItem.is_active.is_(True))
    )
    return watchlist_digest((int(row.id), str(row.exchange_symbol)) for row in rows)


async def watch_entries(session: AsyncSession, *, lock: bool = False) -> list[WatchEntry]:
    """Every watchlist row (active or not) as a ``WatchEntry``, by asset."""
    stmt = (
        select(Asset.symbol, WatchlistItem.source, WatchlistItem.pinned, WatchlistItem.is_active)
        .join(Asset, Asset.id == WatchlistItem.asset_id)
        .order_by(Asset.symbol)
    )
    if lock:
        stmt = stmt.with_for_update(of=WatchlistItem)
    return [
        WatchEntry(asset=row.symbol, source=row.source, pinned=row.pinned, active=row.is_active)
        for row in await session.execute(stmt)
    ]


async def holding_assets(session: AsyncSession) -> frozenset[str]:
    """Assets with an open position in any portfolio."""
    rows = await session.execute(
        select(PortfolioPosition.asset_symbol).where(PortfolioPosition.status == "open").distinct()
    )
    return frozenset(str(symbol) for symbol in rows.scalars())


async def paper_run_assets(session: AsyncSession) -> frozenset[str]:
    """Assets of the active forward paper run (never removed from the watchlist while it runs)."""
    run = await active_run(session)
    return frozenset(run.assets or ()) if run is not None else frozenset()


async def latest_snapshot_date(session: AsyncSession, venue: str = BINANCE) -> date | None:
    value = await session.scalar(
        select(func.max(UniverseSnapshot.snapshot_date)).where(UniverseSnapshot.venue == venue)
    )
    return value if isinstance(value, date) else None


async def latest_snapshot(session: AsyncSession, venue: str = BINANCE) -> list[UniverseSnapshot]:
    """The rows of the newest snapshot day of ``venue``, ranked ones first."""
    day = await latest_snapshot_date(session, venue)
    if day is None:
        return []
    stmt = (
        select(UniverseSnapshot)
        .where(UniverseSnapshot.snapshot_date == day, UniverseSnapshot.venue == venue)
        .order_by(UniverseSnapshot.rank.asc().nulls_last(), UniverseSnapshot.asset_symbol)
    )
    return list((await session.execute(stmt)).scalars())


async def store_snapshot(session: AsyncSession, snapshot_date: date, candidates: Sequence[Candidate]) -> int:
    """Upsert one row per candidate (a second run on the same day overwrites that day's rows)."""
    if not candidates:
        return 0
    rows = [
        {
            "snapshot_date": snapshot_date,
            "venue": c.venue,
            "asset_symbol": c.asset,
            "exchange_symbol": c.exchange_symbol,
            "rank": c.rank,
            "quote_volume_usd": c.quote_volume_usd,
            "spread_bps": c.spread_bps,
            "listing_age_days": c.listing_age_days,
            "filters_failed": list(c.filters_failed),
            "included": c.included,
        }
        for c in candidates
    ]
    stmt = insert(UniverseSnapshot).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            UniverseSnapshot.snapshot_date,
            UniverseSnapshot.venue,
            UniverseSnapshot.asset_symbol,
        ],
        set_={
            key: stmt.excluded[key]
            for key in (
                "exchange_symbol",
                "rank",
                "quote_volume_usd",
                "spread_bps",
                "listing_age_days",
                "filters_failed",
                "included",
            )
        },
    )
    await session.execute(stmt)
    return len(rows)


async def binance_market_exists(session: AsyncSession, asset: str) -> bool:
    """A Binance ``<ASSET>USDT`` market in ``markets`` (active or not)."""
    found = await session.scalar(
        select(Market.id).where(Market.exchange == BINANCE, Market.exchange_symbol == f"{asset}{USDT}")
    )
    return found is not None


async def ensure_markets(session: AsyncSession, asset: str, *, idr_listed: bool) -> int:
    """Create (or keep) the asset and its markets; returns the asset id. Existing rows are not changed,
    except that a Binance market without a primary market on its asset becomes primary."""
    await session.execute(
        insert(Asset).values(symbol=asset, name=asset).on_conflict_do_nothing(index_elements=[Asset.symbol])
    )
    asset_id = int((await session.execute(select(Asset.id).where(Asset.symbol == asset))).scalar_one())
    has_primary = await session.scalar(
        select(Market.id).where(Market.asset_id == asset_id, Market.is_primary.is_(True))
    )
    wanted = [(BINANCE, f"{asset}{USDT}", USDT, has_primary is None)]
    if idr_listed:
        wanted.append((INDODAX, indodax_symbol(asset), IDR, False))
    for exchange, symbol, quote, primary in wanted:
        await session.execute(
            insert(Market)
            .values(
                asset_id=asset_id,
                exchange=exchange,
                exchange_symbol=symbol,
                base=asset,
                quote=quote,
                is_primary=primary,
            )
            .on_conflict_do_nothing(index_elements=[Market.exchange, Market.exchange_symbol])
        )
    return asset_id


async def set_watch_entry(session: AsyncSession, asset_id: int, entry: WatchEntry, *, now: datetime) -> None:
    """Upsert the watchlist row of ``asset_id`` to ``entry`` (one row per asset)."""
    values = {
        "source": entry.source,
        "pinned": entry.pinned,
        "is_active": entry.active,
        "removed_at": None if entry.active else now,
        "updated_at": now,
    }
    await session.execute(
        insert(WatchlistItem)
        .values(asset_id=asset_id, **values)
        .on_conflict_do_update(index_elements=[WatchlistItem.asset_id], set_=values)
    )


async def apply_watch_plan(
    session: AsyncSession, plan: WatchPlan, *, now: datetime, idr_listed: Collection[str] = ()
) -> None:
    """Write ``plan`` in the caller's transaction (see the module docstring)."""
    for entry in (*plan.activate, *plan.update_source):
        asset_id = await ensure_markets(session, entry.asset, idr_listed=entry.asset in idr_listed)
        await set_watch_entry(session, asset_id, entry, now=now)
    if plan.deactivate:
        await session.execute(
            update(WatchlistItem)
            .where(
                WatchlistItem.asset_id.in_(select(Asset.id).where(Asset.symbol.in_(plan.deactivate))),
                WatchlistItem.is_active.is_(True),
            )
            .values(is_active=False, removed_at=now, updated_at=now)
        )


async def asset_ids(session: AsyncSession, assets: Iterable[str]) -> Mapping[str, int]:
    wanted = sorted(set(assets))
    if not wanted:
        return {}
    rows = await session.execute(select(Asset.symbol, Asset.id).where(Asset.symbol.in_(wanted)))
    return {str(row.symbol): int(row.id) for row in rows}

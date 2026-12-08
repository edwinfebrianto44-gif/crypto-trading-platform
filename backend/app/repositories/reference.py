"""Seed reference data from the watchlist file.

Seeding inserts new rows and refreshes metadata (names, CoinGecko IDs, primary market). It never deletes
rows and never changes ``is_active``, so assets switched off at runtime stay off after a re-seed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from app.models import Asset, Market, WatchlistItem

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.schemas.watchlist import WatchlistSpec


@dataclass(frozen=True, slots=True)
class SeedResult:
    assets: int
    markets: int
    watchlist_added: int


async def seed_watchlist(session: AsyncSession, spec: WatchlistSpec) -> SeedResult:
    markets_upserted = 0
    watchlist_added = 0
    for asset in spec.assets:
        asset_stmt = (
            insert(Asset)
            .values(symbol=asset.symbol, name=asset.name, coingecko_id=asset.coingecko_id)
            .on_conflict_do_update(
                index_elements=[Asset.symbol],
                set_={"name": asset.name, "coingecko_id": asset.coingecko_id, "updated_at": func.now()},
            )
            .returning(Asset.id)
        )
        asset_id = (await session.execute(asset_stmt)).scalar_one()

        # Clear the old primary first so the partial unique index allows switching primaries.
        await session.execute(
            update(Market)
            .where(Market.asset_id == asset_id, Market.is_primary.is_(True))
            .values(is_primary=False, updated_at=func.now())
        )
        for market in asset.markets:
            market_stmt = (
                insert(Market)
                .values(
                    asset_id=asset_id,
                    exchange=market.exchange,
                    exchange_symbol=market.exchange_symbol,
                    base=asset.symbol,
                    quote=market.quote,
                    is_primary=market.primary,
                )
                .on_conflict_do_update(
                    index_elements=[Market.exchange, Market.exchange_symbol],
                    set_={
                        "asset_id": asset_id,
                        "base": asset.symbol,
                        "quote": market.quote,
                        "is_primary": market.primary,
                        "updated_at": func.now(),
                    },
                )
            )
            await session.execute(market_stmt)
            markets_upserted += 1

        watch_stmt = (
            insert(WatchlistItem)
            .values(asset_id=asset_id)
            .on_conflict_do_nothing(index_elements=[WatchlistItem.asset_id])
            .returning(WatchlistItem.id)
        )
        if (await session.execute(watch_stmt)).scalar_one_or_none() is not None:
            watchlist_added += 1

    return SeedResult(assets=len(spec.assets), markets=markets_upserted, watchlist_added=watchlist_added)

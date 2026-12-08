"""Migrations, TimescaleDB objects, role privileges, model/migration drift, and watchlist seeding."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import DatabaseSettings
from app.core.db import create_engine
from app.models import Asset, Base, Market, WatchlistItem
from app.repositories.reference import seed_watchlist
from app.schemas.watchlist import WatchlistSpec, load_watchlist
from tests.conftest import WATCHLIST_FILE
from tests.integration.conftest import run_alembic

pytestmark = pytest.mark.integration


async def test_system_events_is_a_hypertable_with_retention(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        hypertables = (
            (
                await connection.execute(
                    text("SELECT hypertable_name FROM timescaledb_information.hypertables")
                )
            )
            .scalars()
            .all()
        )
        retention = (
            await connection.execute(
                text(
                    "SELECT config->>'drop_after' FROM timescaledb_information.jobs "
                    "WHERE proc_name = 'policy_retention' AND hypertable_name = 'system_events'"
                )
            )
        ).scalar_one()
    assert "system_events" in hypertables
    assert retention == "90 days"


async def test_models_match_migrated_columns(engine: AsyncEngine) -> None:
    """Hand-written migrations must stay in sync with the SQLAlchemy models."""
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
                    "WHERE table_schema = 'public'"
                )
            )
        ).all()
    database = {(r.table_name, r.column_name): r.is_nullable == "YES" for r in rows}
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            assert (table.name, column.name) in database, f"{table.name}.{column.name} missing in database"
            assert database[(table.name, column.name)] == column.nullable, (
                f"{table.name}.{column.name} nullability"
            )
    model_columns = {(t.name, c.name) for t in Base.metadata.sorted_tables for c in t.columns}
    extra = {key for key in database if key[0] in Base.metadata.tables and key not in model_columns}
    assert not extra, f"columns in database but not in models: {sorted(extra)}"


async def test_app_role_can_write_data_but_not_change_schema(migrated_database: DatabaseSettings) -> None:
    app_settings = DatabaseSettings(
        host=migrated_database.host,
        port=migrated_database.port,
        name=migrated_database.name,
        user="crypto_intel_app",
        password=os.environ["TEST_DB_APP_PASSWORD"],  # type: ignore[arg-type]
    )
    app_engine = create_engine(app_settings, application_name="tests-app-role")
    try:
        async with app_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO system_events (ts, event_id, service, level, event) "
                    "VALUES (now(), gen_random_uuid(), 'tests', 'INFO', 'test.privileges')"
                )
            )
            count = (await connection.execute(text("SELECT count(*) FROM system_events"))).scalar_one()
        assert count >= 1
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with app_engine.begin() as connection:
                await connection.execute(text("CREATE TABLE should_fail (id int)"))
        with pytest.raises(ProgrammingError, match="must be owner"):
            async with app_engine.begin() as connection:
                await connection.execute(text("DROP TABLE assets"))
    finally:
        await app_engine.dispose()


def test_downgrade_and_upgrade_roundtrip(migrated_database: DatabaseSettings) -> None:
    run_alembic("downgrade", "base")
    run_alembic("upgrade", "head")


async def _counts(sessions: async_sessionmaker[AsyncSession]) -> tuple[int, int, int]:
    async with sessions() as session:
        assets = len((await session.execute(select(Asset))).scalars().all())
        markets = len((await session.execute(select(Market))).scalars().all())
        watch = len((await session.execute(select(WatchlistItem))).scalars().all())
    return assets, markets, watch


async def test_seed_is_idempotent(sessions: async_sessionmaker[AsyncSession]) -> None:
    spec = load_watchlist(WATCHLIST_FILE)
    async with sessions() as session, session.begin():
        first = await seed_watchlist(session, spec)
    async with sessions() as session, session.begin():
        second = await seed_watchlist(session, spec)
    assert first.watchlist_added == 5
    assert second.watchlist_added == 0
    assert await _counts(sessions) == (5, 10, 5)


async def test_reseed_keeps_runtime_deactivation(sessions: async_sessionmaker[AsyncSession]) -> None:
    spec = load_watchlist(WATCHLIST_FILE)
    async with sessions() as session, session.begin():
        await seed_watchlist(session, spec)
        await session.execute(update(Asset).where(Asset.symbol == "XRP").values(is_active=False))
    async with sessions() as session, session.begin():
        await seed_watchlist(session, spec)
    async with sessions() as session:
        xrp = (await session.execute(select(Asset).where(Asset.symbol == "XRP"))).scalar_one()
    assert xrp.is_active is False


async def test_seed_can_switch_primary_market(sessions: async_sessionmaker[AsyncSession]) -> None:
    def spec(primary: str) -> WatchlistSpec:
        return WatchlistSpec.model_validate(
            {
                "assets": [
                    {
                        "symbol": "BTC",
                        "name": "Bitcoin",
                        "markets": [
                            {
                                "exchange": "binance",
                                "exchange_symbol": "BTCUSDT",
                                "quote": "USDT",
                                "primary": primary == "binance",
                            },
                            {
                                "exchange": "okx",
                                "exchange_symbol": "BTCUSDT",
                                "quote": "USDT",
                                "primary": primary == "okx",
                            },
                        ],
                    }
                ]
            }
        )

    async with sessions() as session, session.begin():
        await seed_watchlist(session, spec("binance"))
    async with sessions() as session, session.begin():
        await seed_watchlist(session, spec("okx"))
    async with sessions() as session:
        primaries = (
            (await session.execute(select(Market.exchange).where(Market.is_primary.is_(True))))
            .scalars()
            .all()
        )
    assert primaries == ["okx"]

"""Integration fixtures. They expect the throwaway services from compose.test.yaml."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import DatabaseSettings, load_settings
from app.core.db import create_engine, create_session_factory
from tests.conftest import BACKEND_DIR, RUN_INTEGRATION

APP_TABLES = (
    "alerts",
    "candles",
    "orderbook_snapshots",
    "notifications",
    "system_events",
    "job_runs",
    "watchlist",
    "markets",
    "assets",
)


def run_alembic(*args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND_DIR, check=True, env=os.environ.copy()
    )


@pytest.fixture(scope="session")
def migrated_database() -> DatabaseSettings:
    if not RUN_INTEGRATION:
        pytest.skip("integration environment not available")
    settings = load_settings(DatabaseSettings)
    if not settings.name.endswith("_test"):
        pytest.fail("integration tests must run against a database whose name ends with _test")
    run_alembic("downgrade", "base")
    run_alembic("upgrade", "head")
    return settings


@pytest.fixture
async def engine(migrated_database: DatabaseSettings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(migrated_database, application_name="tests")
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(APP_TABLES)} RESTART IDENTITY CASCADE"))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(engine)

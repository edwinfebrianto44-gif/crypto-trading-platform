"""Integration fixtures. They expect the throwaway services from compose.test.yaml."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import DatabaseSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.repositories.market import MarketRef, active_markets
from app.repositories.reference import seed_watchlist
from app.schemas.watchlist import load_watchlist
from tests.conftest import BACKEND_DIR, RUN_INTEGRATION, WATCHLIST_FILE

# ``portfolios`` is left out on purpose: the migration seeds ``utama`` and ``simulasi``.
APP_TABLES = (
    "portfolio_alerts",
    "universe_snapshots",
    "llm_calls",
    "paper_observations",
    "news_items",
    "news_sources",
    "community_metrics",
    "fear_greed_daily",
    "paper_equity",
    "paper_fills",
    "paper_decisions",
    "paper_accounts",
    "paper_universe_sources",
    "paper_events",
    "paper_runs",
    "fx_rates",
    "portfolio_price_history",
    "portfolio_snapshots",
    "pending_actions",
    "portfolio_notes",
    "portfolio_positions",
    "portfolio_transactions",
    "telegram_updates",
    "bot_state",
    "signal_outcomes",
    "ta_signals",
    "paper_trades",
    "opportunities",
    "signal_stats",
    "alerts",
    "price_checks",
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


# Retention and compression policies run as TimescaleDB background jobs. Tests write rows stamped with
# FakeClock time (2026-01-01), which a 90-day retention job deletes as soon as it runs (T1). Pausing the
# jobs keeps tests deterministic; the policies themselves are still created and checked by the migrations.
PAUSE_POLICY_JOBS = text(
    "SELECT alter_job(job_id, scheduled => false) FROM timescaledb_information.jobs "
    "WHERE proc_name IN ('policy_retention', 'policy_compression')"
)


async def _pause_policy_jobs(settings: DatabaseSettings) -> None:
    engine = create_engine(settings, application_name="tests")
    try:
        async with engine.begin() as connection:
            await connection.execute(PAUSE_POLICY_JOBS)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def migrated_database() -> DatabaseSettings:
    if not RUN_INTEGRATION:
        pytest.skip("integration environment not available")
    settings = load_settings(DatabaseSettings)
    if not settings.name.endswith("_test"):
        pytest.fail("integration tests must run against a database whose name ends with _test")
    run_alembic("downgrade", "base")
    run_alembic("upgrade", "head")
    asyncio.run(_pause_policy_jobs(settings))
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


@pytest.fixture
async def markets(sessions: async_sessionmaker[AsyncSession]) -> list[MarketRef]:
    """The repository watchlist, seeded; returns the Binance markets (BTC, ETH, SOL, BNB, XRP)."""
    async with sessions() as session, session.begin():
        await seed_watchlist(session, load_watchlist(WATCHLIST_FILE))
    async with sessions() as session:
        return await active_markets(session, "binance")

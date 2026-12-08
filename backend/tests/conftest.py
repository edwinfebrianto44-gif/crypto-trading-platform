"""Shared fixtures.

Integration tests (marked ``integration``) run only when RUN_INTEGRATION=1, which compose.test.yaml sets
inside the test container next to throwaway TimescaleDB and Redis instances.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from redis.asyncio import Redis

from app.core.clock import FakeClock
from app.core.config import RedisSettings
from app.core.redis import create_redis

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
# In the test container the repository config is mounted at /app/config instead of <repo>/config.
WATCHLIST_FILE = Path(os.environ.get("WATCHLIST_FILE", str(REPO_ROOT / "config" / "watchlist.yaml")))
TEST_REDIS_DB = 15

RUN_INTEGRATION = os.environ.get("RUN_INTEGRATION") == "1"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if RUN_INTEGRATION:
        return
    skip = pytest.mark.skip(reason="integration test; run via compose.test.yaml (RUN_INTEGRATION=1)")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def redis_client() -> AsyncIterator[Redis]:
    settings = RedisSettings()
    if settings.db != TEST_REDIS_DB:
        pytest.fail(f"integration tests must use REDIS_DB={TEST_REDIS_DB} so FLUSHDB cannot hit real data")
    client = create_redis(settings, client_name="tests")
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()

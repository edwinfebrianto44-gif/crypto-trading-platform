from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models import JobRun
from app.notifier.backup import load_backup_runs

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)


async def test_newest_run_per_job_and_last_daily_success(sessions: async_sessionmaker[AsyncSession]) -> None:
    def row(job: str, status: str, hours_ago: float, **details: object) -> dict[str, object]:
        finished = NOW - timedelta(hours=hours_ago)
        return {
            "service": "backup",
            "job": job,
            "status": status,
            "started_at": finished - timedelta(seconds=5),
            "finished_at": None if status == "running" else finished,
            "details": details,
        }

    async with sessions() as session, session.begin():
        await session.execute(
            insert(JobRun),
            [
                row("backup_critical", "succeeded", 26, bytes=1000),
                row("backup_critical", "succeeded", 2, bytes=2000),
                row("backup_critical", "failed", 1, error="disk full"),
                row("backup_critical", "running", 0),
                row("restore_test", "succeeded", 48),
                row("daily_health_report", "succeeded", 1),
            ],
        )
    async with sessions() as session:
        runs = await load_backup_runs(session)

    assert set(runs.latest) == {"backup_critical", "restore_test"}
    assert runs.latest["backup_critical"].status == "failed"
    assert runs.latest["backup_critical"].details == {"error": "disk full"}
    assert runs.last_daily_success is not None
    assert runs.last_daily_success.details == {"bytes": 2000}


async def test_timescaledb_policy_jobs_are_paused_during_tests(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT hypertable_name, scheduled FROM timescaledb_information.jobs "
                    "WHERE proc_name IN ('policy_retention', 'policy_compression')"
                )
            )
        ).all()
    assert rows, "the migrations create retention and compression policies"
    assert [name for name, scheduled in rows if scheduled] == []

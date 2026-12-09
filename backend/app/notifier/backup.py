"""Backup watch: alerts from the ``job_runs`` rows that the backup service writes (docs/BACKUP.md).

This works as a dead man's switch: the notifier does not wait for the backup service to report a problem,
it checks that daily backups keep succeeding. A failed run of any backup job, or no successful daily
backup within ``max_age_s``, sends one alert; a later healthy state sends one recovery message.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from app.models import JobRun
from app.notifier.messages import NotificationKind, NotificationRequest, Severity

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock

log = structlog.get_logger(__name__)

DAILY_JOB = "backup_critical"
WATCHED_JOBS = (
    DAILY_JOB,
    "backup_premigrate",
    "backup_full",
    "restore_test",
    "backup_offsite",
    "backup_offsite_send",
)
STATE_KEY = "health:backup"

Notify = Callable[[NotificationRequest], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class BackupRun:
    job: str
    status: str
    finished_at: datetime
    details: dict[str, Any]

    def summary(self) -> dict[str, Any]:
        info: dict[str, Any] = {"status": self.status, "at": self.finished_at.isoformat()}
        if isinstance(self.details.get("bytes"), int):
            info["bytes"] = self.details["bytes"]
        return info


@dataclass(frozen=True, slots=True)
class BackupRuns:
    latest: dict[str, BackupRun]  # newest finished run per watched job
    last_daily_success: BackupRun | None


async def load_backup_runs(session: AsyncSession) -> BackupRuns:
    finished = (JobRun.job.in_(WATCHED_JOBS), JobRun.finished_at.is_not(None), JobRun.status != "running")
    newest = (
        select(JobRun)
        .where(*finished)
        .order_by(JobRun.job, JobRun.finished_at.desc())
        .ext(distinct_on(JobRun.job))
    )
    success = (
        select(JobRun)
        .where(JobRun.job == DAILY_JOB, JobRun.status == "succeeded", JobRun.finished_at.is_not(None))
        .order_by(JobRun.finished_at.desc())
        .limit(1)
    )
    latest = {row.job: _run(row) for row in (await session.execute(newest)).scalars()}
    best = (await session.execute(success)).scalars().first()
    return BackupRuns(latest=latest, last_daily_success=_run(best) if best is not None else None)


def _run(row: JobRun) -> BackupRun:
    finished = row.finished_at if row.finished_at is not None else row.started_at
    return BackupRun(job=row.job, status=row.status, finished_at=finished, details=dict(row.details or {}))


def backup_summary(runs: BackupRuns) -> dict[str, Any]:
    """Compact status for the daily System Health Report."""
    return {
        "last_success": runs.last_daily_success.summary() if runs.last_daily_success else None,
        "latest": {job: run.summary() for job, run in runs.latest.items()},
    }


def find_problems(
    runs: BackupRuns, *, now: datetime, watching_since: datetime, max_age_s: float
) -> list[dict[str, Any]]:
    """Empty when backups are healthy; otherwise one entry per problem, for the alert."""
    problems: list[dict[str, Any]] = []
    for job in WATCHED_JOBS:
        run = runs.latest.get(job)
        if run is not None and run.status == "failed":
            problems.append(
                {
                    "job": job,
                    "kind": "failed",
                    "at": run.finished_at.isoformat(),
                    "error": str(run.details.get("error", ""))[:300],
                }
            )
    # Without any success yet, measure from when this notifier started watching (fresh install).
    reference = runs.last_daily_success.finished_at if runs.last_daily_success else watching_since
    if (now - reference).total_seconds() > max_age_s:
        problems.append({"job": DAILY_JOB, "kind": "stale"})
    return problems


@dataclass(frozen=True, slots=True)
class BackupWatchState:
    watching_since: float
    alerted: bool = False


class BackupStateStore(Protocol):
    async def load(self) -> BackupWatchState | None: ...

    async def save(self, state: BackupWatchState) -> None: ...


class InMemoryBackupStateStore:
    def __init__(self) -> None:
        self.state: BackupWatchState | None = None

    async def load(self) -> BackupWatchState | None:
        return self.state

    async def save(self, state: BackupWatchState) -> None:
        self.state = state


class RedisBackupStateStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def load(self) -> BackupWatchState | None:
        data = await self._redis.hgetall(STATE_KEY)
        if not data:
            return None
        return BackupWatchState(
            watching_since=float(data["watching_since"]), alerted=data.get("alerted") == "1"
        )

    async def save(self, state: BackupWatchState) -> None:
        await self._redis.hset(
            STATE_KEY,
            mapping={"watching_since": repr(state.watching_since), "alerted": "1" if state.alerted else "0"},
        )


def session_loader(sessions: async_sessionmaker[AsyncSession]) -> Callable[[], Awaitable[BackupRuns]]:
    async def load() -> BackupRuns:
        async with sessions() as session:
            return await load_backup_runs(session)

    return load


class BackupMonitor:
    def __init__(
        self,
        *,
        load_runs: Callable[[], Awaitable[BackupRuns]],
        store: BackupStateStore,
        notify: Notify,
        clock: Clock,
        max_age_s: float,
        interval_s: float,
    ) -> None:
        self._load_runs = load_runs
        self._store = store
        self._notify = notify
        self._clock = clock
        self._max_age_s = max_age_s
        self._interval_s = interval_s
        self._last_check: float | None = None

    async def check_once(self) -> None:
        now = self._clock.time()
        if self._last_check is not None and now - self._last_check < self._interval_s:
            return
        self._last_check = now
        state = await self._store.load()
        if state is None:
            state = BackupWatchState(watching_since=now)
            await self._store.save(state)
        runs = await self._load_runs()
        problems = find_problems(
            runs,
            now=datetime.fromtimestamp(now, UTC),
            watching_since=datetime.fromtimestamp(state.watching_since, UTC),
            max_age_s=self._max_age_s,
        )
        last_ok = runs.last_daily_success
        if problems and not state.alerted:
            log.error("backup problem", problems=problems)
            await self._notify(
                NotificationRequest(
                    kind=NotificationKind.BACKUP_FAILED,
                    severity=Severity.CRITICAL,
                    data={
                        "problems": problems,
                        "last_success_at": last_ok.finished_at.isoformat() if last_ok else None,
                    },
                )
            )
            await self._store.save(BackupWatchState(watching_since=state.watching_since, alerted=True))
        elif not problems and state.alerted:
            log.info("backups healthy again")
            data: dict[str, Any] = {}
            if last_ok is not None:
                data = {"last_success_at": last_ok.finished_at.isoformat(), **last_ok.summary()}
                data.pop("at", None)
                data.pop("status", None)
            await self._notify(
                NotificationRequest(kind=NotificationKind.BACKUP_RECOVERED, severity=Severity.INFO, data=data)
            )
            await self._store.save(BackupWatchState(watching_since=state.watching_since, alerted=False))

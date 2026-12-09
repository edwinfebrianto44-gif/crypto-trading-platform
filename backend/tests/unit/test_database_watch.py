"""Database probe and R9: a database outage is reported once and does not cascade into source alerts."""

from __future__ import annotations

from typing import Any

from app.core.clock import FakeClock
from app.notifier.backup import BackupMonitor, BackupRuns, InMemoryBackupStateStore
from app.notifier.health import (
    DatabaseProbe,
    HealthMonitor,
    InMemoryHealthStateStore,
    database_spec,
    service_spec,
    source_spec,
)
from app.notifier.messages import NotificationKind, NotificationRequest
from app.services.notifier import Monitors, run_health_checks


class FakeSessions:
    """Stands in for ``async_sessionmaker``: each call opens a "session" that fails while ``down``."""

    def __init__(self) -> None:
        self.down = False

    def __call__(self) -> FakeSessions:
        return self

    async def __aenter__(self) -> FakeSessions:
        if self.down:
            raise ConnectionRefusedError("database is down")
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> None:
        return None


async def test_probe_reports_last_success_and_health(clock: FakeClock) -> None:
    sessions = FakeSessions()
    probe = DatabaseProbe(sessions, clock, timeout_s=1)  # type: ignore[arg-type]
    first = await probe("database")
    assert first == clock.time()
    assert probe.healthy
    sessions.down = True
    clock.advance(30)
    assert await probe("database") == first
    assert not probe.healthy
    sessions.down = False
    clock.advance(30)
    assert await probe("database") == clock.time()
    assert probe.healthy


class Stack:
    """Health monitors wired like the notifier, with in-memory state and a fake database."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.sessions = FakeSessions()
        self.heartbeats: dict[str, float] = {}
        self.sent: list[NotificationRequest] = []
        probe = DatabaseProbe(self.sessions, clock, timeout_s=1)  # type: ignore[arg-type]

        async def read(subject: str) -> float | None:
            return self.heartbeats.get(subject)

        async def notify(request: NotificationRequest) -> None:
            self.sent.append(request)

        async def healthy_backups() -> BackupRuns:
            return BackupRuns(latest={}, last_daily_success=None)

        def monitor(spec: Any, subjects: list[str], reader: Any) -> HealthMonitor:
            return HealthMonitor(
                subjects=subjects,
                spec=spec,
                read_heartbeat=reader,
                store=InMemoryHealthStateStore(),
                notify=notify,
                clock=clock,
            )

        self.monitors = Monitors(
            services=monitor(service_spec(45, 90), ["ingestor"], read),
            sources=monitor(source_spec(150, 150), ["binance.ws"], read),
            database=monitor(database_spec(45, 90), ["database"], probe),
            db_probe=probe,
            backup=BackupMonitor(
                load_runs=healthy_backups,
                store=InMemoryBackupStateStore(),
                notify=notify,
                clock=clock,
                max_age_s=10**9,
                interval_s=300,
            ),
        )

    async def run(self, seconds: int, *, ingestor: bool, source: bool, step: int = 15) -> None:
        for _ in range(seconds // step):
            if ingestor:
                self.heartbeats["ingestor"] = self.clock.time()
            if source:
                self.heartbeats["binance.ws"] = self.clock.time()
            self.clock.advance(step)
            await run_health_checks(self.monitors)

    @property
    def kinds(self) -> list[NotificationKind]:
        return [request.kind for request in self.sent]


async def test_database_outage_is_one_alert_not_a_cascade(clock: FakeClock) -> None:
    stack = Stack(clock)
    await stack.run(120, ingestor=True, source=True)
    assert stack.sent == []

    # Database down: the ingestor keeps running but cannot store candles, so it stops refreshing the
    # source heartbeat. Only the database is at fault.
    stack.sessions.down = True
    await stack.run(600, ingestor=True, source=False)
    assert stack.kinds == [NotificationKind.DATABASE_DOWN]
    assert stack.sent[0].data["database"] == "database"

    stack.sessions.down = False
    await stack.run(60, ingestor=True, source=True)
    assert stack.kinds == [NotificationKind.DATABASE_DOWN, NotificationKind.DATABASE_RECOVERED]


async def test_source_outage_is_still_reported_while_the_database_is_up(clock: FakeClock) -> None:
    stack = Stack(clock)
    await stack.run(120, ingestor=True, source=True)
    await stack.run(600, ingestor=True, source=False)
    assert stack.kinds == [NotificationKind.DATA_SOURCE_DOWN]

from __future__ import annotations

from typing import Any

import pytest

from app.core.clock import FakeClock
from app.notifier.health import (
    HealthMonitor,
    InMemoryHealthStateStore,
    MonitorSpec,
    service_spec,
    source_spec,
)
from app.notifier.messages import NotificationKind, NotificationRequest


class World:
    def __init__(self, clock: FakeClock, spec: MonitorSpec, subject: str = "ingestor") -> None:
        self.clock = clock
        self.spec = spec
        self.subject = subject
        self.heartbeats: dict[str, float] = {}
        self.sent: list[NotificationRequest] = []
        self.store = InMemoryHealthStateStore()
        self.details: dict[str, Any] = {}

    def beat(self) -> None:
        self.heartbeats[self.subject] = self.clock.time()

    async def read(self, subject: str) -> float | None:
        return self.heartbeats.get(subject)

    async def read_details(self, subject: str) -> dict[str, Any]:
        return dict(self.details)

    async def notify(self, request: NotificationRequest) -> None:
        self.sent.append(request)

    def monitor(self) -> HealthMonitor:
        return HealthMonitor(
            subjects=[self.subject],
            spec=self.spec,
            read_heartbeat=self.read,
            store=self.store,
            notify=self.notify,
            clock=self.clock,
            details=self.read_details,
        )

    async def run(self, monitor: HealthMonitor, seconds: int, *, beating: bool, step: int = 15) -> None:
        for _ in range(seconds // step):
            if beating:
                self.beat()
            self.clock.advance(step)
            await monitor.check_once()

    @property
    def kinds(self) -> list[NotificationKind]:
        return [request.kind for request in self.sent]


@pytest.fixture
def world(clock: FakeClock) -> World:
    return World(clock, service_spec(alive_window_s=45, down_after_s=90))


async def test_healthy_service_sends_nothing(world: World) -> None:
    await world.run(world.monitor(), 600, beating=True)
    assert world.sent == []


async def test_short_restart_stays_quiet(world: World) -> None:
    monitor = world.monitor()
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 60, beating=False)  # missing less than 45 + 90 s
    await world.run(monitor, 60, beating=True)
    assert world.sent == []


async def test_outage_alerts_once_then_recovers(world: World) -> None:
    monitor = world.monitor()
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 600, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]
    down = world.sent[0]
    assert down.severity == "CRITICAL"
    assert down.data["service"] == "ingestor"
    assert "last_seen" in down.data

    await world.run(monitor, 30, beating=True)
    assert world.kinds == [NotificationKind.SERVICE_DOWN, NotificationKind.SERVICE_RECOVERED]
    assert world.sent[1].data["down_since"] == down.data["down_since"]


async def test_subject_that_never_started_is_reported(world: World) -> None:
    await world.run(world.monitor(), 120, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]
    assert "last_seen" not in world.sent[0].data


async def test_notifier_restart_does_not_repeat_open_alert(world: World) -> None:
    await world.run(world.monitor(), 60, beating=True)
    await world.run(world.monitor(), 300, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]
    # New monitor instance with the same persisted state, subject still down.
    await world.run(world.monitor(), 300, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]


async def test_current_status(world: World) -> None:
    monitor = world.monitor()
    assert await monitor.current_status() == {"ingestor": False}
    world.beat()
    assert await monitor.current_status() == {"ingestor": True}


async def test_source_alert_carries_kind_and_details(clock: FakeClock) -> None:
    world = World(clock, source_spec(alive_window_s=150, down_after_s=150), subject="binance.ws")
    world.details = {"last_error": "ConnectionClosedError: no close frame"}
    monitor = world.monitor()
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 600, beating=False)
    assert world.kinds == [NotificationKind.DATA_SOURCE_DOWN]
    assert world.sent[0].data["source"] == "binance.ws"
    assert world.sent[0].data["last_error"].startswith("ConnectionClosedError")
    await world.run(monitor, 30, beating=True)
    assert world.kinds[-1] == NotificationKind.DATA_SOURCE_RECOVERED


async def test_suspend_restarts_grace_but_keeps_open_alerts(clock: FakeClock) -> None:
    world = World(clock, source_spec(alive_window_s=150, down_after_s=150), subject="binance.ws")
    monitor = world.monitor()
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 120, beating=False)  # stale, not yet alerted
    await monitor.suspend()  # producer went down: forget the half-measured outage
    await world.run(monitor, 150, beating=False)
    assert world.sent == []  # grace period restarted at the first check after suspend
    await world.run(monitor, 300, beating=False)
    assert world.kinds == [NotificationKind.DATA_SOURCE_DOWN]
    await monitor.suspend()  # an open alert survives suspension
    await world.run(monitor, 30, beating=True)
    assert world.kinds == [NotificationKind.DATA_SOURCE_DOWN, NotificationKind.DATA_SOURCE_RECOVERED]

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.clock import FakeClock
from app.notifier.health import (
    HealthMonitor,
    InMemoryHealthStateStore,
    MonitorSpec,
    PauseDetector,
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

    def monitor(self, **options: Any) -> HealthMonitor:
        return HealthMonitor(
            subjects=[self.subject],
            spec=self.spec,
            read_heartbeat=self.read,
            store=self.store,
            notify=self.notify,
            clock=self.clock,
            details=self.read_details,
            **options,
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


# --- O2: the monitor itself was paused (host sleep, VM suspend) ------------------------------------------


async def watched_run(
    world: World, monitor: HealthMonitor, pauses: PauseDetector, seconds: int, *, beating: bool
) -> None:
    """Like ``World.run`` but with the notifier loop's pause detection around every round."""
    for _ in range(seconds // 15):
        if beating:
            world.beat()
        world.clock.advance(15)
        resumed_at = await pauses.begin()
        if resumed_at is not None:
            monitor.resume(resumed_at)
        await monitor.check_once()
        pauses.end()


@pytest.mark.parametrize("suspend", [True, False], ids=["host-suspend", "frozen-process"])
async def test_host_sleep_is_not_reported_as_downtime(world: World, suspend: bool) -> None:
    monitor = world.monitor()
    pauses = PauseDetector(world.clock, gap_s=120)
    await watched_run(world, monitor, pauses, 60, beating=True)
    # Nobody writes heartbeats and nobody checks them. A suspend stops monotonic time as well; a frozen
    # process (for example `docker pause`) does not.
    if suspend:
        world.clock.suspend(12 * 3600)
    else:
        world.clock.advance(12 * 3600)
    await watched_run(world, monitor, pauses, 30, beating=False)  # the monitor wakes up first
    await watched_run(world, monitor, pauses, 60, beating=True)
    assert world.sent == []


async def test_outage_after_a_resume_is_reported_after_the_grace_period(world: World) -> None:
    monitor = world.monitor()
    pauses = PauseDetector(world.clock, gap_s=120)
    await watched_run(world, monitor, pauses, 60, beating=True)
    world.clock.suspend(3600)
    resumed_at = world.clock.time() + 15  # time of the first round after the pause
    await watched_run(world, monitor, pauses, 75, beating=False)
    assert world.sent == []  # still inside the 90 s grace period measured from the resume
    await watched_run(world, monitor, pauses, 30, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]
    assert world.sent[0].data["down_since"] == datetime.fromtimestamp(resumed_at, UTC).isoformat()


async def test_without_pause_detection_the_old_false_alarm_happens(world: World) -> None:
    """Documents O2: the same sleep without the detector reports the whole sleep as downtime."""
    monitor = world.monitor()
    await world.run(monitor, 60, beating=True)
    world.clock.suspend(12 * 3600)
    await world.run(monitor, 15, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]


async def test_stale_state_after_a_restart_gets_a_grace_period(world: World) -> None:
    await world.run(world.monitor(), 60, beating=True)
    world.clock.advance(600)  # notifier and service were both stopped, for example by a reboot
    monitor = world.monitor()  # new process; the persisted state still says "up"
    await world.run(monitor, 45, beating=False)
    assert world.sent == []
    await world.run(monitor, 60, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]


async def test_a_pause_is_recorded_once(world: World) -> None:
    recorded: list[float] = []

    async def record(resumed_at: float) -> None:
        recorded.append(resumed_at)

    monitor = world.monitor()
    pauses = PauseDetector(world.clock, gap_s=120, on_pause=record)
    await watched_run(world, monitor, pauses, 60, beating=True)
    world.clock.suspend(1800)
    await watched_run(world, monitor, pauses, 60, beating=True)
    assert len(recorded) == 1
    assert world.sent == []


async def test_a_slow_round_is_not_a_pause(clock: FakeClock) -> None:
    pauses = PauseDetector(clock, gap_s=120)
    assert await pauses.begin() is None
    clock.advance(200)  # for example a database timeout inside the round: both clocks move
    pauses.end()
    clock.advance(15)
    assert await pauses.begin() is None


# --- outage intervals for report E v2 (WP-ORCH-INT) ---------------------------------------------------------


async def test_recovery_after_a_down_alert_records_the_outage(world: World) -> None:
    recorded: list[tuple[str, float, float]] = []

    async def record(subject: str, start: float, end: float) -> None:
        recorded.append((subject, start, end))

    monitor = world.monitor(outages=record)
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 300, beating=False)
    assert world.kinds == [NotificationKind.SERVICE_DOWN]
    assert recorded == []
    await world.run(monitor, 30, beating=True)
    assert world.kinds[-1] is NotificationKind.SERVICE_RECOVERED
    assert len(recorded) == 1
    subject, start, end = recorded[0]
    assert subject == "ingestor"
    assert start < end <= world.clock.time()


async def test_a_short_gap_without_alert_records_nothing(world: World) -> None:
    recorded: list[tuple[str, float, float]] = []

    async def record(subject: str, start: float, end: float) -> None:
        recorded.append((subject, start, end))

    monitor = world.monitor(outages=record)
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 60, beating=False)
    await world.run(monitor, 60, beating=True)
    assert world.sent == []
    assert recorded == []


async def test_a_failing_outage_recorder_does_not_block_the_recovery(world: World) -> None:
    async def broken(subject: str, start: float, end: float) -> None:
        raise ConnectionError("redis down")

    monitor = world.monitor(outages=broken)
    await world.run(monitor, 60, beating=True)
    await world.run(monitor, 300, beating=False)
    await world.run(monitor, 30, beating=True)
    assert world.kinds == [NotificationKind.SERVICE_DOWN, NotificationKind.SERVICE_RECOVERED]

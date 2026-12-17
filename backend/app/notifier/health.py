"""Heartbeat-based monitoring of services and data sources.

A subject (service or data source) counts as alive while its heartbeat is younger than
``alive_window_s``. A down alert is sent only after it has been missing for ``down_after_s``, so routine
restarts stay quiet. A recovery message follows only if a down alert was sent. State lives in Redis, so a
notifier restart neither repeats nor forgets an open alert.

The notifier cannot report its own outage; Docker restarts it, and the "system online" notice on start
makes notifier restarts visible.

While the monitor itself is paused (host sleep, VM suspend) every heartbeat ages without any subject being
at fault. Outages are therefore never measured from before the monitor's own start or its last resume: a
check that runs much later than scheduled restarts the measurement, and a subject that is still silent
after the normal grace period is reported then (O2).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

import structlog
from sqlalchemy import text

from app.core.heartbeat import redis_heartbeat_key
from app.notifier.messages import NotificationKind, NotificationRequest, Severity

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock

log = structlog.get_logger(__name__)

Notify = Callable[[NotificationRequest], Awaitable[None]]
HeartbeatReader = Callable[[str], Awaitable[float | None]]
DetailsReader = Callable[[str], Awaitable[dict[str, Any]]]
PauseCallback = Callable[[float], Awaitable[None]]
# (subject, down since, recovered at) of an outage that had a down alert.
OutageCallback = Callable[[str, float, float], Awaitable[None]]

SOURCE_HEARTBEAT_PREFIX = "src:"
# Sorted set of detected monitor pauses (score = resume time), for the daily report.
PAUSES_KEY = "health:pauses"
DATABASE_SUBJECT = "database"
# Sorted set per subject of finished outages (score = start, member = "start:end"), for report E v2.
OUTAGES_PREFIX = "health:outages:"
OUTAGE_RETENTION_S = 7 * 86_400
# State hashes of the source monitor (``source_spec``).
SOURCE_STATE_PREFIX = "health:src:"


@dataclass(frozen=True, slots=True)
class MonitorSpec:
    subject: str
    down_kind: NotificationKind
    recovered_kind: NotificationKind
    alive_window_s: float
    down_after_s: float
    store_prefix: str
    # Per-subject window for subjects that report less often (both alive window and down delay).
    overrides: Mapping[str, float] = field(default_factory=dict)

    def windows(self, subject: str) -> tuple[float, float]:
        """(alive window, down delay) in seconds for one subject."""
        override = self.overrides.get(subject)
        if override is None:
            return self.alive_window_s, self.down_after_s
        return override, override


def service_spec(alive_window_s: float, down_after_s: float) -> MonitorSpec:
    return MonitorSpec(
        "service",
        NotificationKind.SERVICE_DOWN,
        NotificationKind.SERVICE_RECOVERED,
        alive_window_s,
        down_after_s,
        "health:svc:",
    )


def source_spec(
    alive_window_s: float, down_after_s: float, overrides: Mapping[str, float] | None = None
) -> MonitorSpec:
    return MonitorSpec(
        "source",
        NotificationKind.DATA_SOURCE_DOWN,
        NotificationKind.DATA_SOURCE_RECOVERED,
        alive_window_s,
        down_after_s,
        SOURCE_STATE_PREFIX,
        dict(overrides or {}),
    )


def database_spec(alive_window_s: float, down_after_s: float) -> MonitorSpec:
    return MonitorSpec(
        DATABASE_SUBJECT,
        NotificationKind.DATABASE_DOWN,
        NotificationKind.DATABASE_RECOVERED,
        alive_window_s,
        down_after_s,
        "health:db:",
    )


@dataclass(frozen=True, slots=True)
class SubjectHealth:
    up: bool
    since: float
    alerted: bool = False
    last_seen: float | None = None


class HealthStateStore(Protocol):
    async def load(self, subject: str) -> SubjectHealth | None: ...

    async def save(self, subject: str, state: SubjectHealth) -> None: ...

    async def delete(self, subject: str) -> None: ...


class InMemoryHealthStateStore:
    def __init__(self) -> None:
        self.states: dict[str, SubjectHealth] = {}

    async def load(self, subject: str) -> SubjectHealth | None:
        return self.states.get(subject)

    async def save(self, subject: str, state: SubjectHealth) -> None:
        self.states[subject] = state

    async def delete(self, subject: str) -> None:
        self.states.pop(subject, None)


class RedisHealthStateStore:
    def __init__(self, redis: Redis, *, key_prefix: str) -> None:
        self._redis = redis
        self._prefix = key_prefix

    async def load(self, subject: str) -> SubjectHealth | None:
        data = await self._redis.hgetall(f"{self._prefix}{subject}")
        if not data:
            return None
        last_seen = data.get("last_seen", "")
        return SubjectHealth(
            up=data.get("up") == "1",
            since=float(data.get("since", 0)),
            alerted=data.get("alerted") == "1",
            last_seen=float(last_seen) if last_seen else None,
        )

    async def save(self, subject: str, state: SubjectHealth) -> None:
        await self._redis.hset(
            f"{self._prefix}{subject}",
            mapping={
                "up": "1" if state.up else "0",
                "since": repr(state.since),
                "alerted": "1" if state.alerted else "0",
                "last_seen": repr(state.last_seen) if state.last_seen is not None else "",
            },
        )

    async def delete(self, subject: str) -> None:
        await self._redis.delete(f"{self._prefix}{subject}")


def redis_heartbeat_reader(redis: Redis) -> HeartbeatReader:
    async def read(service: str) -> float | None:
        value = await redis.hget(redis_heartbeat_key(service), "ts")
        return float(value) if value else None

    return read


def redis_source_reader(redis: Redis) -> HeartbeatReader:
    async def read(source: str) -> float | None:
        value = await redis.hget(f"{SOURCE_HEARTBEAT_PREFIX}{source}", "ts")
        return float(value) if value else None

    return read


def redis_source_details(redis: Redis) -> DetailsReader:
    async def read(source: str) -> dict[str, Any]:
        data = await redis.hgetall(f"{SOURCE_HEARTBEAT_PREFIX}{source}")
        return {"last_error": data["last_error"]} if data.get("last_error") else {}

    return read


class DatabaseProbe:
    """Heartbeat reader for the database: a successful ``SELECT 1`` counts as a heartbeat."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], clock: Clock, *, timeout_s: float) -> None:
        self._sessions = sessions
        self._clock = clock
        self._timeout_s = timeout_s
        self._last_ok: float | None = None
        # Optimistic until the first probe, so a notifier start does not pause source checks.
        self.healthy = True

    async def __call__(self, subject: str) -> float | None:
        try:
            async with asyncio.timeout(self._timeout_s), self._sessions() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:
            if self.healthy:
                log.warning("database probe failed", error=f"{type(exc).__name__}: {exc}"[:300])
            self.healthy = False
        else:
            if not self.healthy:
                log.info("database probe succeeded again")
            self.healthy = True
            self._last_ok = self._clock.time()
        return self._last_ok


class PauseDetector:
    """Detects that the monitoring loop itself was paused (host sleep, VM suspend, frozen container).

    Two signals, each larger than ``gap_s`` means a pause:
    - the wall clock moved further than the monotonic clock since the previous round (during a suspend
      monotonic time stands still while the wall clock is corrected on resume);
    - the next round started long after the previous one ended (process frozen; the loop only sleeps
      ``health_check_interval_s`` between rounds).
    A slow round, for example while the database times out, advances both clocks equally and is not
    followed by a long gap, so it never counts as a pause.
    """

    def __init__(self, clock: Clock, *, gap_s: float, on_pause: PauseCallback | None = None) -> None:
        self._clock = clock
        self._gap_s = gap_s
        self._on_pause = on_pause
        self._last_begin: tuple[float, float] | None = None  # (wall, monotonic)
        self._last_end: float | None = None

    async def begin(self) -> float | None:
        """Start of a round. Returns the resume time when the loop was paused, otherwise None."""
        wall, mono = self._clock.time(), self._clock.monotonic()
        drift = gap = 0.0
        if self._last_begin is not None:
            drift = (wall - self._last_begin[0]) - (mono - self._last_begin[1])
        if self._last_end is not None:
            gap = wall - self._last_end
        self._last_begin, self._last_end = (wall, mono), None
        if max(drift, gap) <= self._gap_s:
            return None
        now = wall
        log.warning(
            "monitor was paused; outages are measured from the resume", gap_s=round(gap), drift_s=round(drift)
        )
        if self._on_pause is not None:
            try:
                await self._on_pause(now)
            except Exception as exc:
                log.warning("could not record the pause", error=f"{type(exc).__name__}: {exc}"[:200])
        return now

    def end(self) -> None:
        self._last_end = self._clock.time()


def redis_pause_recorder(redis: Redis) -> PauseCallback:
    """Record a detected pause (kept 7 days) so the daily report can show how often the host slept."""

    async def record(resumed_at: float) -> None:
        await redis.zadd(PAUSES_KEY, {repr(resumed_at): resumed_at})
        await redis.zremrangebyscore(PAUSES_KEY, "-inf", resumed_at - 7 * 86_400)

    return record


def redis_outage_recorder(redis: Redis) -> OutageCallback:
    """Record a finished outage (kept 7 days) so report E can show the availability of each subject."""

    async def record(subject: str, start: float, end: float) -> None:
        key = f"{OUTAGES_PREFIX}{subject}"
        await redis.zadd(key, {f"{start!r}:{end!r}": start})
        await redis.zremrangebyscore(key, "-inf", end - OUTAGE_RETENTION_S)

    return record


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


class HealthMonitor:
    def __init__(
        self,
        *,
        subjects: list[str],
        spec: MonitorSpec,
        read_heartbeat: HeartbeatReader,
        store: HealthStateStore,
        notify: Notify,
        clock: Clock,
        details: DetailsReader | None = None,
        outages: OutageCallback | None = None,
    ) -> None:
        self._subjects = subjects
        self._spec = spec
        self._read_heartbeat = read_heartbeat
        self._store = store
        self._notify = notify
        self._clock = clock
        self._details = details
        self._outages = outages
        # Start of the current uninterrupted observation: the first check or the last detected resume.
        self._observed_from: float | None = None

    async def current_status(self) -> dict[str, bool]:
        """Alive/dead per subject, from heartbeats only."""
        now = self._clock.time()
        return {subject: await self._alive(subject, now) for subject in self._subjects}

    def resume(self, now: float) -> None:
        """The monitoring loop was paused (see ``PauseDetector``): measure outages again from ``now``."""
        self._observed_from = now

    async def check_once(self) -> None:
        now = self._clock.time()
        if self._observed_from is None:
            self._observed_from = now
        for subject in self._subjects:
            await self._check(subject, now)

    async def suspend(self) -> None:
        """Called while the producer of these heartbeats is itself down: start fresh when it returns.

        Open alerts are kept so their recovery message is still sent later.
        """
        for subject in self._subjects:
            state = await self._store.load(subject)
            if state is not None and not state.alerted:
                await self._store.delete(subject)

    async def _record_outage(self, subject: str, start: float, end: float) -> None:
        """Keep the interval for the availability line of report E; a failure never blocks monitoring."""
        if self._outages is None:
            return
        try:
            await self._outages(subject, start, end)
        except Exception as exc:
            log.warning(
                "could not record the outage", subject=subject, error=f"{type(exc).__name__}: {exc}"[:200]
            )

    async def _alive(self, subject: str, now: float) -> bool:
        heartbeat = await self._read_heartbeat(subject)
        return heartbeat is not None and now - heartbeat <= self._spec.windows(subject)[0]

    async def _check(self, subject: str, now: float) -> None:
        spec = self._spec
        alive_window_s, down_after_s = spec.windows(subject)
        heartbeat = await self._read_heartbeat(subject)
        alive = heartbeat is not None and now - heartbeat <= alive_window_s
        state = await self._store.load(subject)

        if state is None:
            # First observation: an existing outage is measured from now, giving a fresh grace period.
            await self._store.save(subject, SubjectHealth(up=alive, since=now, last_seen=heartbeat))
            return

        if alive:
            if not state.up:
                if state.alerted:
                    await self._notify(
                        NotificationRequest(
                            kind=spec.recovered_kind,
                            severity=Severity.INFO,
                            data={
                                spec.subject: subject,
                                "down_since": _iso(state.since),
                                "recovered_at": _iso(now),
                            },
                        )
                    )
                    await self._record_outage(subject, state.since, now)
                log.info("heartbeat is back", subject=subject, kind=spec.subject, alerted=state.alerted)
                await self._store.save(subject, SubjectHealth(up=True, since=now, last_seen=heartbeat))
            elif heartbeat != state.last_seen:
                await self._store.save(
                    subject, SubjectHealth(up=True, since=state.since, last_seen=heartbeat)
                )
            return

        observed_from = self._observed_from if self._observed_from is not None else now
        if state.up:
            # Down since the last heartbeat we saw, but never earlier than the start of this observation:
            # after a notifier restart, a producer coming back or a host resume the subject gets a full
            # grace period instead of being blamed for time nobody was watching.
            down_since = (
                max(state.last_seen, state.since, observed_from) if state.last_seen is not None else now
            )
            log.warning("heartbeat missing", subject=subject, kind=spec.subject)
            state = SubjectHealth(up=False, since=down_since, last_seen=state.last_seen)
            await self._store.save(subject, state)
        elif not state.alerted and state.since < observed_from:
            # Went quiet before a pause and was not reported yet: measure again from the resume.
            state = SubjectHealth(up=False, since=observed_from, last_seen=state.last_seen)
            await self._store.save(subject, state)

        if not state.alerted and now - state.since >= down_after_s:
            data: dict[str, Any] = {spec.subject: subject, "down_since": _iso(state.since)}
            if state.last_seen is not None:
                data["last_seen"] = _iso(state.last_seen)
            if self._details is not None:
                data |= await self._details(subject)
            await self._notify(
                NotificationRequest(kind=spec.down_kind, severity=Severity.CRITICAL, data=data)
            )
            await self._store.save(
                subject, SubjectHealth(up=False, since=state.since, alerted=True, last_seen=state.last_seen)
            )

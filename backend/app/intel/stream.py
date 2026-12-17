"""Bluesky Jetstream runtime (S6, M10): asset mentions per 15-minute bucket into ``community_metrics``.

Connection
- One WebSocket to ``IntelSettings.jetstream_url``; frames are parsed by ``app.intel.jetstream.parse_event``
  and counted by ``app.intel.mentions.BucketCounter`` (spam filters, one count per post URI).
- ``jetstream_duty_cycle`` below 1: connected from each full UTC hour for ``duty x 3600`` s, closed for the
  rest (bandwidth, risk E3-6). Only buckets observed from start to end are stored, so below 0.25 nothing is
  stored. With 1.0 the connection is never closed on purpose.
- A failed or dropped connection is retried after 1-60 s (full-jitter backoff); a connection that lasted 60 s
  resets the backoff. A connection without any frame for 60 s is replaced.

Cursor (unix µs of the last processed event, Redis ``intel:jetstream:cursor``)
- Reconnect after a drop: 5 s before the cursor. Jetstream replays from the cursor (inclusive, at least once);
  the counter keeps the post URIs of its open buckets and drops the repeats.
- First connection of a new counter (service start, start of a duty-cycle window): the start of the bucket
  that was still open at the cursor, so that bucket is counted whole (an empty counter cannot double count);
  without a cursor, the start of the current bucket.
- Never more than 30 minutes back, never before the start of the current duty-cycle window.

Buckets close on event time, once an event ``FLUSH_GRACE_US`` (10 s) past their end arrives: longer than the
5 s rewind, so replayed posts always fall into an open bucket. Closed buckets are stored (ON CONFLICT DO
NOTHING) with the same-hour baseline over the stored history (``app.intel.baseline``; None while too short).
A failed write is retried every 30 s. Heartbeat ``src:bluesky.jetstream`` every 10 s while frames arrive.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import random
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

import structlog
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from app.core.resilience.backoff import BackoffPolicy
from app.intel import jetstream
from app.intel.baseline import same_hour_baseline, z_score
from app.intel.mentions import AssetMatcher, BucketCount, BucketCounter
from app.notifier.health import SOURCE_HEARTBEAT_PREFIX
from app.repositories.community import CommunityMetric, insert_metrics, same_hour_history

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.core.config import IntelSettings
    from app.schemas.feeds import AliasesFile

log = structlog.get_logger(__name__)

SOURCE = "bluesky.jetstream"
SOURCE_KEY = f"{SOURCE_HEARTBEAT_PREFIX}{SOURCE}"
CURSOR_KEY = "intel:jetstream:cursor"
BUCKET_S = 900
HOUR_S = 3600
US = 1_000_000
BUCKET_US = BUCKET_S * US
RESUME_REWIND_US = 5 * US
FLUSH_GRACE_US = 10 * US
MAX_REPLAY_US = 1800 * US
# 20 of the 28 same-hour buckets of 7 days (SPEC §B.9), scaled down for duty cycles below 1.
BASELINE_MIN_SAMPLES = 20
BACKOFF_MIN_S = 1.0
STABLE_CONNECTION_S = 60.0
SILENCE_S = 60.0
HEARTBEAT_S = 10.0
CURSOR_SAVE_S = 5.0
WRITE_RETRY_S = 30.0
MAX_PENDING_ROWS = 5000
# A window ends when an event this far past its end arrived, or at the latest this long after it.
WINDOW_OVERRUN_S = 60.0
WINDOW_END = "duty-cycle window end"
_RECV_POLL_S = 1.0
_WAIT_STEP_S = 5.0


# --- pure parts ------------------------------------------------------------------------------------------


def duty_window(now_s: float, duty_cycle: float) -> tuple[float, float] | None:
    """The connected window ``(start_s, end_s)`` that contains ``now_s``, None in the closed part of the hour.

    A window opens at each full UTC hour and lasts ``duty_cycle x 3600`` s. With 1.0 it is unbounded
    (``-inf``, ``inf``): the connection is never closed on purpose."""
    if not 0 < duty_cycle <= 1:
        raise ValueError(f"duty_cycle must be in (0, 1], not {duty_cycle}")
    if duty_cycle >= 1:
        return (-math.inf, math.inf)
    start = now_s - now_s % HOUR_S
    end = start + duty_cycle * HOUR_S
    return (start, end) if now_s < end else None


def next_window_s(now_s: float) -> float:
    """Start of the next window: the next full UTC hour."""
    return now_s - now_s % HOUR_S + HOUR_S


def complete_buckets_per_hour(duty_cycle: float) -> int:
    """Buckets per hour observed from start to end with this duty cycle."""
    if duty_cycle >= 1:
        return HOUR_S // BUCKET_S
    return int(duty_cycle * HOUR_S) // BUCKET_S


def baseline_min_samples(duty_cycle: float) -> int:
    """Samples a baseline needs: 20 of 28 with every bucket observed, in proportion with fewer per hour."""
    per_hour = complete_buckets_per_hour(duty_cycle)
    return max(2, math.ceil(BASELINE_MIN_SAMPLES * per_hour / (HOUR_S // BUCKET_S)))


def _bucket_start(time_us: int) -> int:
    return time_us - time_us % BUCKET_US


def resume_cursor(
    *, last_us: int | None, stored_us: int | None, now_us: int, window_start_us: int | None = None
) -> int:
    """Jetstream cursor (unix µs) for the next connection.

    ``last_us``: newest event processed by the current counter (None for a new counter); ``stored_us``: the
    saved cursor. A reconnecting counter resumes ``RESUME_REWIND_US`` before ``last_us``; a new counter at the
    start of the bucket still open at ``stored_us`` (``stored_us - FLUSH_GRACE_US``), else of the current
    bucket. Never more than ``MAX_REPLAY_US`` back (a new counter: rounded up to a bucket start) and never
    before ``window_start_us``."""
    if last_us is not None:
        target = last_us - RESUME_REWIND_US
        floor = now_us - MAX_REPLAY_US
    else:
        target = _bucket_start(now_us if stored_us is None else stored_us - FLUSH_GRACE_US)
        floor = -(-(now_us - MAX_REPLAY_US) // BUCKET_US) * BUCKET_US
    if window_start_us is not None:
        floor = max(floor, window_start_us)
    return max(target, floor, jetstream.MIN_CURSOR_US)


def metric_rows(
    counts: Sequence[BucketCount],
    history: Mapping[str, Sequence[tuple[datetime, int]]],
    *,
    min_samples: int = BASELINE_MIN_SAMPLES,
) -> list[CommunityMetric]:
    """``community_metrics`` rows for closed bucket counts, with the same-hour baseline and z of each asset
    from ``history`` (asset -> (bucket start, mentions)); None while the history is too short."""
    rows: list[CommunityMetric] = []
    for count in counts:
        baseline = same_hour_baseline(history.get(count.asset, ()), count.bucket, min_samples=min_samples)
        mean, std, z = (None, None, None)
        if baseline is not None:
            mean, std = baseline
            z = z_score(count.mentions, mean, std)
        rows.append(
            CommunityMetric(
                bucket=count.bucket,
                asset_symbol=count.asset,
                mentions=count.mentions,
                unique_authors=count.unique_authors,
                spam_filtered=count.spam_filtered,
                baseline_mean=mean,
                baseline_std=std,
                z=z,
            )
        )
    return rows


# --- storage ---------------------------------------------------------------------------------------------


class CommunityRepository(Protocol):
    async def history(
        self, bucket: datetime, assets: Sequence[str]
    ) -> Mapping[str, Sequence[tuple[datetime, int]]]: ...

    async def insert(self, rows: Sequence[CommunityMetric]) -> int: ...


@dataclass(frozen=True, slots=True)
class SqlCommunityRepository:
    sessions: async_sessionmaker[AsyncSession]

    async def history(
        self, bucket: datetime, assets: Sequence[str]
    ) -> Mapping[str, Sequence[tuple[datetime, int]]]:
        async with self.sessions() as session:
            return await same_hour_history(session, bucket=bucket, assets=assets)

    async def insert(self, rows: Sequence[CommunityMetric]) -> int:
        async with self.sessions() as session, session.begin():
            return await insert_metrics(session, rows)


async def store_counts(
    repository: CommunityRepository, counts: Sequence[BucketCount], *, min_samples: int = BASELINE_MIN_SAMPLES
) -> int:
    """Store closed bucket counts with their baselines; returns the rows inserted (stored rows are kept)."""
    by_bucket: dict[datetime, list[BucketCount]] = {}
    for count in counts:
        by_bucket.setdefault(count.bucket, []).append(count)
    rows: list[CommunityMetric] = []
    for bucket in sorted(by_bucket):
        group = by_bucket[bucket]
        history = await repository.history(bucket, sorted({count.asset for count in group}))
        rows.extend(metric_rows(group, history, min_samples=min_samples))
    return await repository.insert(rows)


class _Writer:
    """Closed bucket counts waiting to be stored; a failed write is retried after ``WRITE_RETRY_S``."""

    def __init__(self, repository: CommunityRepository, clock: Clock, *, min_samples: int) -> None:
        self._repository = repository
        self._clock = clock
        self._min_samples = min_samples
        self._pending: list[BucketCount] = []
        self._next_attempt = 0.0

    def add(self, counts: Sequence[BucketCount]) -> None:
        self._pending.extend(counts)
        if len(self._pending) > MAX_PENDING_ROWS:
            dropped = len(self._pending) - MAX_PENDING_ROWS
            del self._pending[:dropped]
            log.error("community metrics backlog full; dropping oldest rows", dropped=dropped)
        self._next_attempt = 0.0

    async def write(self, *, force: bool = False) -> None:
        if not self._pending or (not force and self._clock.monotonic() < self._next_attempt):
            return
        pending = list(self._pending)
        try:
            inserted = await store_counts(self._repository, pending, min_samples=self._min_samples)
        except Exception as exc:
            self._next_attempt = self._clock.monotonic() + WRITE_RETRY_S
            log.warning(
                "community metrics write failed; retrying",
                rows=len(pending),
                retry_in_s=WRITE_RETRY_S,
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
            return
        del self._pending[: len(pending)]
        log.info(
            "community buckets stored",
            buckets=sorted({count.bucket.isoformat() for count in pending}),
            rows=len(pending),
            inserted=inserted,
        )


# --- runtime ---------------------------------------------------------------------------------------------


class _Connection(Protocol):
    async def recv(self) -> str | bytes: ...


def _connect(url: str, user_agent: str) -> AbstractAsyncContextManager[_Connection]:
    return ws_connect(
        url,
        open_timeout=15,
        close_timeout=5,
        max_size=2**20,
        ping_interval=20,
        ping_timeout=20,
        user_agent_header=user_agent,
    )


async def run_jetstream(
    *,
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    clock: Clock,
    settings: IntelSettings,
    assets: Sequence[str],
    aliases: AliasesFile,
    beat: Callable[[], None],
    stop: asyncio.Event,
) -> None:
    """Count Bluesky mentions of ``assets`` into ``community_metrics`` until ``stop`` is set (module
    docstring). Returns at once when ``settings.jetstream_enabled`` is false. ``beat`` is called at least
    every 5 s."""
    if not settings.jetstream_enabled:
        log.info("jetstream disabled (INTEL_JETSTREAM_ENABLED=false)")
        return
    runner = _Runner(
        repository=SqlCommunityRepository(sessions),
        redis=redis,
        clock=clock,
        settings=settings,
        assets=assets,
        aliases=aliases,
        beat=beat,
        stop=stop,
    )
    await runner.run()


class _Runner:
    def __init__(
        self,
        *,
        repository: CommunityRepository,
        redis: Redis,
        clock: Clock,
        settings: IntelSettings,
        assets: Sequence[str],
        aliases: AliasesFile,
        beat: Callable[[], None],
        stop: asyncio.Event,
    ) -> None:
        self._assets = tuple(sorted({asset.strip().upper() for asset in assets}))
        self._matcher = AssetMatcher.from_aliases(aliases, self._assets)
        self._redis = redis
        self._clock = clock
        self._settings = settings
        self._duty = settings.jetstream_duty_cycle
        self._beat = beat
        self._stop = stop
        self._writer = _Writer(repository, clock, min_samples=baseline_min_samples(self._duty))
        self._backoff = BackoffPolicy(base_s=BACKOFF_MIN_S, cap_s=60.0, max_attempts=1_000_000)
        self._rng = random.Random()  # noqa: S311  # jitter only
        self._failures = 0
        self._counter: BucketCounter | None = None
        self._last_us: int | None = None
        self._stored_us: int | None = None
        self._saved_us: int | None = None
        self._next_heartbeat = 0.0
        self._next_cursor_save = 0.0

    async def run(self) -> None:
        if complete_buckets_per_hour(self._duty) == 0:
            log.warning("jetstream duty cycle below 0.25 observes no whole bucket; nothing is stored")
        self._stored_us = await self._load_cursor()
        try:
            while not self._stop.is_set():
                self._beat()
                now_s = self._clock.time()
                window = duty_window(now_s, self._duty)
                if window is None:
                    await self._pause(next_window_s(now_s))
                    continue
                reason = await self._connect_once(window)
                if self._stop.is_set() or reason == WINDOW_END:
                    continue
                self._failures += 1
                delay = max(BACKOFF_MIN_S, self._backoff.delay(min(self._failures, 10), self._rng))
                log.warning("jetstream disconnected", reason=reason, reconnect_in_s=round(delay, 1))
                await self._wait(delay)
        finally:
            with contextlib.suppress(Exception):
                await self._save_cursor()
            with contextlib.suppress(Exception):
                await self._writer.write(force=True)

    async def _connect_once(self, window: tuple[float, float]) -> str:
        start_s, end_s = window
        if self._counter is None:
            self._counter = BucketCounter(assets=self._assets, bucket_s=BUCKET_S)
            self._last_us = None
        now_us = int(self._clock.time() * US)
        cursor = resume_cursor(
            last_us=self._last_us,
            stored_us=self._stored_us,
            now_us=now_us,
            window_start_us=None if math.isinf(start_s) else int(start_s * US),
        )
        url = jetstream.stream_url(self._settings.jetstream_url, cursor_us=cursor)
        connected_at: float | None = None
        reason = "closed by server"
        try:
            async with _connect(url, self._settings.user_agent) as ws:
                connected_at = self._clock.monotonic()
                log.info("jetstream connected", cursor_us=cursor, replay_s=round((now_us - cursor) / US, 1))
                reason = await self._receive(ws, end_s)
        except (OSError, TimeoutError, WebSocketException) as exc:
            reason = f"{type(exc).__name__}: {exc}"[:300]
        if connected_at is not None and self._clock.monotonic() - connected_at >= STABLE_CONNECTION_S:
            self._failures = 0
        await self._save_cursor()
        await self._hset({"connected": "0", "last_error": reason})
        return reason

    async def _receive(self, ws: _Connection, end_s: float) -> str:
        bounded = not math.isinf(end_s)
        end_us = int(end_s * US) + FLUSH_GRACE_US if bounded else 0
        last_frame = self._clock.monotonic()
        while not self._stop.is_set():
            if bounded and (
                (self._last_us is not None and self._last_us >= end_us)
                or self._clock.time() >= end_s + WINDOW_OVERRUN_S
            ):
                log.info("jetstream duty-cycle window ended", next_window_s=next_window_s(end_s))
                return WINDOW_END
            if self._clock.monotonic() - last_frame >= SILENCE_S:
                return f"no frame for {SILENCE_S:.0f}s"
            try:
                # recv() is cancel-safe in websockets >= 13, so polling with a timeout loses no data.
                raw = await asyncio.wait_for(ws.recv(), timeout=_RECV_POLL_S)
            except TimeoutError:
                self._beat()
                await self._writer.write()
                continue
            last_frame = self._clock.monotonic()
            self._beat()
            await self._handle(raw)
        return "stopping"

    async def _handle(self, raw: str | bytes) -> None:
        event = jetstream.parse_event(raw)
        counter = self._counter
        if event is None or counter is None:
            return
        if isinstance(event, jetstream.Post):
            counter.add(event, self._matcher.assets_in(event.text))
            time_us = event.time_us
        else:
            time_us = event
        if self._last_us is None or time_us > self._last_us:
            self._last_us = time_us
        rows = counter.flush(max(0, self._last_us - FLUSH_GRACE_US))
        if rows:
            self._writer.add(rows)
        await self._writer.write()
        now = self._clock.monotonic()
        if now >= self._next_heartbeat:
            self._next_heartbeat = now + HEARTBEAT_S
            await self._hset(
                {
                    "ts": f"{self._clock.time():.3f}",
                    "connected": "1",
                    "last_error": "",
                    "last_event_us": str(self._last_us),
                }
            )
        if now >= self._next_cursor_save:
            self._next_cursor_save = now + CURSOR_SAVE_S
            await self._save_cursor()

    async def _pause(self, until_s: float) -> None:
        """Closed part of a duty cycle: the counter's open buckets are partial and dropped."""
        if self._counter is not None:
            self._counter = None
            self._last_us = None
        await self._hset({"connected": "0", "last_error": "duty-cycle pause"})
        log.info("jetstream paused (duty cycle)", until_s=until_s)
        while not self._stop.is_set():
            remaining = until_s - self._clock.time()
            if remaining <= 0:
                return
            self._beat()
            await self._writer.write()
            await self._wait(min(remaining, _WAIT_STEP_S))

    async def _wait(self, seconds: float) -> None:
        remaining = seconds
        while remaining > 0 and not self._stop.is_set():
            step = min(remaining, _WAIT_STEP_S)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=step)
            remaining -= step
            self._beat()

    async def _load_cursor(self) -> int | None:
        try:
            raw = await self._redis.get(CURSOR_KEY)
        except Exception as exc:
            log.warning("jetstream cursor not readable", error=f"{type(exc).__name__}: {exc}"[:300])
            return None
        if raw is None:
            return None
        try:
            cursor = int(raw)
        except ValueError:
            cursor = 0
        if cursor < jetstream.MIN_CURSOR_US:
            log.warning("ignoring invalid jetstream cursor", value=str(raw)[:40])
            return None
        return cursor

    async def _save_cursor(self) -> None:
        if self._last_us is None or self._last_us == self._saved_us:
            return
        cursor = self._last_us
        try:
            await self._redis.set(CURSOR_KEY, str(cursor))
        except Exception as exc:
            log.warning("jetstream cursor not saved", error=f"{type(exc).__name__}: {exc}"[:300])
            return
        self._saved_us = self._stored_us = cursor

    async def _hset(self, mapping: Mapping[str, str]) -> None:
        with contextlib.suppress(Exception):
            await self._redis.hset(SOURCE_KEY, mapping={key: value for key, value in mapping.items()})

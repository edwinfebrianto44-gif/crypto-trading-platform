"""Jetstream runtime against a local fake Jetstream (``websockets.serve``): the client reconnects with the
cursor, no post is counted twice and the closed buckets land in ``community_metrics``."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from websockets.asyncio.server import ServerConnection, serve

from app.core.clock import SystemClock
from app.core.config import IntelSettings
from app.intel import jetstream
from app.intel.mentions import AssetMatcher, BucketCounter
from app.intel.stream import CURSOR_KEY, FLUSH_GRACE_US, RESUME_REWIND_US, SOURCE_KEY, run_jetstream
from app.models.intel import community_metrics
from app.repositories.community import CommunityMetric, insert_metrics
from app.schemas.feeds import AliasesFile

pytestmark = pytest.mark.integration

FRAMES = Path(__file__).resolve().parents[1] / "unit" / "data" / "community" / "jetstream_v1.jsonl"
US = 1_000_000
T0 = datetime(2026, 12, 15, 10, tzinfo=UTC)  # a bucket and hour start
T0_US = int(T0.timestamp()) * US
CUT = 70  # the first connection is closed after this frame
ASSETS = ("BTC", "ETH")
ALIASES = AliasesFile(assets={"BTC": ["bitcoin"], "ETH": ["ethereum", "ether"]})
# Made-up texts (the recorded ones were removed for privacy); {n} keeps them unique (no duplicate-text spam).
TEXTS = ("BTC breaking out {n}", "ethereum gas is cheap {n}", "$BTC and $ETH both green {n}", "lunch {n}")


class ShiftedClock(SystemClock):
    """Real time shifted so that it starts at ``start`` (the era of the rewritten frame times)."""

    def __init__(self, start: datetime) -> None:
        self._offset = start.timestamp() - time.time()

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.time(), UTC)

    def time(self) -> float:
        return time.time() + self._offset


def make_frames() -> list[tuple[int, str]]:
    """(time_us, frame): the recorded frames with made-up texts, spread over three buckets (dense just before
    the cut, so the replay repeats several posts), then an identity frame that closes the third bucket."""
    frames: list[tuple[int, str]] = []
    moment = T0_US + 5 * US
    for index, line in enumerate(FRAMES.read_text(encoding="utf-8").splitlines()):
        message = json.loads(line)
        message["time_us"] = moment
        commit = message.get("commit")
        if isinstance(commit, dict) and isinstance(commit.get("record"), dict):
            commit["record"]["text"] = TEXTS[index % len(TEXTS)].format(n=index)
        frames.append((moment, json.dumps(message)))
        moment += US * 4 // 5 if CUT - 8 <= index < CUT else 19 * US
    end = T0_US + 2700 * US + FLUSH_GRACE_US + US
    closer = {"did": "did:plc:closer", "time_us": end, "kind": "identity", "identity": {}}
    frames.append((end, json.dumps(closer)))
    return frames


def reference_counts(frames: list[tuple[int, str]]) -> dict[tuple[datetime, str], tuple[int, int, int]]:
    """Counts of one clean pass over the frames: what the client must store despite the replay."""
    matcher = AssetMatcher.from_aliases(ALIASES, ASSETS)
    counter = BucketCounter(assets=ASSETS)
    for _, frame in frames:
        event = jetstream.parse_event(frame)
        if isinstance(event, jetstream.Post):
            counter.add(event, matcher.assets_in(event.text))
    rows = counter.flush(frames[-1][0] - FLUSH_GRACE_US)
    return {(row.bucket, row.asset): (row.mentions, row.unique_authors, row.spam_filtered) for row in rows}


class FakeJetstream:
    """Replays frames from the requested cursor (inclusive); the first connection is closed after ``CUT``."""

    def __init__(self, frames: list[tuple[int, str]]) -> None:
        self.frames = frames
        self.cursors: list[int | None] = []
        self.cut_at_us = 0

    async def handler(self, ws: ServerConnection) -> None:
        assert ws.request is not None
        query = parse_qs(urlsplit(ws.request.path).query)
        assert query["wantedCollections"] == ["app.bsky.feed.post"]
        cursor = int(query["cursor"][0]) if "cursor" in query else None
        self.cursors.append(cursor)
        first = len(self.cursors) == 1
        for index, (moment, frame) in enumerate(self.frames):
            if cursor is not None and moment < cursor:
                continue
            await ws.send(frame)
            if first and index == CUT:
                self.cut_at_us = moment
                await ws.close(code=1011, reason="test drop")
                return
        await ws.wait_closed()


async def stored_rows(sessions: async_sessionmaker[AsyncSession]) -> list[CommunityMetric]:
    column = community_metrics.c
    async with sessions() as session:
        result = await session.execute(
            select(
                column.bucket,
                column.asset_symbol,
                column.mentions,
                column.unique_authors,
                column.spam_filtered,
                column.baseline_mean,
                column.baseline_std,
                column.z,
                column.source,
            )
            .where(column.bucket >= T0)
            .order_by(column.bucket, column.asset_symbol)
        )
        return [CommunityMetric(*row) for row in result.all()]


async def row_count(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session:
        stmt = select(func.count()).select_from(community_metrics).where(community_metrics.c.bucket >= T0)
        return int((await session.execute(stmt)).scalar_one())


async def test_reconnect_resumes_from_the_cursor_without_double_counting(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis
) -> None:
    frames = make_frames()
    expected = reference_counts(frames)
    assert len(expected) == 6  # three closed buckets x two assets
    # Same-hour BTC history of the 7 previous days: BTC rows get a baseline, ETH rows do not.
    history = [
        CommunityMetric(
            bucket=T0 - timedelta(days=day) + timedelta(minutes=15 * quarter),
            asset_symbol="BTC",
            mentions=2 + 2 * (quarter % 2),
            unique_authors=2,
            spam_filtered=0,
        )
        for day in range(1, 8)
        for quarter in range(4)
    ]
    async with sessions() as session, session.begin():
        assert await insert_metrics(session, history) == 28

    fake = FakeJetstream(frames)
    async with serve(fake.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = IntelSettings(
            jetstream_enabled=True,
            jetstream_url=f"ws://127.0.0.1:{port}/subscribe?wantedCollections=app.bsky.feed.post",
            jetstream_duty_cycle=1.0,
        )
        stop = asyncio.Event()
        beats: list[float] = []
        task = asyncio.create_task(
            run_jetstream(
                sessions=sessions,
                redis=redis_client,
                clock=ShiftedClock(T0 + timedelta(seconds=30)),
                settings=settings,
                assets=list(ASSETS),
                aliases=ALIASES,
                beat=lambda: beats.append(time.monotonic()),
                stop=stop,
            )
        )
        try:
            async with asyncio.timeout(30):
                while await row_count(sessions) < len(expected):
                    assert not task.done(), "run_jetstream ended early"
                    await asyncio.sleep(0.2)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=15)

    # First connection: no saved cursor, so the start of the current bucket; then 5 s before the last event.
    assert fake.cursors == [T0_US, fake.cut_at_us - RESUME_REWIND_US]
    replayed = [
        frame
        for moment, frame in frames[: CUT + 1]
        if moment >= fake.cursors[1] and isinstance(jetstream.parse_event(frame), jetstream.Post)
    ]
    assert len(replayed) >= 3

    rows = await stored_rows(sessions)
    assert {
        (row.bucket, row.asset_symbol): (row.mentions, row.unique_authors, row.spam_filtered) for row in rows
    } == expected
    assert sum(row.mentions for row in rows) > 0
    assert {row.source for row in rows} == {"bluesky"}
    for row in rows:
        if row.asset_symbol == "BTC":
            assert row.baseline_mean == pytest.approx(3.0)
            assert row.z is not None
        else:
            assert (row.baseline_mean, row.baseline_std, row.z) == (None, None, None)

    assert int(await redis_client.get(CURSOR_KEY) or 0) == frames[-1][0]
    heartbeat = await redis_client.hgetall(SOURCE_KEY)
    assert heartbeat  # ts, connected, last_error, last_event_us
    assert beats

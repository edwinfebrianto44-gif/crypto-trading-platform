"""Service paper against the real database and Redis: what it sends, once, in which order.

Uses the synthetic market of test_paper_verify (T0 = 07:00 WIB; X2 exits of all five assets at T0 + 8h).
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.bus import StreamPublisher
from app.core.clock import FakeClock
from app.core.config import PaperSettings
from app.notifier.messages import NotificationKind, NotificationRequest
from app.paper import store
from app.paper.engine import PaperEngine
from app.services.paper import PaperService
from tests.integration import test_paper_verify as market
from tests.integration.test_bot_flow import outbox
from tests.integration.test_paper_verify import T0, jump

pytestmark = pytest.mark.integration
prepared = market.prepared
clean_paper_tables = market.clean_paper_tables


async def sent(redis: Redis) -> list[tuple[uuid.UUID, NotificationRequest]]:
    return [(e.event_id, NotificationRequest.model_validate(e.payload)) for e in await outbox(redis)]


async def test_the_service_sends_each_message_once(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    ctx: Any = SimpleNamespace(clock=clock, session_factory=sessions, publisher=StreamPublisher(redis_client))
    service = PaperService(PaperSettings())
    engine = PaperEngine(sessions, clock)

    async def tick_at(delta: timedelta) -> None:
        jump(clock, T0 + delta)
        await service._tick(ctx, engine)

    await tick_at(timedelta(seconds=5))  # start; the fill minute has not closed
    await tick_at(timedelta(minutes=2, seconds=30))  # initial fills: start message; daily check (06:30 WIB)
    await tick_at(timedelta(minutes=6))  # 07:06 WIB: daily report
    first = await sent(redis_client)
    assert [r.kind for _, r in first] == [
        NotificationKind.PAPER_STARTED,
        NotificationKind.PAPER_DAILY,
    ]
    started = first[0][1].data
    assert len(started["fills"]) == 5

    for hours in range(1, 9):  # hourly marks and the decisions up to T0 + 8h (X2 exits)
        await tick_at(timedelta(hours=hours, minutes=1))
    await tick_at(timedelta(hours=8, minutes=3))  # the exits' fills; 15:03 WIB, outside the quiet hours
    await tick_at(timedelta(hours=8, minutes=4))  # nothing new
    after = await sent(redis_client)
    kinds = Counter(r.kind for _, r in after)
    assert kinds == {
        NotificationKind.PAPER_STARTED: 1,
        NotificationKind.PAPER_DAILY: 1,
        NotificationKind.PAPER_TRADE: 5,
    }
    assert len({event for event, _ in after}) == len(after)  # every message has its own ID
    trades = [r.data for _, r in after if r.kind is NotificationKind.PAPER_TRADE]
    assert {(t["side"], t["reasons"][0]) for t in trades} == {("sell", "X2")}
    assert all("pnl_idr" in t for t in trades)

    async with sessions() as session:
        checks = await store.events(session, prepared, kind="daily_check")
    assert len(checks) == 1
    assert checks[0].details["ok"] is True, checks[0].details.get("problems")


async def test_a_restarted_service_sends_nothing_twice(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    clock = FakeClock(T0 + timedelta(seconds=5))
    ctx: Any = SimpleNamespace(clock=clock, session_factory=sessions, publisher=StreamPublisher(redis_client))
    for delta in (timedelta(seconds=5), timedelta(minutes=3), timedelta(minutes=7)):
        jump(clock, T0 + delta)
        await PaperService(PaperSettings())._tick(ctx, PaperEngine(sessions, clock))
    before = [event for event, _ in await sent(redis_client)]
    # A new process at the same moment: the cursor and the report markers live in the database.
    await PaperService(PaperSettings())._tick(ctx, PaperEngine(sessions, clock))
    after = [event for event, _ in await sent(redis_client)]
    assert after == before

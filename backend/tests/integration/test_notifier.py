"""Outbox delivery and daily report queries against the real database (Telegram is faked)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.bus import PermanentMessageError
from app.core.clock import FakeClock
from app.core.events import EventEnvelope, EventTypes
from app.core.resilience.backoff import BackoffPolicy, RetryExhaustedError, TransientError
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.models import Notification
from app.notifier.delivery import OutboxDelivery
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.reports import DAILY_REPORT_JOB, collect_health_snapshot, report_already_sent
from app.notifier.telegram import TelegramPermanentError
from app.repositories.system import finish_job_run, start_job_run

pytestmark = pytest.mark.integration

CHAT_ID = 8123456789


class FakeSender:
    def __init__(self, outcomes: list[Exception | int] | None = None) -> None:
        self.outcomes = list(outcomes or [])
        self.calls: list[tuple[int, str, bool]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
    ) -> int:
        self.calls.append((chat_id, text, disable_notification))
        outcome = self.outcomes.pop(0) if self.outcomes else 100 + len(self.calls)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_delivery(
    sessions: async_sessionmaker[AsyncSession], sender: FakeSender, clock: FakeClock, **overrides: object
) -> OutboxDelivery:
    options: dict[str, object] = {
        "sessions": sessions,
        "sender": sender,
        "chat_id": CHAT_ID,
        "limiter": TokenBucket("test", InMemoryBucketStore(), TokenBucketConfig(10, 10), clock=clock),
        "clock": clock,
        "max_message_age_s": 3600.0,
        "send_policy": BackoffPolicy(base_s=0.01, cap_s=0.02, max_attempts=2),
    }
    return OutboxDelivery(**(options | overrides))  # type: ignore[arg-type]


def envelope(clock: FakeClock, request: NotificationRequest | None = None) -> EventEnvelope:
    request = request or NotificationRequest(kind=NotificationKind.TEST, silent=True)
    return EventEnvelope.create(
        type=EventTypes.NOTIFICATION_REQUESTED,
        producer="tests",
        clock=clock,
        payload=request.model_dump(mode="json"),
    )


async def notification_rows(engine: AsyncEngine) -> list[tuple[str, int, int | None]]:
    async with engine.connect() as connection:
        result = await connection.execute(
            select(Notification.status, Notification.attempts, Notification.telegram_message_id)
        )
        return [tuple(row) for row in result.all()]  # type: ignore[misc]


async def test_delivers_once_even_when_redelivered(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    sender = FakeSender([555])
    delivery = make_delivery(sessions, sender, clock)
    message = envelope(clock)
    await delivery(message)
    await delivery(message)
    assert len(sender.calls) == 1
    chat_id, text, silent = sender.calls[0]
    assert (chat_id, silent) == (CHAT_ID, True)
    assert "PESAN UJI" in text
    assert await notification_rows(engine) == [("sent", 1, 555)]


async def test_expired_message_is_not_sent(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    sender = FakeSender()
    message = envelope(clock)
    clock.advance(7200)
    await make_delivery(sessions, sender, clock)(message)
    assert sender.calls == []
    assert await notification_rows(engine) == [("expired", 0, None)]


async def test_permanent_rejection_is_recorded_and_acknowledged(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    sender = FakeSender([TelegramPermanentError("sendMessage", 403, "bot was blocked by the user")])
    await make_delivery(sessions, sender, clock)(envelope(clock))
    assert await notification_rows(engine) == [("failed", 1, None)]


async def test_transient_failures_retry_then_give_up(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    sender = FakeSender([TransientError("503")] * 10)
    delivery = make_delivery(sessions, sender, clock, max_delivery_cycles=2)
    message = envelope(clock)
    with pytest.raises(RetryExhaustedError):
        await delivery(message)  # cycle 1: left pending for redelivery
    assert await notification_rows(engine) == [("pending", 1, None)]
    await delivery(message)  # cycle 2: final
    assert await notification_rows(engine) == [("failed", 2, None)]
    assert len(sender.calls) == 4


async def test_invalid_request_is_a_permanent_message_error(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    bad = EventEnvelope.create(
        type=EventTypes.NOTIFICATION_REQUESTED, producer="tests", clock=clock, payload={"kind": "unknown"}
    )
    with pytest.raises(PermanentMessageError):
        await make_delivery(sessions, FakeSender(), clock)(bad)


async def test_daily_report_dedupe_and_snapshot(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    today = date(2026, 1, 1)
    async with sessions() as session:
        assert not await report_already_sent(session, today)
    async with sessions() as session, session.begin():
        job_id = await start_job_run(
            session, service="notifier", job=DAILY_REPORT_JOB, details={"report_date": today.isoformat()}
        )
        await finish_job_run(session, job_id, succeeded=True, details={"report_date": today.isoformat()})
    async with sessions() as session:
        assert await report_already_sent(session, today)
        assert not await report_already_sent(session, today + timedelta(days=1))
        snapshot = await collect_health_snapshot(
            session, redis_client, services={"notifier": True, "ingestor": False}, now=clock.now()
        )
    assert snapshot["services"] == [{"name": "notifier", "up": True}, {"name": "ingestor", "up": False}]
    assert snapshot["db_size_bytes"] > 0
    assert snapshot["redis_used_bytes"] > 0
    assert snapshot["dead_letters"] == 0

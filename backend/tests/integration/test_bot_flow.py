"""Bot against the real database and Redis, with a fake Telegram: exactly-once replies, offsets, conflicts."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.bus import ENVELOPE_FIELD, StreamPublisher
from app.core.clock import FakeClock
from app.core.config import BotSettings, NotifierSettings, TelegramSettings
from app.core.events import EventEnvelope, Streams
from app.core.resilience.backoff import BackoffPolicy
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.models import BotState, Notification, TelegramUpdate
from app.notifier.delivery import OutboxDelivery
from app.notifier.messages import NotificationCategory, NotificationKind, NotificationRequest
from app.notifier.reports import collect_health_snapshot
from app.notifier.telegram import TelegramConflictError
from app.repositories.telegram import delete_updates_before, load_offset
from app.services.bot import BotService
from app.telegram.guard import BLOCKED_KEY, ConflictState, PollerLock
from app.telegram.poller import UpdatePoller, UpdateRetryError
from app.telegram.router import CommandRateLimiter, reply_event_id
from app.telegram.status import status_snapshot

pytestmark = pytest.mark.integration

OWNER = 248936256
BOT_ID = 1234567890


def message(update_id: int, text: str, *, user: int = OWNER) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id + 500,
            "from": {"id": user},
            "chat": {"id": user, "type": "private"},
            "date": 1_796_800_000,
            "text": text,
        },
    }


class FakeTelegram:
    """getUpdates like the Bot API server (tdlib TQueue.get).

    An offset inside the queue confirms and drops the updates below it. An offset more than 10 beyond the
    queue tail is out of range and answered from the head of the queue.
    """

    def __init__(self, updates: list[dict[str, Any]]) -> None:
        self.offsets: list[int | None] = []
        self.reset_ids(updates)

    def reset_ids(self, updates: list[dict[str, Any]]) -> None:
        """New pending updates whose IDs start anywhere, as after a week without updates."""
        self.pending = list(updates)
        self.tail = max((u["update_id"] for u in updates), default=0) + 1

    async def get_updates(
        self, *, offset: int | None, timeout_s: int, allowed_updates: Sequence[str]
    ) -> list[dict[str, Any]]:
        self.offsets.append(offset)
        if offset is not None and offset <= self.tail + 10:
            self.pending = [u for u in self.pending if u["update_id"] >= offset]
        return list(self.pending)


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, int | None]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
    ) -> int:
        self.sent.append((text, reply_to_message_id))
        return len(self.sent)


def make_poller(
    source: FakeTelegram,
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    clock: FakeClock,
    *,
    status: Any = None,
    bot_id: int = BOT_ID,
) -> UpdatePoller:
    async def default_status() -> dict[str, Any]:
        return await status_snapshot(sessions=sessions, redis=redis, clock=clock, settings=NotifierSettings())

    return UpdatePoller(
        source=source,
        sessions=sessions,
        publisher=StreamPublisher(redis),
        clock=clock,
        bot_id=bot_id,
        bot_username="cnyocrypto_bot",
        chat_id=OWNER,
        allowed_users=frozenset({OWNER}),
        limiter=CommandRateLimiter(30, clock),
        status=status or default_status,
        poll_timeout_s=1,
        max_text_chars=1000,
        reply_ttl_s=900,
    )


async def outbox(redis: Redis) -> list[EventEnvelope]:
    entries = await redis.xrange(Streams.ALERTS_OUTBOX)
    return [EventEnvelope.model_validate_json(fields[ENVELOPE_FIELD]) for _, fields in entries]


def delivery(
    sessions: async_sessionmaker[AsyncSession], sender: FakeSender, clock: FakeClock
) -> OutboxDelivery:
    return OutboxDelivery(
        sessions=sessions,
        sender=sender,
        chat_id=OWNER,
        limiter=TokenBucket("test", InMemoryBucketStore(), TokenBucketConfig(50, 50), clock=clock),
        clock=clock,
        max_message_age_s=3600.0,
        send_policy=BackoffPolicy(base_s=0.01, cap_s=0.02, max_attempts=2),
    )


async def statuses(sessions: async_sessionmaker[AsyncSession]) -> dict[int, tuple[str, str]]:
    async with sessions() as session:
        rows = (
            await session.execute(
                select(TelegramUpdate.update_id, TelegramUpdate.status, TelegramUpdate.result)
            )
        ).all()
    return {r.update_id: (r.status, r.result.get("reason", "")) for r in rows}


async def test_commands_are_answered_once_and_the_offset_advances(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    source = FakeTelegram([message(10, "/help"), message(11, "/status"), message(12, "/status", user=111)])
    poller = make_poller(source, sessions, redis_client, clock)
    assert await poller.poll_once() == 3
    assert await statuses(sessions) == {
        10: ("handled", "command:help"),
        11: ("handled", "command:status"),
        12: ("rejected", "sender_not_allowed"),
    }
    async with sessions() as session:
        assert await load_offset(session, bot_id=BOT_ID) == 13
    replies = await outbox(redis_client)
    assert [e.event_id for e in replies] == [reply_event_id(BOT_ID, 10), reply_event_id(BOT_ID, 11)]
    requests = [NotificationRequest.model_validate(e.payload) for e in replies]
    assert [r.kind for r in requests] == [NotificationKind.REPLY_HELP, NotificationKind.REPLY_STATUS]
    assert all(r.category is NotificationCategory.REPLY for r in requests)
    assert [r.reply_to_message_id for r in requests] == [510, 511]
    assert requests[1].data["services"][0] == {"name": "bot", "up": True}

    # The next poll confirms everything up to the stored offset and finds nothing new.
    assert await poller.poll_once() == 0
    assert source.offsets[-1] == 13


async def test_a_crash_before_the_update_is_finished_does_not_duplicate_the_reply(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    first = make_poller(FakeTelegram([message(20, "/help")]), sessions, redis_client, clock)
    await first.poll_once()
    # Simulate a crash after the reply was published but before the update and offset were stored.
    async with sessions() as session, session.begin():
        await session.execute(update(TelegramUpdate).values(status="received"))
        await session.execute(text("DELETE FROM bot_state"))
    restarted = make_poller(FakeTelegram([message(20, "/help")]), sessions, redis_client, clock)
    await restarted.poll_once()

    replies = await outbox(redis_client)
    assert len(replies) == 2
    assert replies[0].event_id == replies[1].event_id
    sender = FakeSender()
    deliver = delivery(sessions, sender, clock)
    for envelope in replies:
        await deliver(envelope)
    assert len(sender.sent) == 1
    assert sender.sent[0][1] == 520  # sent as a reply to the command
    async with sessions() as session:
        assert (await session.execute(select(Notification.status))).scalars().all() == ["sent"]


async def test_update_ids_restarted_by_telegram_are_still_answered(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    source = FakeTelegram([message(90_000, "/help")])
    poller = make_poller(source, sessions, redis_client, clock)
    assert await poller.poll_once() == 1
    # A week without updates: Telegram restarts the IDs at a random number, here far below the offset.
    source.reset_ids([message(1_200, "/status")])
    assert await poller.poll_once() == 1
    assert await poller.poll_once() == 0
    assert source.offsets == [None, 90_001, 1_201]
    assert (await statuses(sessions))[1_200] == ("handled", "command:status")
    async with sessions() as session:
        assert await load_offset(session, bot_id=BOT_ID) == 1_201


async def test_the_offset_of_another_bot_is_not_used(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    await make_poller(FakeTelegram([message(70, "/help")]), sessions, redis_client, clock).poll_once()
    # TELEGRAM_BOT_TOKEN now belongs to another bot, whose update IDs are unrelated.
    other_bot = FakeTelegram([message(5, "/help")])
    assert await make_poller(other_bot, sessions, redis_client, clock, bot_id=BOT_ID + 1).poll_once() == 1
    assert other_bot.offsets == [None]
    async with sessions() as session:
        assert await load_offset(session, bot_id=BOT_ID) is None
        assert await load_offset(session, bot_id=BOT_ID + 1) == 6


async def test_an_update_that_keeps_failing_is_skipped_after_three_tries(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    async def broken() -> dict[str, Any]:
        raise KeyError("bug")

    source = FakeTelegram([message(30, "/status"), message(31, "/help")])
    poller = make_poller(source, sessions, redis_client, clock, status=broken)
    for _ in range(2):
        with pytest.raises(UpdateRetryError):
            await poller.poll_once()
    assert await poller.poll_once() == 2  # third failure: given up, then the next update is answered
    assert await statuses(sessions) == {30: ("failed", "processing_error"), 31: ("handled", "command:help")}
    assert [e.event_id for e in await outbox(redis_client)] == [reply_event_id(BOT_ID, 31)]


async def test_infrastructure_errors_do_not_count_against_the_update(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    calls = 0

    async def flaky() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls <= 5:
            raise ConnectionRefusedError("database restarting")
        return {}

    poller = make_poller(FakeTelegram([message(40, "/status")]), sessions, redis_client, clock, status=flaky)
    for _ in range(5):
        with pytest.raises(ConnectionRefusedError):
            await poller.poll_once()
    assert await poller.poll_once() == 1
    async with sessions() as session:
        row = (
            await session.execute(select(TelegramUpdate).where(TelegramUpdate.update_id == 40))
        ).scalar_one()
    assert (row.status, row.attempts) == ("handled", 0)


async def test_expired_reply_is_not_sent(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    await make_poller(FakeTelegram([message(50, "/help")]), sessions, redis_client, clock).poll_once()
    clock.advance(901)
    sender = FakeSender()
    (envelope,) = await outbox(redis_client)
    await delivery(sessions, sender, clock)(envelope)
    assert sender.sent == []
    async with sessions() as session:
        assert (await session.execute(select(Notification.status))).scalars().all() == ["expired"]


async def test_poller_lock_allows_one_process(redis_client: Redis) -> None:
    first = PollerLock(redis_client, token="a", ttl_s=60)
    second = PollerLock(redis_client, token="b", ttl_s=60)
    assert await first.hold()
    assert await first.hold()  # refresh
    assert not await second.hold()
    await second.release()  # not the owner: no effect
    assert not await second.hold()
    await first.release()
    assert await second.hold()


async def test_conflict_episode_ends_only_after_polling_stays_up(
    redis_client: Redis, clock: FakeClock
) -> None:
    state = ConflictState(redis_client, clock=clock, settle_s=60)
    assert await state.mark_blocked("Conflict: terminated by other getUpdates request")
    assert not await state.mark_blocked("again")
    assert await redis_client.get(BLOCKED_KEY) == "Conflict: terminated by other getUpdates request"
    assert not await state.mark_working()  # the success streak starts here
    clock.advance(59)
    assert not await state.mark_working()
    assert not await state.mark_blocked("again")  # resets the streak, still the same episode
    clock.advance(60)
    assert not await state.mark_working()
    clock.advance(60)
    assert await state.mark_working()
    assert not await state.mark_working()
    assert await redis_client.get(BLOCKED_KEY) is None


async def test_conflict_episode_survives_a_restart(redis_client: Redis, clock: FakeClock) -> None:
    assert await ConflictState(redis_client, clock=clock, settle_s=60).mark_blocked("Conflict")
    restarted = ConflictState(redis_client, clock=clock, settle_s=60)
    assert not await restarted.mark_blocked("Conflict")  # no second alert after the restart
    assert not await restarted.mark_working()
    clock.advance(60)
    assert await restarted.mark_working()


class ScriptedPoller:
    def __init__(self, outcomes: list[Exception | int]) -> None:
        self.outcomes = outcomes

    async def poll_once(self) -> int:
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class NoWebhook:
    async def get_webhook_info(self) -> str:
        return ""


async def test_polling_conflict_sends_one_alert_and_one_recovery(
    redis_client: Redis, clock: FakeClock
) -> None:
    service = BotService(
        TelegramSettings(bot_token="123456789:AAH4fakeTokenValue_abcdefghijklmnopqr", chat_id=OWNER),
        BotSettings(conflict_retry_s=10),
        NotifierSettings(),
    )
    ctx = SimpleNamespace(publisher=StreamPublisher(redis_client), clock=clock, service_name="bot")
    conflict = TelegramConflictError("getUpdates", "Conflict: terminated by other getUpdates request")
    # Another stack with the same token takes turns with this one (409, short success, 409, ...), then stops.
    poller = ScriptedPoller([conflict, 0, conflict, 0, conflict, 0, 0, 0])
    state = ConflictState(redis_client, clock=clock, settle_s=30)
    waits: list[float] = []
    for _ in range(8):
        waits.append(await service._poll(ctx, NoWebhook(), poller, state))  # type: ignore[arg-type]
        clock.advance(20)
    assert waits == [10, 0.0, 10, 0.0, 10, 0.0, 0.0, 0.0]
    requests = [NotificationRequest.model_validate(e.payload) for e in await outbox(redis_client)]
    assert [r.kind for r in requests] == [
        NotificationKind.BOT_POLLING_BLOCKED,
        NotificationKind.BOT_POLLING_RESUMED,
    ]
    assert requests[0].data["detail"] == "Conflict: terminated by other getUpdates request"
    assert requests[0].category is NotificationCategory.SYSTEM
    assert requests[1].data == {"stable_s": 30}


async def test_old_updates_are_removed_and_counted_in_the_daily_report(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    await make_poller(
        FakeTelegram([message(60, "/help"), message(61, "/help", user=7)]), sessions, redis_client, clock
    ).poll_once()
    async with sessions() as session:
        snapshot = await collect_health_snapshot(session, redis_client, services={}, now=clock.now())
    assert snapshot["bot_24h"] == {"handled": 1, "rejected": 1}
    async with sessions() as session, session.begin():
        await session.execute(
            update(TelegramUpdate)
            .where(TelegramUpdate.update_id == 60)
            .values(received_at=clock.now() - timedelta(days=91))
        )
        assert await delete_updates_before(session, clock.now() - timedelta(days=90)) == 1
    async with sessions() as session:
        remaining = (await session.execute(select(TelegramUpdate.update_id))).scalars().all()
        offset_rows = (await session.execute(select(BotState.key))).scalars().all()
    assert remaining == [61]
    assert offset_rows == ["telegram_offset"]

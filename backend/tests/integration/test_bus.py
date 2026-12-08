"""Redis Streams bus against a real Redis, and notifier persistence of system events."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.bus import ENVELOPE_FIELD, ConsumerConfig, StreamConsumer, StreamPublisher
from app.core.clock import FakeClock
from app.core.events import EventEnvelope
from app.models import system_events
from app.services.notifier import make_system_event_handler

pytestmark = pytest.mark.integration

STREAM = "test.events"


def envelope(clock: FakeClock, n: int = 0) -> EventEnvelope:
    return EventEnvelope.create(type="test.event", producer="tests", clock=clock, payload={"n": n})


def config(**overrides: Any) -> ConsumerConfig:
    base: dict[str, Any] = {
        "stream": STREAM,
        "group": "g",
        "consumer": "c1",
        "block_ms": 100,
        "claim_idle_ms": 0,
        "claim_interval_s": 0.0,
        "max_deliveries": 3,
    }
    return ConsumerConfig(**(base | overrides))


async def run_until(consumer: StreamConsumer, condition: Any, timeout: float = 5.0) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(consumer.run(stop))
    try:
        async with asyncio.timeout(timeout):
            while not await condition():
                await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)


async def pending(redis: Redis) -> int:
    info = await redis.xpending(STREAM, "g")
    return int(info["pending"])


async def test_messages_are_handled_and_acknowledged(redis_client: Redis, clock: FakeClock) -> None:
    publisher = StreamPublisher(redis_client)
    sent = [envelope(clock, n) for n in range(5)]
    for item in sent:
        await publisher.publish(STREAM, item)
    received: list[EventEnvelope] = []

    async def handler(item: EventEnvelope) -> None:
        received.append(item)

    consumer = StreamConsumer(redis_client, config(), handler)

    async def done() -> bool:
        return len(received) == 5

    await run_until(consumer, done)
    assert [r.event_id for r in received] == [s.event_id for s in sent]
    assert await pending(redis_client) == 0


async def test_failed_message_is_redelivered_then_succeeds(redis_client: Redis, clock: FakeClock) -> None:
    await StreamPublisher(redis_client).publish(STREAM, envelope(clock))
    attempts = 0

    async def flaky(_item: EventEnvelope) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise RuntimeError("transient")

    async def done() -> bool:
        return attempts >= 2 and await pending(redis_client) == 0

    await run_until(StreamConsumer(redis_client, config(), flaky), done)
    assert await redis_client.xlen(f"{STREAM}.dlq") == 0


async def test_poison_message_goes_to_dead_letter_stream(redis_client: Redis, clock: FakeClock) -> None:
    await StreamPublisher(redis_client).publish(STREAM, envelope(clock))
    attempts = 0

    async def always_fails(_item: EventEnvelope) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("poison")

    async def done() -> bool:
        return await redis_client.xlen(f"{STREAM}.dlq") == 1

    await run_until(StreamConsumer(redis_client, config(max_deliveries=3), always_fails), done)
    assert attempts == 3
    assert await pending(redis_client) == 0
    [(_id, fields)] = await redis_client.xrange(f"{STREAM}.dlq")
    assert fields["reason"] == "max_deliveries"
    assert "poison" in fields["error"]


async def test_invalid_envelope_goes_to_dead_letter_stream(redis_client: Redis) -> None:
    await redis_client.xadd(STREAM, {ENVELOPE_FIELD: '{"not": "an envelope"}'})
    handled = False

    async def handler(_item: EventEnvelope) -> None:
        nonlocal handled
        handled = True

    async def done() -> bool:
        return await redis_client.xlen(f"{STREAM}.dlq") == 1

    await run_until(StreamConsumer(redis_client, config(), handler), done)
    assert not handled
    [(_id, fields)] = await redis_client.xrange(f"{STREAM}.dlq")
    assert fields["reason"] == "invalid_envelope"


async def test_consumer_reclaims_messages_of_a_dead_consumer(redis_client: Redis, clock: FakeClock) -> None:
    await StreamPublisher(redis_client).publish(STREAM, envelope(clock))
    dead = StreamConsumer(redis_client, config(consumer="dead"), handler=lambda _e: asyncio.sleep(0))
    await dead.ensure_group()
    # The dead consumer reads the message but never acknowledges it.
    await redis_client.xreadgroup("g", "dead", {STREAM: ">"}, count=1)
    received: list[EventEnvelope] = []

    async def handler(item: EventEnvelope) -> None:
        received.append(item)

    async def done() -> bool:
        return len(received) == 1 and await pending(redis_client) == 0

    await run_until(StreamConsumer(redis_client, config(consumer="alive"), handler), done)


async def test_notifier_persists_system_events_idempotently(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    ctx = cast("Any", type("Ctx", (), {"session_factory": sessions}))
    handle = make_system_event_handler(ctx)
    event = EventEnvelope.create(
        type="system.service_started", producer="ingestor", clock=clock, payload={"level": "INFO"}
    )
    await handle(event)
    await handle(event)  # redelivery must not duplicate the row
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                select(system_events.c.service, system_events.c.event, func.count()).group_by(
                    system_events.c.service, system_events.c.event
                )
            )
        ).all()
    assert [tuple(r) for r in rows] == [("ingestor", "system.service_started", 1)]

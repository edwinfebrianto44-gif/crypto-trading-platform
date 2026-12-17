"""``/contoh`` and the orchestrator CLI commands against the real database (read only)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.models import Notification, PendingAction
from app.notifier.analysis_templates import ANALYSIS_RENDERERS
from app.notifier.messages import NotificationKind
from app.notifier.report_e import extra_health_fields
from app.orchestrator.commands import notify_replay, notify_samples
from app.orchestrator.samples import samples_view
from tests.integration.test_portfolio_flow import Bot

pytestmark = pytest.mark.integration


async def _row(
    sessions: async_sessionmaker[AsyncSession],
    kind: NotificationKind,
    at: datetime,
    *,
    text: str,
    status: str = "suppressed",
    reason: str | None = "shadow",
    priority: str | None = "P2",
    category: str = "portfolio",
) -> None:
    async with sessions() as session, session.begin():
        session.add(
            Notification(
                outbox_event_id=uuid.uuid4(),
                producer="test",
                kind=kind.value,
                severity="INFO",
                chat_id=1,
                text=text,
                status=status,
                requested_at=at,
                priority=priority,
                category=category,
                suppressed_reason=reason,
            )
        )


async def test_counts_and_newest_samples(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    now = clock.now()
    await _row(
        sessions, NotificationKind.RISK_LEVEL_CHANGED, now - timedelta(hours=5), text="<b>old risk</b>"
    )
    await _row(sessions, NotificationKind.RISK_REMINDER, now - timedelta(hours=1), text="<b>new reminder</b>")
    await _row(
        sessions, NotificationKind.MARKET_MOVE, now - timedelta(hours=2), text="move", category="analysis"
    )
    await _row(
        sessions, NotificationKind.MARKET_MOVE, now - timedelta(days=4), text="too old", category="analysis"
    )
    await _row(sessions, NotificationKind.PRICE_MOVEMENT, now, text="legacy", status="sent", reason=None)

    async with sessions() as session:
        overview = await samples_view(session, alias=None, now=now, days=3)
        risk = await samples_view(session, alias="Risiko", now=now, days=3)
        news = await samples_view(session, alias="berita", now=now, days=3)
        unknown = await samples_view(session, alias="cuaca", now=now, days=3)
    assert overview["counts"] == {"risk_level_changed": 1, "risk_reminder": 1, "market_move": 1}
    assert overview["sample"] is not None
    assert overview["sample"]["kind"] == "risk_reminder"
    assert risk["alias"] == "risiko"
    assert risk["sample"] is not None
    assert risk["sample"]["text"] == "<b>new reminder</b>"
    assert news["sample"] is None
    assert (unknown["alias"], unknown["sample"]) == ("cuaca", None)

    render = ANALYSIS_RENDERERS[NotificationKind.REPLY_SAMPLES]
    assert "<b>new reminder</b>" in render(risk, now)  # type: ignore[arg-type]
    assert any("belum dikenal" in line for line in render(unknown, now))  # type: ignore[arg-type]


async def test_contoh_command_replies_without_changing_anything(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    await _row(sessions, NotificationKind.MARKET_MOVE, clock.now(), text="🧪 move", category="analysis")
    bot = Bot(sessions, redis_client, clock)
    reply = await bot.send("/contoh pasar")
    assert reply.kind is NotificationKind.REPLY_SAMPLES
    assert reply.data["alias"] == "pasar"
    assert reply.data["sample"]["text"] == "🧪 move"
    overview = await bot.send("/contoh")
    assert overview.data["counts"] == {"market_move": 1}
    async with sessions() as session:
        pending = await session.scalar(select(func.count()).select_from(PendingAction))
    assert pending == 0


async def test_notify_samples_and_replay_commands(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    now = clock.now()
    await _row(sessions, NotificationKind.RISK_REMINDER, now - timedelta(hours=1), text="sample text")
    await _row(
        sessions,
        NotificationKind.SERVICE_DOWN,
        now - timedelta(hours=2),
        text="down",
        status="sent",
        reason=None,
        priority="P1",
        category="system",
    )
    printed: list[str] = []
    assert (
        await notify_samples("risk_reminder", 5, days=3, sessions=sessions, now=now, out=printed.append) == 0
    )
    assert "sample text" in printed
    assert await notify_samples("nope", sessions=sessions, now=now, out=printed.append) == 1

    lines: list[str] = []
    assert await notify_replay(7, sessions=sessions, now=now, out=lines.append) == 0
    assert lines[0].split()[0] == "day"
    assert lines[-1].startswith("max orchestrated P1 per clock hour:")
    day_lines = [line for line in lines[1:-1] if "suppressed:" not in line]
    assert day_lines
    assert day_lines[-1].split()[-1] == "1"  # the legacy message that was sent


async def test_extra_health_fields(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, clock: FakeClock
) -> None:
    now = clock.now()
    async with sessions() as session:
        assert await extra_health_fields(session, redis_client, now=now) == {}
    await _row(sessions, NotificationKind.RISK_REMINDER, now - timedelta(hours=1), text="x")
    await _row(
        sessions,
        NotificationKind.SERVICE_DOWN,
        now - timedelta(hours=2),
        text="down",
        status="sent",
        reason=None,
        priority="P1",
        category="system",
    )
    start = now.timestamp() - 7200
    await redis_client.zadd("health:outages:indodax.rest", {f"{start!r}:{start + 864.0!r}": start})
    async with sessions() as session:
        fields = await extra_health_fields(
            session, redis_client, now=now, sources=["indodax.rest", "binance.ws"]
        )
    assert fields["notification_lanes_24h"] == {
        "P0": 0,
        "P1": 1,
        "P2": 0,
        "digest": 0,
        "held": 0,
        "shadow": 1,
        "expired": 0,
    }
    assert fields["source_availability_24h"] == [
        {"name": "indodax.rest", "availability_pct": 99.0, "outages": 1},
        {"name": "binance.ws", "availability_pct": 100.0, "outages": 0},
    ]

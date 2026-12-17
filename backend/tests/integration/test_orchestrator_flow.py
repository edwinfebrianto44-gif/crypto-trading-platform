"""Orchestrated delivery and the release loop against the real database (Telegram is faked)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.events import EventEnvelope, EventTypes
from app.core.resilience.backoff import BackoffPolicy
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.models import Notification
from app.models.portfolio import Portfolio, PortfolioPosition
from app.notifier.delivery import OutboxDelivery
from app.notifier.messages import InlineButton, NotificationKind, NotificationRequest, Priority
from app.notifier.templates import render
from app.orchestrator.holdings import HoldingsCache
from app.orchestrator.release import Releaser
from app.orchestrator.state import OrchestratorConfig

pytestmark = pytest.mark.integration

CHAT_ID = 8123456789
K = NotificationKind
DAY = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)  # 10:00 WIB
NIGHT = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)  # 02:00 WIB
LATE = datetime(2026, 12, 18, 16, 30, tzinfo=UTC)  # 23:30 WIB
PUSH = frozenset({K.MARKET_MOVE, K.NEWS_CRITICAL})


class FakeSender:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
        buttons: Sequence[Sequence[tuple[str, str]]] | None = None,
    ) -> int:
        self.calls.append(
            {
                "text": text,
                "reply_to_message_id": reply_to_message_id,
                "silent": disable_notification,
                "buttons": buttons,
            }
        )
        return 1000 + len(self.calls)


def config(*, push: frozenset[NotificationKind] = PUSH, enabled: bool = True) -> OrchestratorConfig:
    return OrchestratorConfig(
        quiet=(time(23, 0), time(6, 0)),
        p1_max_per_hour=6,
        p2_max_per_hour=4,
        push_kinds=push,
        settle=timedelta(seconds=15),
        correlation=MappingProxyType(
            {Priority.P1: timedelta(seconds=300), Priority.P2: timedelta(seconds=3600)}
        ),
        volume_to_digest=False,
        enabled=enabled,
    )


class Harness:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], clock: FakeClock, cfg: OrchestratorConfig | None
    ) -> None:
        self.sender = FakeSender()
        self.clock = clock
        self.delivery = OutboxDelivery(
            sessions=sessions,
            sender=self.sender,
            chat_id=CHAT_ID,
            limiter=TokenBucket("test", InMemoryBucketStore(), TokenBucketConfig(100, 100), clock=clock),
            clock=clock,
            max_message_age_s=3600.0,
            send_policy=BackoffPolicy(base_s=0.01, cap_s=0.02, max_attempts=2),
            config=cfg,
            holdings=HoldingsCache(sessions, clock, ttl_s=0),
        )
        self.releaser = Releaser(transport=self.delivery.transport, config=cfg or config())

    async def deliver(self, request: NotificationRequest) -> EventEnvelope:
        message = EventEnvelope.create(
            type=EventTypes.NOTIFICATION_REQUESTED,
            producer="tests",
            clock=self.clock,
            payload=request.model_dump(mode="json"),
        )
        await self.delivery(message)
        return message


def move(
    *, asset: str = "SOL", tf: str = "5m", minutes: int = 5, group: bool = True, holding: str | None = None
) -> NotificationRequest:
    start = DAY.replace(hour=2)
    member = {
        "kind": "price_movement",
        "asset": asset,
        "timeframe": tf,
        "severity": "HIGH",
        "candle_open_time": start.isoformat(),
        "metrics": {"move_pct": 2.5, "z": 4.2, "prev_close": 100.0, "close": 102.5},
    }
    return NotificationRequest(
        kind=K.MARKET_MOVE,
        data={"asset": asset, "direction": "up", "members": [member]},
        dedupe_key=f"alert:{uuid.uuid4()}",
        group_key=f"move:{asset}:up" if group else None,
        span_start=start,
        span_end=start + timedelta(minutes=minutes),
        level_rank=2,
        holding_asset=holding,
    )


async def rows(engine: AsyncEngine) -> list[Notification]:
    async with AsyncSession(engine) as session:
        result = await session.execute(
            select(Notification).order_by(Notification.requested_at, Notification.kind)
        )
        return list(result.scalars())


@pytest.fixture
async def held_btc(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with sessions() as session, session.begin():
        portfolio = (
            await session.execute(select(Portfolio.id).where(Portfolio.code == "utama"))
        ).scalar_one()
        session.add(
            PortfolioPosition(
                portfolio_id=portfolio, asset_symbol="BTC", status="open", is_complete=True, ledger_seq=1
            )
        )


async def test_same_request_twice_gives_one_message(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = Harness(sessions, FakeClock(DAY), config())
    request = NotificationRequest(kind=K.NEWS_CRITICAL, dedupe_key="news:c1")
    message = await h.deliver(request)
    await h.delivery(message)  # redelivered by the stream
    await h.deliver(request)  # republished with a new event ID, same dedupe key
    assert len(h.sender.calls) == 1
    stored = await rows(engine)
    assert [(r.status, r.suppressed_reason) for r in stored] == [("sent", None), ("suppressed", "duplicate")]


async def test_p0_is_never_held(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], held_btc: None
) -> None:
    h = Harness(sessions, FakeClock(NIGHT), config())
    for _ in range(7):  # held asset: P1 pushed in quiet hours; the 7th is over the budget
        await h.deliver(move(asset="BTC", group=False, holding="BTC"))
        h.clock.advance(1)
    await h.deliver(NotificationRequest(kind=K.NEWS_CRITICAL, dedupe_key="news:c2"))
    assert len(h.sender.calls) == 7
    stored = await rows(engine)
    assert stored[-1].kind == "news_critical"
    assert (stored[-1].status, stored[-1].priority) == ("sent", "P0")


async def test_p2_at_night_waits_for_the_digest_at_06(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = Harness(sessions, FakeClock(LATE), config())
    await h.deliver(move())
    (row,) = await rows(engine)
    assert (row.status, row.priority, row.suppressed_reason) == ("queued", "P2", "quiet")
    six = datetime(2026, 12, 18, 23, 0, tzinfo=UTC)  # 06:00 WIB
    assert row.deliver_after == six
    h.clock.advance((six - LATE).total_seconds() - 60)
    assert await h.releaser.run_once() == 0
    h.clock.advance(60)
    assert await h.releaser.run_once() == 1
    assert await h.releaser.run_once() == 0
    assert len(h.sender.calls) == 1
    assert h.sender.calls[0]["silent"] is True
    member, digest = await rows(engine)
    assert (digest.kind, digest.status) == ("digest", "sent")
    assert (member.status, member.aggregated_into) == ("aggregated", digest.id)
    assert member.sent_at is not None


async def test_p1_budget_holds_and_a_catch_up_follows(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], held_btc: None
) -> None:
    h = Harness(sessions, FakeClock(DAY), config())
    for _ in range(7):
        await h.deliver(move(asset="BTC", group=False, holding="BTC"))
        h.clock.advance(10)
    assert len(h.sender.calls) == 6
    held = [r for r in await rows(engine) if r.status == "queued"]
    assert [(r.priority, r.suppressed_reason) for r in held] == [("P1", "budget")]
    assert await h.releaser.run_once() == 0
    h.clock.advance(3600)
    assert await h.releaser.run_once() == 1
    assert len(h.sender.calls) == 7
    catchup = [r for r in await rows(engine) if r.kind == "p1_catchup"]
    assert [(r.status, r.priority) for r in catchup] == [("sent", "P1")]


async def test_one_move_on_three_timeframes_is_one_message(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], held_btc: None
) -> None:
    h = Harness(sessions, FakeClock(DAY), config())
    for tf, minutes in (("5m", 5), ("15m", 15), ("1h", 60)):
        await h.deliver(move(asset="BTC", tf=tf, minutes=minutes, holding="BTC"))
        h.clock.advance(2)
    assert h.sender.calls == []
    h.clock.advance(15)
    assert await h.releaser.run_once() == 1
    assert await h.releaser.run_once() == 0
    leader, *members = await rows(engine)
    assert (leader.status, leader.priority) == ("sent", "P1")
    assert [m.status for m in members] == ["aggregated", "aggregated"]
    assert [m["timeframe"] for m in leader.data["members"]] == ["5m", "15m", "1h"]


async def test_a_held_asset_upgrades_the_priority(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession], held_btc: None
) -> None:
    h = Harness(sessions, FakeClock(DAY), config())
    await h.deliver(move(asset="BTC", group=False, holding="BTC"))
    await h.deliver(move(asset="ETH", group=False, holding="ETH"))
    by_asset = {r.data["asset"]: r for r in await rows(engine)}
    assert (by_asset["BTC"].priority, by_asset["BTC"].status) == ("P1", "sent")
    assert (by_asset["ETH"].priority, by_asset["ETH"].status) == ("P2", "queued")


async def test_shadow_kinds_are_never_sent(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = Harness(sessions, FakeClock(DAY), config(push=frozenset()))
    await h.deliver(move())
    await h.deliver(NotificationRequest(kind=K.COMMUNITY_SPIKE))
    await h.deliver(NotificationRequest(kind=K.REPLY_CHART))
    h.clock.advance(7200)
    assert await h.releaser.run_once() == 0
    assert h.sender.calls == []
    stored = {r.kind: r for r in await rows(engine)}
    assert (stored["market_move"].status, stored["market_move"].suppressed_reason) == ("suppressed", "shadow")
    assert stored["market_move"].text.strip()  # kept for /contoh
    for kind in ("community_spike", "reply_chart"):
        assert (stored[kind].status, stored[kind].suppressed_reason, stored[kind].text) == (
            "suppressed",
            "no_renderer",
            "",
        )


async def test_kill_switch_gives_the_legacy_path(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = Harness(sessions, FakeClock(NIGHT), config(enabled=False))
    request = NotificationRequest(kind=K.TEST, silent=True)
    await h.deliver(request)
    await h.deliver(move())
    assert [c["text"] for c in h.sender.calls] == [render(request, produced_at=NIGHT)]
    stored = {r.kind: r for r in await rows(engine)}
    # The pre-M4 insert: no classification recorded (column defaults).
    assert (stored["test"].status, stored["test"].category, stored["test"].dedupe_key) == (
        "sent",
        "system",
        None,
    )
    assert (stored["market_move"].status, stored["market_move"].suppressed_reason) == (
        "suppressed",
        "orchestrator_disabled",
    )


PAPER_TRADE = {
    "asset": "BTC",
    "side": "buy",
    "initial": True,
    "reasons": ["initial_allocation"],
    "fill_time": NIGHT.isoformat(),
    "mid_price_idr": "1500000000",
    "quantity": "0.000066",
    "cash_idr": "100000.00",
    "fee_idr": "299.10",
    "tax_idr": "0.00",
    "slippage_idr": "99.70",
}


async def test_bot_replies_and_paper_messages_are_delivered_as_before(
    engine: AsyncEngine, sessions: async_sessionmaker[AsyncSession]
) -> None:
    requests = [
        NotificationRequest(
            kind=K.REPLY_PORTFOLIO_CONFIRM,
            data={"action": "record", "trade": {"side": "buy", "asset": "BTC", "cash_idr": "10000"}},
            reply_to_message_id=77,
            buttons=[
                [InlineButton(text="Konfirmasi", data="pa:1:ok"), InlineButton(text="Batal", data="pa:1:no")]
            ],
        ),
        NotificationRequest(
            kind=K.REPLY_HELP, data={"reason": "help", "commands": [["status", "Kesehatan"]]}
        ),
        NotificationRequest(kind=K.PAPER_TRADE, data=PAPER_TRADE, silent=True),
    ]
    legacy = Harness(sessions, FakeClock(NIGHT), None)
    orchestrated = Harness(sessions, FakeClock(NIGHT), config())
    for request in requests:
        await legacy.deliver(request)
        await orchestrated.deliver(request)
    assert orchestrated.sender.calls == legacy.sender.calls
    assert len(legacy.sender.calls) == 3
    assert legacy.sender.calls[0]["buttons"] == [[("Konfirmasi", "pa:1:ok"), ("Batal", "pa:1:no")]]
    classified = [r for r in await rows(engine) if r.dedupe_key is not None]
    assert sorted((r.kind, r.category, r.priority, r.status) for r in classified) == [
        ("paper_trade", "analysis", "P2", "sent"),
        ("reply_help", "reply", None, "sent"),
        ("reply_portfolio_confirm", "reply", None, "sent"),
    ]

"""M9 news agent against the database and Redis: routing to the orchestrator (P0/P2 requests on
``alerts.outbox``), escalation, the publication window, one request per cluster, and the Gemini batch with its
budget. Feeds and Gemini are faked by ``httpx.MockTransport``: no network, no real key."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.bus import ENVELOPE_FIELD, StreamPublisher
from app.core.clock import FakeClock
from app.core.config import IntelSettings, LlmSettings
from app.core.events import EventEnvelope, Streams
from app.intel import publish
from app.intel.config import IntelConfig
from app.intel.runner import LLM_LOOP, IntelRunner
from app.models import NewsItem, Notification, Portfolio, PortfolioPosition, llm_calls
from app.notifier.messages import NotificationKind, NotificationRequest, Priority
from app.repositories import llm as llm_repo
from app.schemas.feeds import AliasesFile, FeedsFile

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
PUB = "Fri, 18 Dec 2026 02:55:00 +0000"
COINDESK = "https://coindesk.test/feed"
DECRYPT = "https://decrypt.test/feed"
THEBLOCK = "https://theblock.test/feed"
GEMINI_HOST = "generativelanguage.googleapis.com"
MODEL = "gemini-3.5-flash-lite"
ALIASES = AliasesFile.model_validate(
    {
        "assets": {"BTC": ["bitcoin"], "ETH": ["ethereum"], "SOL": ["solana"]},
        "exchanges": {"binance": ["binance"], "indodax": ["indodax"]},
        "crypto_terms": ["crypto"],
    }
)


def _source(code: str, url: str, owner: str) -> dict[str, object]:
    return {
        "code": code,
        "name": code.title(),
        "url": url,
        "kind": "rss",
        "tier": "crypto_media",
        "owner_group": owner,
        "lang": "en",
        "poll_interval_s": 300,
        "enabled": True,
    }


FEEDS = FeedsFile.model_validate(
    {
        "sources": [
            _source("coindesk", COINDESK, "coindesk"),
            _source("decrypt", DECRYPT, "decrypt"),
            _source("theblock", THEBLOCK, "theblock"),
        ]
    }
)
HACK = (
    "Indodax hacked: withdrawals halted after $20 million exploit"  # VERY_NEGATIVE candidate, user exchange
)
SUED = "SEC sues Binance and charges its founder over Bitcoin trading"  # NEGATIVE, held BTC
UPGRADE = "Ethereum developers set date for next upgrade"  # NEUTRAL, ETH not held: P3
INFLOWS = "Bitcoin ETF sees record inflows as BlackRock fund tops $50 billion"  # POSITIVE: P3
NEUTRAL_TITLES = (
    "Bitcoin traders wait for direction in quiet session",
    "Solana wallet app adds new themes",
    "Bitcoin conference opens in Lisbon",
    "Ethereum client teams publish release notes",
    "Bitcoin miners move coins to new wallets",
    "Solana validators meet in Berlin",
)


def rss(*items: tuple[str, str, str | None]) -> bytes:
    entries = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        + (f"<pubDate>{published}</pubDate>" if published else "")
        + "</item>"
        for title, link, published in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>t</title>'
        f"{entries}</channel></rss>"
    ).encode()


class Server:
    """Feed URL -> body; Gemini answers every item with ``label`` (or ``gemini_status``)."""

    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {}
        self.gemini_status = 200
        self.label: dict[str, Any] = {"sentiment": "negative", "impact_hint": "NEGATIVE", "assets": ["BTC"]}
        self.gemini: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == GEMINI_HOST:
            self.gemini.append(request)
            if self.gemini_status != 200:
                error = {"code": self.gemini_status, "status": "UNAVAILABLE", "message": "busy"}
                return httpx.Response(self.gemini_status, json={"error": error})
            sent = json.loads(json.loads(request.content)["contents"][0]["parts"][0]["text"])
            labels = [{"id": item["id"], "categories": [], **self.label} for item in sent]
            candidate = {
                "content": {"role": "model", "parts": [{"text": json.dumps({"items": labels})}]},
                "finishReason": "STOP",
            }
            usage = {"promptTokenCount": 120, "candidatesTokenCount": 60}
            return httpx.Response(
                200, json={"candidates": [candidate], "modelVersion": MODEL, "usageMetadata": usage}
            )
        body = self.bodies.get(str(request.url))
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
async def http(server: Server) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
        yield client


@pytest.fixture
async def held(sessions: async_sessionmaker[AsyncSession]) -> None:
    """Portfolio utama holds BTC (open) and once held ETH (closed)."""
    async with sessions() as session, session.begin():
        utama = (await session.scalars(select(Portfolio.id).where(Portfolio.code == "utama"))).one()
        for asset, status in (("BTC", "open"), ("ETH", "closed")):
            session.add(
                PortfolioPosition(
                    portfolio_id=utama,
                    asset_symbol=asset,
                    quantity=Decimal("0.01"),
                    cost_basis_idr=Decimal("15000000"),
                    status=status,
                    is_complete=True,
                    ledger_seq=1,
                )
            )


def make_runner(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    clock: FakeClock,
    http: httpx.AsyncClient,
    *,
    publisher: bool = True,
    llm_enabled: bool = False,
    key: str | None = None,
    daily_budget: int = 300,
    batch_size: int = 25,
) -> IntelRunner:
    settings = IntelSettings(jetstream_enabled=False, fng_enabled=False, llm_enabled=llm_enabled)
    llm = LlmSettings(
        api_key=SecretStr(key) if key else None, model=MODEL, daily_budget=daily_budget, batch_size=batch_size
    )
    return IntelRunner(
        sessions,
        redis,
        clock,
        settings,
        config=IntelConfig(feeds=FEEDS, aliases=ALIASES),
        http=http,
        publisher=StreamPublisher(redis) if publisher else None,
        llm_settings=llm,
    )


async def requests(redis: Redis) -> list[tuple[EventEnvelope, NotificationRequest]]:
    found = []
    for _, fields in await redis.xrange(Streams.ALERTS_OUTBOX) or []:
        raw = (fields or {}).get(ENVELOPE_FIELD) or (fields or {}).get(ENVELOPE_FIELD.encode())
        assert raw is not None
        envelope = EventEnvelope.model_validate_json(raw)
        found.append((envelope, NotificationRequest.model_validate(envelope.payload)))
    return found


async def item(sessions: async_sessionmaker[AsyncSession], title: str) -> NewsItem:
    async with sessions() as session:
        return (await session.scalars(select(NewsItem).where(NewsItem.title == title))).one()


async def labels(sessions: async_sessionmaker[AsyncSession]) -> list[tuple[Any, ...]]:
    async with sessions() as session:
        rows = (await session.scalars(select(NewsItem).order_by(NewsItem.url_canonical))).all()
    return [
        (r.title, r.sentiment, r.impact, r.assets, r.categories, r.priority, r.assessed_by, r.llm_call_id)
        for r in rows
    ]


async def calls(sessions: async_sessionmaker[AsyncSession]) -> list[tuple[str, str, int]]:
    async with sessions() as session:
        rows = (
            await session.execute(
                select(llm_calls.c.status, llm_calls.c.purpose, llm_calls.c["items"]).order_by(llm_calls.c.id)
            )
        ).all()
    return [(r.status, r.purpose, r.items) for r in rows]


@pytest.mark.usefixtures("held")
async def test_each_class_is_routed_and_only_p2_items_touching_the_user_are_requested(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    server.bodies[COINDESK] = rss(
        (HACK, "https://coindesk.test/indodax-hack", PUB),
        (SUED, "https://coindesk.test/sec-binance", PUB),
        (UPGRADE, "https://coindesk.test/eth-upgrade", PUB),
        (INFLOWS, "https://coindesk.test/etf-inflows", PUB),
    )
    clock = FakeClock(NOW)
    runner = make_runner(sessions, redis_client, clock, http)
    await runner.sync_sources()
    await runner.poll_once()

    published = await requests(redis_client)
    by_title = {request.data["title"]: (envelope, request) for envelope, request in published}
    assert set(by_title) == {HACK, SUED}  # UPGRADE (ETH closed) and INFLOWS (POSITIVE) are P3
    for title in (HACK, SUED):
        envelope, request = by_title[title]
        stored = await item(sessions, title)
        assert (request.kind, request.priority, request.level_rank) == (
            NotificationKind.NEWS_IMPORTANT,
            Priority.P2,
            1,
        )
        assert request.dedupe_key == request.group_key == f"news:{stored.cluster_id}"
        assert request.data["confirmed"] is False
        assert request.shadow is None
        assert envelope.event_id == publish.event_id(stored.cluster_id or 0, Priority.P2)
        assert envelope.producer == "news"
        assert stored.priority == "P2"
    assert by_title[SUED][1].holding_asset == "BTC"
    assert by_title[SUED][1].data["related_positions"] == [{"asset": "BTC", "cost_basis_idr": "15000000.00"}]
    assert by_title[HACK][1].holding_asset is None  # touches the user through indodax
    assert by_title[HACK][1].data["exchanges"] == ["indodax"]
    assert (await item(sessions, UPGRADE)).priority == "P3"
    assert (await item(sessions, INFLOWS)).priority == "P3"


@pytest.mark.usefixtures("held")
async def test_confirmation_escalates_p2_to_one_p0_and_later_members_add_nothing(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    server.bodies[COINDESK] = rss((HACK, "https://coindesk.test/indodax-hack", PUB))
    clock = FakeClock(NOW)
    runner = make_runner(sessions, redis_client, clock, http)
    await runner.sync_sources()
    await runner.poll_once()
    await runner.poll_once(force=True)  # the same items again: nothing new
    assert [r.priority for _, r in await requests(redis_client)] == [Priority.P2]

    clock.advance(600)
    server.bodies[DECRYPT] = rss(
        ("Indodax hacked, withdrawals halted after $20 million exploit", "https://decrypt.test/indodax", None)
    )
    await runner.poll_once(force=True)
    published = await requests(redis_client)
    assert [r.priority for _, r in published] == [Priority.P2, Priority.P0]
    _, p0 = published[1]
    root = await item(sessions, HACK)
    assert (root.verification, root.impact, root.priority) == ("confirmed", "VERY_NEGATIVE", "P0")
    assert (p0.kind, p0.level_rank, p0.group_key) == (
        NotificationKind.NEWS_CRITICAL,
        3,
        f"news:{root.cluster_id}",
    )
    assert p0.data["item_id"] == root.id
    assert p0.data["confirmed"] is True
    assert [s["name"] for s in p0.data["sources"]] == ["Coindesk", "Decrypt"]

    # A third outlet and a restarted runner (no memory of what it published) add no request.
    clock.advance(300)
    server.bodies[THEBLOCK] = rss(
        (
            "Indodax hacked as withdrawals halted after $20 million exploit",
            "https://theblock.test/indodax",
            None,
        )
    )
    restarted = make_runner(sessions, redis_client, clock, http)
    async with sessions() as session, session.begin():  # the notifier stored the P0 request as shadow
        session.add(
            Notification(
                outbox_event_id=publish.event_id(root.cluster_id or 0, Priority.P0),
                producer="news",
                kind="news_critical",
                severity="CRITICAL",
                chat_id=1,
                text="shadow",
                status="suppressed",
                suppressed_reason="shadow",
                requested_at=NOW,
                priority="P0",
                category="news",
            )
        )
    await restarted.poll_once(force=True)
    assert len(await requests(redis_client)) == 2
    linked = await item(sessions, HACK)
    async with sessions() as session:
        notification = await session.scalar(
            select(Notification.id).where(
                Notification.outbox_event_id == publish.event_id(root.cluster_id or 0, Priority.P0)
            )
        )
    assert linked.notification_id == notification


@pytest.mark.usefixtures("held")
async def test_stories_older_than_the_window_are_stored_but_not_requested(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    old = "Fri, 18 Dec 2026 00:30:00 +0000"  # 2 h 30 min before NOW: past the P2 window
    server.bodies[COINDESK] = rss((SUED, "https://coindesk.test/sec-binance", old))
    runner = make_runner(sessions, redis_client, FakeClock(NOW), http)
    await runner.sync_sources()
    await runner.poll_once()
    stored = await item(sessions, SUED)
    assert stored.priority == "P2"
    assert stored.notification_id is None
    assert await requests(redis_client) == []


@pytest.mark.usefixtures("held")
async def test_without_a_publisher_nothing_is_requested(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    server.bodies[COINDESK] = rss((SUED, "https://coindesk.test/sec-binance", PUB))
    runner = make_runner(sessions, redis_client, FakeClock(NOW), http, publisher=False)
    await runner.sync_sources()
    await runner.poll_once()
    assert (await item(sessions, SUED)).priority == "P2"
    assert await redis_client.exists(Streams.ALERTS_OUTBOX) == 0


def _neutral_feed(server: Server) -> None:
    server.bodies[COINDESK] = rss(
        *((title, f"https://coindesk.test/n{k}", PUB) for k, title in enumerate(NEUTRAL_TITLES))
    )


@pytest.mark.usefixtures("held")
async def test_llm_labels_within_the_budget_and_never_more_than_p2(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    _neutral_feed(server)
    clock = FakeClock(NOW)
    runner = make_runner(
        sessions, redis_client, clock, http, llm_enabled=True, key="test-key", daily_budget=2, batch_size=2
    )
    assert LLM_LOOP in runner.loops()
    await runner.sync_sources()
    await runner.poll_once()
    assert await requests(redis_client) == []  # all NEUTRAL by the rules

    assert await runner.llm_once() == 4  # 2 batches of 2; the third is refused by the budget
    assert await runner.llm_once() == 0  # still the same UTC day
    assert len(server.gemini) == 2
    assert [c[0] for c in await calls(sessions)] == ["ok", "ok", "budget_exhausted", "budget_exhausted"]
    assert all(purpose == "news_batch" and n == 2 for _, purpose, n in await calls(sessions))
    for request in server.gemini:
        assert request.headers["x-goog-api-key"] == "test-key"
        assert "test-key" not in str(request.url)
        sent = json.loads(json.loads(request.content)["contents"][0]["parts"][0]["text"])
        assert all(set(entry) == {"id", "title", "summary"} for entry in sent)

    async with sessions() as session:
        rows = (await session.scalars(select(NewsItem).order_by(NewsItem.id))).all()
        call_ids = set((await session.scalars(select(llm_calls.c.id))).all())
    merged = [r for r in rows if r.assessed_by == "rules+llm"]
    assert len(merged) == 4
    for row in merged:
        assert (row.impact, row.sentiment, row.llm_sentiment) == ("NEGATIVE", "negative", "negative")
        assert "BTC" in row.assets
        assert row.llm_call_id in call_ids
        assert row.priority == "P2"
    for row in rows:
        if row.assessed_by == "rules":
            assert (row.impact, row.llm_call_id) == ("NEUTRAL", None)

    published = await requests(redis_client)
    assert len(published) == 4  # one P2 per cluster, never P0
    assert {r.priority for _, r in published} == {Priority.P2}
    assert all(r.data["assessed_by"] == "rules+llm" for _, r in published)

    async with sessions() as session:  # what llm-usage prints
        assert await llm_repo.count_today(session, now=clock.now()) == 2  # refusals are not requests
        usage = await llm_repo.usage(session, now=clock.now(), days=7)
    assert [(u.day, u.purpose, u.status, u.calls, u.items) for u in usage] == [
        (NOW.date(), "news_batch", "budget_exhausted", 2, 4),
        (NOW.date(), "news_batch", "ok", 2, 4),
    ]
    assert (usage[1].prompt_tokens, usage[1].output_tokens) == (240, 120)

    clock.advance(86_400)  # the next UTC day has a new budget
    assert await runner.llm_once() == 0  # the rest is older than the LLM lookback


@pytest.mark.usefixtures("held")
async def test_llm_labels_survive_a_confirmation_the_rules_still_call_neutral(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    title = NEUTRAL_TITLES[0]
    server.bodies[COINDESK] = rss((title, "https://coindesk.test/quiet", PUB))
    clock = FakeClock(NOW)
    runner = make_runner(sessions, redis_client, clock, http, llm_enabled=True, key="test-key")
    await runner.sync_sources()
    await runner.poll_once()
    assert await runner.llm_once() == 1
    assert [r.priority for _, r in await requests(redis_client)] == [Priority.P2]

    clock.advance(600)
    server.bodies[DECRYPT] = rss(
        ("Bitcoin traders wait for direction in a quiet session", "https://decrypt.test/q", None)
    )
    await runner.poll_once(force=True)
    stored = await item(sessions, title)
    assert (stored.verification, stored.impact, stored.sentiment, stored.assessed_by) == (
        "confirmed",
        "NEGATIVE",
        "negative",
        "rules+llm",
    )
    assert stored.priority == "P3"  # a confirmed NEGATIVE is counted in report C, never requested
    assert len(await requests(redis_client)) == 1


async def test_llm_off_or_failing_leaves_the_rule_labels(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    _neutral_feed(server)
    clock = FakeClock(NOW)
    off = make_runner(sessions, redis_client, clock, http)
    await off.sync_sources()
    await off.poll_once()
    rules_only = await labels(sessions)
    assert all(label[6] == "rules" for label in rules_only)

    no_key = make_runner(sessions, redis_client, clock, http, llm_enabled=True)
    disabled = make_runner(sessions, redis_client, clock, http, key="test-key")
    for runner in (off, no_key, disabled):
        assert LLM_LOOP not in runner.loops()
        assert await runner.llm_once() == 0
    assert server.gemini == []
    assert await calls(sessions) == []

    server.gemini_status = 503
    failing = make_runner(sessions, redis_client, clock, http, llm_enabled=True, key="test-key")
    assert await failing.llm_once() == 0
    assert len(server.gemini) == 3  # retried, then the pass stops
    assert [c[0] for c in await calls(sessions)] == ["server_error"] * 3
    assert await labels(sessions) == rules_only
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(NewsItem)) == len(NEUTRAL_TITLES)

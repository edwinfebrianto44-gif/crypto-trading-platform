"""Intel runner (S6) against the database and Redis; news sources and Fear & Greed are faked by
``httpx.MockTransport``."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import IntelSettings
from app.core.events import Streams
from app.intel.config import IntelConfig
from app.intel.gdelt import GDELT_DOC_URL, gdelt_url
from app.intel.runner import CLEANUP_LOOP, FEEDS_LOOP, FEEDS_SOURCE_KEY, FNG_LOOP, REACTIONS_LOOP, IntelRunner
from app.models import FearGreedDaily, NewsItem, NewsSource
from app.repositories import intel as repo
from app.schemas.feeds import AliasesFile, FeedsFile

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
FED = "https://fed.test/press_all.xml"
COINDESK = "https://coindesk.test/feed"
DECRYPT = "https://decrypt.test/feed"
FNG_HOST = "fng.test"
SETTINGS = IntelSettings(fng_url=f"https://{FNG_HOST}/fng/", jetstream_enabled=False, fng_enabled=True)
ALIASES = AliasesFile.model_validate(
    {
        "assets": {"BTC": ["bitcoin"], "ETH": ["ethereum"]},
        "exchanges": {"binance": ["binance"]},
        "crypto_terms": ["crypto"],
    }
)


def _source(code: str, url: str, tier: str, owner: str, *, enabled: bool = True) -> dict[str, object]:
    return {
        "code": code,
        "name": code,
        "url": url,
        "kind": "rss",
        "tier": tier,
        "owner_group": owner,
        "lang": "en",
        "poll_interval_s": 300,
        "enabled": enabled,
    }


FEEDS = FeedsFile.model_validate(
    {
        "sources": [
            _source("fed_press_all", FED, "official", "us_fed"),
            _source("coindesk_fb", COINDESK, "crypto_media", "coindesk"),
            _source("decrypt", DECRYPT, "crypto_media", "decrypt"),
            _source("protos", "https://protos.test/feed", "crypto_media", "protos", enabled=False),
        ]
    }
)


DATA = Path(__file__).resolve().parents[1] / "unit" / "data" / "intel"  # recorded fixtures, see README.md
GDELT_HOST = "api.gdeltproject.org"
GDELT_CRYPTO = "(bitcoin OR ethereum OR crypto)"
GDELT_STABLE = "stablecoin"
COINDESK_FB = "https://feeds.feedburner.com/CoinDesk"  # a shared feed host
DECRYPT_CO = "https://decrypt.co/feed"
BI_URL = "https://www.bi.go.id/id/publikasi/ruang-media/news-release/default.aspx"
GDELT_FEEDS = FeedsFile.model_validate(
    {
        "sources": [
            _source("coindesk_fb", COINDESK_FB, "crypto_media", "coindesk"),
            _source("decrypt", DECRYPT_CO, "crypto_media", "decrypt"),
            _source(
                "cnbcindonesia", "https://www.cnbcindonesia.com/market/rss", "major", "cnbcid", enabled=False
            ),
        ],
        "gdelt_queries": [
            {"code": "gdelt_crypto", "query": GDELT_CRYPTO, "enabled": True},
            {"code": "gdelt_stable", "query": GDELT_STABLE, "enabled": True},
        ],
    }
)
LIST_FEEDS = FeedsFile.model_validate(
    {
        "sources": [
            _source("decrypt", DECRYPT_CO, "crypto_media", "decrypt"),
            {
                **_source("bi_press", BI_URL, "official", "id_bi"),
                "kind": "html",
                "parser": "bi_html",
                "lang": "id",
            },
        ]
    }
)


def rss_dated(*items: tuple[str, str, str | None]) -> bytes:
    """RSS 2.0 of ``(title, link, pubDate or None)`` items."""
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


def rss(*items: tuple[str, str]) -> bytes:
    return rss_dated(*((title, link, "Fri, 18 Dec 2026 02:30:00 +0000") for title, link in items))


def fng_body() -> bytes:
    days = [NOW.replace(hour=0, minute=0) - timedelta(days=k) for k in range(2)]
    data = [
        {"value": str(25 + k), "value_classification": "Extreme Fear", "timestamp": str(int(day.timestamp()))}
        for k, day in enumerate(days)
    ]
    return json.dumps({"name": "Fear and Greed Index", "data": data, "metadata": {"error": None}}).encode()


class Server:
    """URL -> body, optional ETag, optional forced status; records every request."""

    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.status: dict[str, int] = {}
        self.gdelt: dict[str, bytes] = {}  # GDELT query -> ArtList body
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == FNG_HOST:
            return httpx.Response(200, content=fng_body())
        if request.url.host == GDELT_HOST:
            body = self.gdelt.get(request.url.params.get("query", ""))
            return httpx.Response(200, content=body) if body is not None else httpx.Response(429)
        url = str(request.url)
        if url in self.status:
            return httpx.Response(self.status[url])
        etag = self.etags.get(url)
        if etag is not None and request.headers.get("If-None-Match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        body = self.bodies.get(url)
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=body, headers={"ETag": etag} if etag else {})

    def calls(self, url: str) -> list[httpx.Request]:
        return [r for r in self.requests if str(r.url).startswith(url)]


@pytest.fixture
def server() -> Server:
    server = Server()
    server.bodies[FED] = rss(
        ("Federal Reserve issues FOMC statement", "https://fed.test/news/fomc-20261217.htm")
    )
    server.bodies[COINDESK] = rss(
        (
            "Bitcoin ETF sees record inflows as BlackRock fund tops $50 billion",
            "https://coindesk.test/a/etf?utm_source=rss",
        ),
        ("Ethereum developers set date for next upgrade", "https://coindesk.test/a/upgrade"),
    )
    server.etags[COINDESK] = '"v1"'
    server.bodies[DECRYPT] = rss(
        ("Bitcoin ETF sees record inflows as BlackRock fund tops $50bn", "https://decrypt.test/etf-record/"),
    )
    return server


@pytest.fixture
async def http(server: Server) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
        yield client


def make_runner(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    clock: FakeClock,
    http: httpx.AsyncClient,
    beats: list[str] | None = None,
    *,
    feeds: FeedsFile = FEEDS,
) -> IntelRunner:
    return IntelRunner(
        sessions,
        redis,
        clock,
        SETTINGS,
        config=IntelConfig(feeds=feeds, aliases=ALIASES),
        http=http,
        beat=beats.append if beats is not None else None,
    )


async def items(sessions: async_sessionmaker[AsyncSession]) -> list[NewsItem]:
    async with sessions() as session:
        return list((await session.scalars(select(NewsItem).order_by(NewsItem.id))).all())


async def source_row(sessions: async_sessionmaker[AsyncSession], code: str) -> NewsSource:
    async with sessions() as session:
        return (await session.scalars(select(NewsSource).where(NewsSource.code == code))).one()


async def test_sources_are_upserted_and_missing_or_disabled_ones_are_turned_off(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient
) -> None:
    async with sessions() as session, session.begin():
        session.add(
            NewsSource(
                code="old_feed",
                name="old",
                url="https://old.test/rss",
                kind="rss",
                tier="major",
                owner_group="old",
                lang="en",
                poll_interval_s=300,
                enabled=True,
            )
        )
    runner = make_runner(sessions, redis_client, FakeClock(NOW), http)
    assert await runner.sync_sources() == 3
    assert await runner.sync_sources() == 3  # idempotent
    assert (await source_row(sessions, "old_feed")).enabled is False
    assert (await source_row(sessions, "protos")).enabled is False
    fed = await source_row(sessions, "fed_press_all")
    assert (fed.enabled, fed.tier, fed.owner_group, fed.url) == (True, "official", "us_fed", FED)


async def test_first_poll_stores_items_and_etag_and_the_next_gets_304_and_stores_nothing(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    clock = FakeClock(NOW)
    runner = make_runner(sessions, redis_client, clock, http)
    await runner.sync_sources()

    first = await runner.poll_once()
    assert (first.polled, first.succeeded, first.failed, first.inserted) == (3, 3, 0, 4)
    stored = await items(sessions)
    assert len(stored) == 4
    assert {i.url_canonical for i in stored} >= {
        "https://coindesk.test/a/etf",
        "https://decrypt.test/etf-record",
    }
    assert all(i.first_seen_at == NOW and i.rules_version == 1 and i.assessed_by == "rules" for i in stored)
    coindesk = await source_row(sessions, "coindesk_fb")
    assert (coindesk.etag, coindesk.last_status, coindesk.consecutive_failures) == ('"v1"', "200", 0)
    assert coindesk.last_fetch_at == NOW
    assert await redis_client.hget(FEEDS_SOURCE_KEY, "ts") == f"{clock.time():.3f}"

    assert (await runner.poll_once()).polled == 0  # nothing is due yet
    clock.advance(301)
    second = await runner.poll_once()
    assert (second.polled, second.succeeded, second.inserted) == (3, 3, 0)
    assert server.calls(COINDESK)[-1].headers["If-None-Match"] == '"v1"'
    coindesk = await source_row(sessions, "coindesk_fb")
    assert (coindesk.etag, coindesk.last_status) == ('"v1"', "304")
    # Fed and Decrypt send no ETag: the same items come back with 200 and nothing new is inserted.
    assert (await source_row(sessions, "decrypt")).last_status == "200"
    assert (await runner.poll_once(force=True)).inserted == 0
    assert len(await items(sessions)) == 4
    assert await redis_client.exists(Streams.ALERTS_OUTBOX) == 0


async def test_near_identical_titles_from_two_owner_groups_are_one_confirmed_cluster(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient
) -> None:
    runner = make_runner(sessions, redis_client, FakeClock(NOW), http)
    await runner.sync_sources()
    await runner.poll_once()
    by_url = {i.url_canonical: i for i in await items(sessions)}
    first, second = by_url["https://coindesk.test/a/etf"], by_url["https://decrypt.test/etf-record"]
    assert first.cluster_id == first.id
    assert second.cluster_id == first.id
    for item in (first, second):
        assert (item.verification, item.confirmations, item.confirmed_at) == ("confirmed", 2, NOW)
        assert item.official is False
    other = by_url["https://coindesk.test/a/upgrade"]
    assert other.cluster_id == other.id
    assert (other.verification, other.confirmations) == ("unverified", 1)

    fed = by_url["https://fed.test/news/fomc-20261217.htm"]
    assert (fed.verification, fed.official, fed.cluster_id, fed.confirmed_at) == (
        "official",
        True,
        fed.id,
        NOW,
    )


async def test_refused_bodies_and_http_errors_count_as_failures(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    clock = FakeClock(NOW)
    server.bodies[DECRYPT] = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "b">]><rss version="2.0"/>'
    server.etags[DECRYPT] = '"bad"'
    server.status[FED] = 500
    server.status[COINDESK] = 503
    runner = make_runner(sessions, redis_client, clock, http)
    await runner.sync_sources()
    summary = await runner.poll_once()
    assert (summary.succeeded, summary.failed, summary.inserted) == (0, 3, 0)
    decrypt = await source_row(sessions, "decrypt")
    assert (decrypt.last_status, decrypt.consecutive_failures, decrypt.etag) == (
        "rejected:declaration",
        1,
        None,
    )
    assert (await source_row(sessions, "fed_press_all")).last_status == "http:500"
    assert await redis_client.exists(FEEDS_SOURCE_KEY) == 0  # no success in the round

    clock.advance(301)
    await runner.poll_once()
    assert (await source_row(sessions, "fed_press_all")).consecutive_failures == 2
    del server.status[FED]
    clock.advance(301)
    await runner.poll_once()
    fed = await source_row(sessions, "fed_press_all")
    assert (fed.last_status, fed.consecutive_failures) == ("200", 0)
    assert await redis_client.exists(FEEDS_SOURCE_KEY) == 1


async def test_cleanup_deletes_items_older_than_the_retention(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient
) -> None:
    runner = make_runner(sessions, redis_client, FakeClock(NOW), http)
    await runner.sync_sources()
    source_id = (await source_row(sessions, "coindesk_fb")).id
    async with sessions() as session, session.begin():
        for days in (181, 179):
            await repo.insert_item(
                session,
                repo.NewItem(
                    source_id=source_id,
                    url=f"https://coindesk.test/old/{days}",
                    url_canonical=f"https://coindesk.test/old/{days}",
                    title=f"Item seen {days} days ago",
                    summary=None,
                    published_at=None,
                    first_seen_at=NOW - timedelta(days=days),
                    lang="en",
                    categories=(),
                    assets=(),
                    exchanges=(),
                    sentiment="neutral",
                    impact="NEUTRAL",
                    relevant=False,
                    confidence="medium",
                    verification="unverified",
                    title_key="k",
                    official=False,
                    priority=None,
                    rules_version=1,
                ),
            )
    assert await runner.cleanup_once() == 1
    assert [i.url_canonical for i in await items(sessions)] == ["https://coindesk.test/old/179"]
    assert await runner.cleanup_once() == 0


async def test_fear_and_greed_stores_the_day_after_0010_utc_once(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    clock = FakeClock(NOW.replace(hour=0, minute=5))
    runner = make_runner(sessions, redis_client, clock, http)
    assert await runner.fng_once() is False
    assert server.calls(f"https://{FNG_HOST}") == []
    clock.advance(600)
    assert await runner.fng_once() is True
    (request,) = server.calls(f"https://{FNG_HOST}")
    assert (request.url.params["limit"], request.url.params["format"]) == ("2", "json")
    async with sessions() as session:
        rows = (await session.scalars(select(FearGreedDaily).order_by(FearGreedDaily.day))).all()
    assert [(r.day, r.value, r.classification) for r in rows] == [
        ((NOW - timedelta(days=1)).date(), 26, "Extreme Fear"),
        (NOW.date(), 25, "Extreme Fear"),
    ]
    assert rows[1].fetched_at == clock.now()
    assert await runner.fng_once() is True
    assert len(server.calls(f"https://{FNG_HOST}")) == 1


async def test_run_starts_the_loops_beats_them_and_stops(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient
) -> None:
    beats: list[str] = []
    runner = make_runner(sessions, redis_client, FakeClock(NOW), http, beats)
    assert list(runner.loops()) == [FEEDS_LOOP, FNG_LOOP, REACTIONS_LOOP, CLEANUP_LOOP]
    stop = asyncio.Event()
    task = asyncio.create_task(runner.run(stop))
    for _ in range(100):
        async with sessions() as session:
            count = await session.scalar(select(func.count()).select_from(NewsItem))
            days = await session.scalar(select(func.count()).select_from(FearGreedDaily))
        if count == 4 and days == 2:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=5)
    assert (count, days) == (4, 2)
    assert {FEEDS_LOOP, FNG_LOOP, REACTIONS_LOOP, CLEANUP_LOOP} <= set(beats)
    assert await redis_client.exists(Streams.ALERTS_OUTBOX) == 0


async def test_gdelt_articles_are_stored_paced_and_confirm_for_their_publisher(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    clock = FakeClock(NOW)
    server.gdelt[GDELT_CRYPTO] = (DATA / "gdelt_artlist.json").read_bytes()
    server.gdelt[GDELT_STABLE] = b"{}"  # GDELT's answer when nothing matched
    # CoinDesk's feed through FeedBurner links the same story under another URL than GDELT found.
    server.bodies[COINDESK_FB] = rss(
        (
            "Bitcoin slips below $90K as ETF outflows grow",
            "https://www.coindesk.com/markets/2026/12/17/bitcoin-slips-below-90k",
        )
    )
    server.bodies[DECRYPT_CO] = rss(
        ("Solana network restarts after outage", "https://decrypt.co/solana-restart")
    )
    runner = make_runner(sessions, redis_client, clock, http, feeds=GDELT_FEEDS)
    assert await runner.sync_sources() == 4
    gdelt = await source_row(sessions, "gdelt_crypto")
    assert (gdelt.kind, gdelt.tier, gdelt.owner_group, gdelt.poll_interval_s) == (
        "gdelt",
        "aggregator",
        "gdelt",
        900,
    )
    assert gdelt.url == gdelt_url(GDELT_DOC_URL, GDELT_FEEDS.gdelt_queries[0])

    first = await runner.poll_once()
    assert (first.polled, first.succeeded, first.failed, first.inserted) == (4, 4, 0, 7)
    calls = [r for r in server.requests if r.url.host == GDELT_HOST]
    assert [r.url.params["query"] for r in calls] == [GDELT_CRYPTO, GDELT_STABLE]
    assert {(r.url.params["mode"], r.url.params["format"], r.url.params["sort"]) for r in calls} == {
        ("ArtList", "json", "DateDesc")
    }
    assert clock.sleeps == [SETTINGS.gdelt_min_gap_s]  # the second query waited for the first

    by_url = {i.url_canonical: i for i in await items(sessions)}
    found = [i for i in by_url.values() if i.source_id == gdelt.id]
    assert len(found) == 5  # the valid articles of the fixture
    assert all((i.official, i.lang, i.assessed_by) == (False, "en", "rules") for i in found)
    article = by_url[
        "https://www.coindesk.com/markets/2026/12/17/bitcoin-slips-below-90k-as-etf-outflows-grow"
    ]
    assert article.published_at == datetime(2026, 12, 17, 1, 30, tzinfo=UTC)  # seendate
    assert (
        by_url["https://www.theguardian.com/technology/2026/dec/17/crypto-stablecoin-rules"].published_at
        is None
    )
    feed_item = by_url["https://www.coindesk.com/markets/2026/12/17/bitcoin-slips-below-90k"]
    # One cluster, one publisher: GDELT's coindesk.com article is CoinDesk, not a second confirmation.
    assert article.cluster_id == feed_item.cluster_id == feed_item.id
    for item in (article, feed_item):
        assert (item.verification, item.confirmations, item.confirmed_at) == ("unverified", 1, None)

    clock.advance(301)
    server.bodies[DECRYPT_CO] = rss(
        ("Bitcoin slips below $90K as spot ETF outflows grow", "https://decrypt.co/bitcoin-below-90k")
    )
    assert (await runner.poll_once(code="decrypt", force=True)).inserted == 1
    cluster = [i for i in await items(sessions) if i.cluster_id == feed_item.id]
    assert len(cluster) == 3
    decrypt = next(i for i in cluster if i.url_canonical == "https://decrypt.co/bitcoin-below-90k")
    assert {(i.verification, i.confirmations, i.confirmed_at) for i in cluster} == {
        ("confirmed", 2, decrypt.first_seen_at)
    }


def test_gdelt_domains_map_to_the_owner_group_of_the_configured_sources() -> None:
    owners = repo.publisher_owners(
        [
            ("https://www.coindesk.com/arc/outboundfeeds/rss/", "coindesk"),
            ("https://feeds.feedburner.com/CoinDesk", "coindesk"),
            ("https://feeds.feedburner.com/SomeoneElse", "someone"),  # a shared host names nobody
            ("https://feeds.bloomberg.com/markets/news.rss", "bloomberg"),
            ("https://id.cointelegraph.com/rss", "cointelegraph"),
            ("https://www.bi.go.id/id/publikasi/ruang-media/news-release/default.aspx", "id_bi"),
            ("https://www.ojk.go.id/id/berita-dan-kegiatan/siaran-pers/Default.aspx", "id_ojk"),
            ("https://alpha.example.com/feed", "alpha"),  # example.com is claimed twice: dropped
            ("https://beta.example.com/feed", "beta"),
        ]
    )
    assert not {"feeds.feedburner.com", "feedburner.com", "example.com", "go.id"} & owners.keys()
    expected = {
        "https://www.coindesk.com/markets/2026/12/17/x": "coindesk",
        "https://coindesk.com/x": "coindesk",
        "https://www.bloomberg.com/news/articles/x": "bloomberg",
        "https://cointelegraph.com/news/x": "cointelegraph",
        "https://www.bi.go.id/x": "id_bi",
        "https://www.ojk.go.id/x": "id_ojk",
        "https://beta.example.com/x": "beta",
        "https://gamma.example.com/x": "example.com",
        "https://finance.yahoo.com/news/x": "yahoo.com",  # unknown publisher: its registered domain
        "https://uk.finance.yahoo.com/news/y": "yahoo.com",
        "https://www.bbc.co.uk/news/x": "bbc.co.uk",
    }
    assert {url: repo.gdelt_owner(url, owners) for url in expected} == expected


async def test_items_published_more_than_two_days_before_first_sight_are_not_stored(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, http: httpx.AsyncClient, server: Server
) -> None:
    seen = datetime(2026, 12, 17, 23, 0, tzinfo=UTC)
    clock = FakeClock(seen)
    server.bodies[BI_URL] = (DATA / "bi_press_list.html").read_bytes()  # 10 releases, 1 to 16 Dec 2026
    server.bodies[DECRYPT_CO] = rss_dated(
        ("Bitcoin miners sell reserves", "https://decrypt.co/two-days", "Tue, 15 Dec 2026 23:00:00 +0000"),
        ("Ethereum fees hit low", "https://decrypt.co/older", "Tue, 15 Dec 2026 22:59:00 +0000"),
        ("Crypto funds see inflows", "https://decrypt.co/undated", None),
    )
    runner = make_runner(sessions, redis_client, clock, http, feeds=LIST_FEEDS)
    await runner.sync_sources()
    summary = await runner.poll_once()
    assert (summary.polled, summary.succeeded, summary.failed, summary.inserted) == (2, 2, 0, 4)

    stored = await items(sessions)
    assert {i.url_canonical for i in stored} == {
        "https://decrypt.co/two-days",  # exactly two days: kept
        "https://decrypt.co/undated",  # no date: kept
        # The list dates are WIB days, counted to their end (UTC): 16 Dec and 15 Dec are kept.
        "https://www.bi.go.id/id/publikasi/ruang-media/news-release/Pages/sp_2827126.aspx",
        "https://www.bi.go.id/id/publikasi/ruang-media/news-release/Pages/sp_2827026.aspx",
    }
    bi = (await source_row(sessions, "bi_press")).id
    for item in (i for i in stored if i.source_id == bi):
        assert (item.official, item.verification, item.confirmed_at, item.lang) == (
            True,
            "official",
            seen,
            "id",
        )
        assert item.published_at is None  # a date without time is never guessed
        assert item.title

    clock.advance(86_400)
    assert (await runner.poll_once(force=True)).inserted == 0  # the rest of the list stays out
    assert len(await items(sessions)) == 4

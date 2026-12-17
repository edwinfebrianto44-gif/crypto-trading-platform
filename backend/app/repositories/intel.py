"""Persistence of news sources, items, clusters, price reactions and Fear & Greed (S6, migration 0013), and
the M9 reads and writes of routing and LLM labels (migration 0019)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.intel.confirm import ClusterMember, verification
from app.intel.dedupe import CLUSTER_WINDOW, ClusterCandidate, find_cluster
from app.intel.gdelt import GDELT_DOC_URL, gdelt_url
from app.intel.normalize import title_tokens
from app.intel.publish import Member
from app.market.timeframes import Timeframe
from app.models import FearGreedDaily, NewsItem, NewsSource, Notification, Portfolio, PortfolioPosition
from app.models.market import candles

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence
    from datetime import date

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.intel.fear_greed import FearGreed
    from app.schemas.feeds import FeedsFile

USER_PORTFOLIO = "utama"  # the real portfolio; its open positions touch the user (M9 routing)
GDELT_TIER = "aggregator"
GDELT_OWNER_GROUP = "gdelt"  # per item: the article's publisher (see ``gdelt_owner``)
REACTION_MIN_AGE = timedelta(hours=4)
REACTION_MAX_AGE = timedelta(hours=6)
# Hosts that serve the feeds of many publishers: they name no owner group.
SHARED_FEED_HOSTS = frozenset(
    {"feeds.feedburner.com", "feedproxy.google.com", "feeds.feedblitz.com", "news.google.com", "rss.app"}
)
# Second-level labels under a two-letter country TLD that belong to the suffix (co.uk, go.id, com.au).
_SUFFIX_LABELS = frozenset(
    {"ac", "co", "com", "edu", "go", "gob", "gov", "mil", "ne", "net", "or", "org", "web"}
)


@dataclass(frozen=True, slots=True)
class SourceRow:
    id: int
    code: str
    name: str
    url: str
    kind: str
    tier: str
    owner_group: str
    lang: str
    poll_interval_s: int
    parser: str | None
    etag: str | None
    last_modified: str | None
    last_fetch_at: datetime | None
    consecutive_failures: int

    def due(self, now: datetime) -> bool:
        return (
            self.last_fetch_at is None or self.last_fetch_at + timedelta(seconds=self.poll_interval_s) <= now
        )


@dataclass(frozen=True, slots=True)
class NewItem:
    """A classified item ready for ``insert_item`` (rules assessment, ``assessed_by='rules'``)."""

    source_id: int
    url: str
    url_canonical: str
    title: str
    summary: str | None
    published_at: datetime | None
    first_seen_at: datetime
    lang: str
    categories: tuple[str, ...]
    assets: tuple[str, ...]
    exchanges: tuple[str, ...]
    sentiment: str
    impact: str
    relevant: bool
    confidence: str
    verification: str
    title_key: str
    official: bool
    priority: str | None
    rules_version: int


@dataclass(frozen=True, slots=True)
class MemberRow:
    """A cluster member as stored, with its source's tier and the owner group it confirms for."""

    id: int
    title: str
    summary: str | None
    lang: str
    tier: str
    owner_group: str
    first_seen_at: datetime
    verification: str
    relevant: bool
    assets: tuple[str, ...]
    exchanges: tuple[str, ...]
    impact: str = "NEUTRAL"
    sentiment: str = "neutral"
    assessed_by: str = "rules"
    llm_assets: tuple[str, ...] = ()  # assets Gemini added (never count for P0)


@dataclass(frozen=True, slots=True)
class LlmCandidate:
    """A relevant item without an LLM verdict, with the rule labels ``merge_labels`` needs."""

    id: int
    cluster_id: int | None
    title: str
    summary: str | None
    categories: tuple[str, ...]
    assets: tuple[str, ...]
    exchanges: tuple[str, ...]
    sentiment: str
    impact: str
    confidence: str
    verification: str

    def as_mapping(self) -> dict[str, Any]:
        """Input of ``classify_batch``: only ``id``, ``title`` and ``summary`` leave the process."""
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary or "",
            "assets": list(self.assets),
            "categories": list(self.categories),
        }


@dataclass(frozen=True, slots=True)
class ClusterState:
    cluster_id: int
    verification: str
    confirmations: int
    confirmed_at: datetime | None
    members: tuple[MemberRow, ...]  # verification as it was before the refresh


@dataclass(frozen=True, slots=True)
class ReactionCandidate:
    id: int
    assets: tuple[str, ...]
    published_at: datetime | None
    first_seen_at: datetime


def _host(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host.removeprefix("www.")


def site_domain(host: str) -> str:
    """The registered domain of ``host`` (``feeds.bloomberg.com`` -> ``bloomberg.com``, ``www.bi.go.id`` ->
    ``bi.go.id``), approximated without the public suffix list: the last two labels, or three under a
    second-level suffix such as ``co.uk``. An error merges publishers, so it can only remove confirmations."""
    labels = host.split(".")
    if len(labels) <= 2 or host.replace(".", "").isdigit():
        return host
    keep = 3 if len(labels[-1]) == 2 and labels[-2] in _SUFFIX_LABELS else 2
    return ".".join(labels[-keep:])


def publisher_owners(urls: Iterable[tuple[str, str]]) -> dict[str, str]:
    """``(url, owner_group)`` pairs -> owner group by host and by registered domain. Shared feed hosts
    (FeedBurner) are left out, and so is a host or domain that two owner groups claim."""
    owners: dict[str, str] = {}
    ambiguous: set[str] = set()
    for url, owner in urls:
        host = _host(url)
        if not host or host in SHARED_FEED_HOSTS:
            continue
        for key in {host, site_domain(host)}:
            if owners.setdefault(key, owner) != owner:
                ambiguous.add(key)
    return {key: owner for key, owner in owners.items() if key not in ambiguous}


def gdelt_owner(url: str, owners: Mapping[str, str]) -> str:
    """Owner group of a GDELT article: that of a known source on the same host or registered domain, else the
    registered domain itself, so one publisher counts once however many feeds and hosts it has."""
    host = _host(url)
    domain = site_domain(host)
    return owners.get(host) or owners.get(domain) or domain


async def sync_sources(
    session: AsyncSession, feeds: FeedsFile, *, gdelt_enabled: bool, gdelt_interval_s: float
) -> int:
    """Upsert every source and GDELT query of the feeds file by ``code``; rows missing from the file are
    disabled (never deleted: items reference them). A changed URL drops the stored validators. Returns the
    number of enabled sources."""
    rows: list[dict[str, Any]] = [
        {
            "code": spec.code,
            "name": spec.name,
            "url": spec.url,
            "kind": spec.kind,
            "tier": spec.tier,
            "owner_group": spec.owner_group,
            "lang": spec.lang,
            "categories": list(spec.categories),
            "poll_interval_s": spec.poll_interval_s,
            "enabled": spec.enabled,
            "parser": spec.parser,
        }
        for spec in feeds.sources
    ]
    rows += [
        {
            "code": query.code,
            "name": f"GDELT {query.code}",
            "url": gdelt_url(GDELT_DOC_URL, query),
            "kind": "gdelt",
            "tier": GDELT_TIER,
            "owner_group": GDELT_OWNER_GROUP,
            "lang": "en",
            "categories": [],
            "poll_interval_s": max(60, round(gdelt_interval_s)),
            "enabled": query.enabled and gdelt_enabled,
            "parser": None,
        }
        for query in feeds.gdelt_queries
    ]
    stmt = insert(NewsSource).values(rows)
    same_url = NewsSource.url == stmt.excluded.url
    stmt = stmt.on_conflict_do_update(
        index_elements=[NewsSource.code],
        set_={
            **{name: stmt.excluded[name] for name in rows[0] if name != "code"},
            "etag": case((same_url, NewsSource.etag), else_=None),
            "last_modified": case((same_url, NewsSource.last_modified), else_=None),
            "updated_at": func.now(),
        },
    )
    await session.execute(stmt)
    codes = [row["code"] for row in rows]
    await session.execute(
        update(NewsSource)
        .where(NewsSource.code.not_in(codes), NewsSource.enabled.is_(True))
        .values(enabled=False, updated_at=func.now())
    )
    return sum(1 for row in rows if row["enabled"])


async def enabled_sources(session: AsyncSession, *, code: str | None = None) -> list[SourceRow]:
    stmt = select(NewsSource).where(NewsSource.enabled.is_(True)).order_by(NewsSource.id)
    if code is not None:
        stmt = stmt.where(NewsSource.code == code)
    return [
        SourceRow(
            id=s.id,
            code=s.code,
            name=s.name,
            url=s.url,
            kind=s.kind,
            tier=s.tier,
            owner_group=s.owner_group,
            lang=s.lang,
            poll_interval_s=s.poll_interval_s,
            parser=s.parser,
            etag=s.etag,
            last_modified=s.last_modified,
            last_fetch_at=s.last_fetch_at,
            consecutive_failures=s.consecutive_failures,
        )
        for s in (await session.scalars(stmt)).all()
    ]


async def record_success(
    session: AsyncSession,
    source_id: int,
    *,
    at: datetime,
    status: str,
    etag: str | None,
    last_modified: str | None,
) -> None:
    await session.execute(
        update(NewsSource)
        .where(NewsSource.id == source_id)
        .values(
            last_fetch_at=at,
            last_status=status[:200],
            etag=etag,
            last_modified=last_modified,
            consecutive_failures=0,
            updated_at=func.now(),
        )
    )


async def record_failure(session: AsyncSession, source_id: int, *, at: datetime, status: str) -> int:
    """Count a failed fetch (validators are kept, so a refused body is fetched again). Returns the count."""
    count = await session.scalar(
        update(NewsSource)
        .where(NewsSource.id == source_id)
        .values(
            last_fetch_at=at,
            last_status=status[:200],
            consecutive_failures=NewsSource.consecutive_failures + 1,
            updated_at=func.now(),
        )
        .returning(NewsSource.consecutive_failures)
    )
    return int(count or 0)


async def known_urls(session: AsyncSession, urls: Sequence[str]) -> set[str]:
    if not urls:
        return set()
    rows = await session.scalars(select(NewsItem.url_canonical).where(NewsItem.url_canonical.in_(list(urls))))
    return set(rows.all())


async def insert_item(session: AsyncSession, item: NewItem) -> int | None:
    """Insert one item; None when its canonical URL is already stored (ON CONFLICT DO NOTHING)."""
    stmt = (
        insert(NewsItem)
        .values(
            source_id=item.source_id,
            url=item.url,
            url_canonical=item.url_canonical,
            title=item.title,
            summary=item.summary,
            published_at=item.published_at,
            first_seen_at=item.first_seen_at,
            lang=item.lang,
            categories=list(item.categories),
            assets=list(item.assets),
            exchanges=list(item.exchanges),
            sentiment=item.sentiment,
            impact=item.impact,
            assessed_by="rules",
            relevant=item.relevant,
            confidence=item.confidence,
            verification=item.verification,
            title_key=item.title_key,
            official=item.official,
            priority=item.priority,
            rules_version=item.rules_version,
        )
        .on_conflict_do_nothing(index_elements=[NewsItem.url_canonical])
        .returning(NewsItem.id)
    )
    item_id = await session.scalar(stmt)
    return int(item_id) if item_id is not None else None


async def assign_cluster(
    session: AsyncSession, item_id: int, *, tokens: frozenset[str], first_seen_at: datetime
) -> int:
    """Join the cluster of the earliest item with a similar title within 6 h (``dedupe.find_cluster``), or
    start one. The matched item's own ``cluster_id`` is stored, so a chain C~B~A stays one cluster."""
    rows = (
        await session.execute(
            select(NewsItem.id, NewsItem.title, NewsItem.first_seen_at, NewsItem.cluster_id).where(
                NewsItem.id != item_id,
                NewsItem.first_seen_at >= first_seen_at - CLUSTER_WINDOW,
                NewsItem.first_seen_at <= first_seen_at + CLUSTER_WINDOW,
            )
        )
    ).all()
    candidates = [ClusterCandidate(r.id, title_tokens(r.title), r.first_seen_at) for r in rows]
    matched = find_cluster(tokens, first_seen_at, candidates)
    roots = {r.id: (r.cluster_id if r.cluster_id is not None else r.id) for r in rows}
    cluster_id = roots[matched] if matched is not None else item_id
    await session.execute(update(NewsItem).where(NewsItem.id == item_id).values(cluster_id=cluster_id))
    return cluster_id


def _cluster_owners(sources: Iterable[Any], rows: Iterable[Any]) -> dict[str, str]:
    """Publisher sites: the configured feed URLs, then the article links of the cluster's own feed items
    (they also cover feeds served from another host, such as CoinDesk through FeedBurner)."""
    rows = list(rows)
    owners = publisher_owners((s.url, s.owner_group) for s in sources if s.kind != "gdelt")
    owners |= publisher_owners((r.url_canonical, r.owner_group) for r in rows if r.kind != "gdelt")
    return owners


async def refresh_cluster(session: AsyncSession, cluster_id: int, *, now: datetime) -> ClusterState:
    """Recompute ``verification``, ``confirmations`` and ``confirmed_at`` of every member with
    ``confirm.verification`` (named exchanges: those of all members) and store them. A GDELT member
    confirms for its publisher (``gdelt_owner``): a CoinDesk article found by GDELT never confirms CoinDesk's
    own feed."""
    sources = (await session.execute(select(NewsSource.url, NewsSource.owner_group, NewsSource.kind))).all()
    rows = (
        await session.execute(
            select(
                NewsItem.id,
                NewsItem.title,
                NewsItem.summary,
                NewsItem.lang,
                NewsItem.url_canonical,
                NewsItem.first_seen_at,
                NewsItem.verification,
                NewsItem.relevant,
                NewsItem.assets,
                NewsItem.exchanges,
                NewsItem.impact,
                NewsItem.sentiment,
                NewsItem.assessed_by,
                NewsItem.llm_assets,
                NewsSource.tier,
                NewsSource.owner_group,
                NewsSource.kind,
            )
            .join(NewsSource, NewsSource.id == NewsItem.source_id)
            .where(NewsItem.cluster_id == cluster_id)
            .order_by(NewsItem.first_seen_at, NewsItem.id)
        )
    ).all()
    owners = _cluster_owners(sources, rows)
    members = tuple(
        MemberRow(
            id=r.id,
            title=r.title,
            summary=r.summary,
            lang=r.lang,
            tier=r.tier,
            owner_group=gdelt_owner(r.url_canonical, owners) if r.kind == "gdelt" else r.owner_group,
            first_seen_at=r.first_seen_at,
            verification=r.verification,
            relevant=r.relevant,
            assets=tuple(r.assets),
            exchanges=tuple(r.exchanges),
            impact=r.impact,
            sentiment=r.sentiment,
            assessed_by=r.assessed_by,
            llm_assets=tuple(r.llm_assets),
        )
        for r in rows
    )
    named = {code for member in members for code in member.exchanges}
    state, confirmations, confirmed_at = verification(
        [ClusterMember(m.owner_group, m.tier, m.first_seen_at) for m in members],
        now=now,
        named_exchanges=named,
    )
    await session.execute(
        update(NewsItem)
        .where(NewsItem.cluster_id == cluster_id)
        .values(verification=state, confirmations=confirmations, confirmed_at=confirmed_at)
    )
    return ClusterState(cluster_id, state, confirmations, confirmed_at, members)


async def update_assessment(
    session: AsyncSession,
    item_id: int,
    *,
    sentiment: str,
    impact: str,
    confidence: str,
    priority: str | None,
    assessed_by: str | None = None,
) -> None:
    """``assessed_by``: None keeps the stored value."""
    values: dict[str, Any] = {
        "sentiment": sentiment,
        "impact": impact,
        "confidence": confidence,
        "priority": priority,
    }
    if assessed_by is not None:
        values["assessed_by"] = assessed_by
    await session.execute(update(NewsItem).where(NewsItem.id == item_id).values(**values))


async def upsert_fear_greed(session: AsyncSession, rows: Sequence[FearGreed], *, fetched_at: datetime) -> int:
    """Insert or correct one row per day; an unchanged day keeps its first ``fetched_at`` (read by the
    publication rule). Returns rows written."""
    if not rows:
        return 0
    stmt = insert(FearGreedDaily).values(
        [
            {
                "day": row.day,
                "value": row.value,
                "classification": row.classification,
                "source_ts": row.source_ts,
                "fetched_at": fetched_at,
            }
            for row in rows
        ]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[FearGreedDaily.day],
        set_={
            "value": stmt.excluded.value,
            "classification": stmt.excluded.classification,
            "source_ts": stmt.excluded.source_ts,
            "fetched_at": stmt.excluded.fetched_at,
        },
        where=(
            (FearGreedDaily.value != stmt.excluded.value)
            | (FearGreedDaily.classification != stmt.excluded.classification)
            | (FearGreedDaily.source_ts != stmt.excluded.source_ts)
        ),
    )
    result = await session.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)


async def has_fear_greed(session: AsyncSession, day: date) -> bool:
    found = await session.scalar(select(FearGreedDaily.day).where(FearGreedDaily.day == day))
    return found is not None


async def reaction_candidates(
    session: AsyncSession,
    *,
    now: datetime,
    min_age: timedelta = REACTION_MIN_AGE,
    max_age: timedelta = REACTION_MAX_AGE,
    limit: int = 200,
) -> list[ReactionCandidate]:
    """Relevant items with an impact other than NEUTRAL, first seen 4-6 h ago, without a price reaction."""
    rows = (
        await session.execute(
            select(NewsItem.id, NewsItem.assets, NewsItem.published_at, NewsItem.first_seen_at)
            .where(
                NewsItem.relevant.is_(True),
                NewsItem.impact != "NEUTRAL",
                NewsItem.price_reaction.is_(None),
                NewsItem.first_seen_at <= now - min_age,
                NewsItem.first_seen_at > now - max_age,
            )
            .order_by(NewsItem.first_seen_at, NewsItem.id)
            .limit(limit)
        )
    ).all()
    return [ReactionCandidate(r.id, tuple(r.assets), r.published_at, r.first_seen_at) for r in rows]


async def store_reaction(session: AsyncSession, item_id: int, data: dict[str, Any]) -> None:
    await session.execute(update(NewsItem).where(NewsItem.id == item_id).values(price_reaction=data))


async def minute_candles(
    session: AsyncSession, market_id: int, *, start: datetime, end: datetime
) -> list[tuple[int, float, float]]:
    """``(open_time_ms, close, volume)`` of the 1m candles opening in ``[start, end)``."""
    rows = (
        await session.execute(
            select(candles.c.open_time, candles.c.close, candles.c.volume)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == Timeframe.M1.value,
                candles.c.open_time >= start,
                candles.c.open_time < end,
            )
            .order_by(candles.c.open_time)
        )
    ).all()
    return [(round(r.open_time.timestamp() * 1000), float(r.close), float(r.volume)) for r in rows]


async def delete_old_items(session: AsyncSession, *, before: datetime) -> int:
    """Delete items first seen before ``before`` (retention). Returns rows deleted."""
    result = await session.execute(delete(NewsItem).where(NewsItem.first_seen_at < before))
    return int(getattr(result, "rowcount", 0) or 0)


# ------------------------------------------------------------------ M9: routing and LLM labels


async def open_positions(
    session: AsyncSession, *, portfolio: str = USER_PORTFOLIO
) -> dict[str, Decimal | None]:
    """Open positions of the real portfolio: asset -> cost basis IDR (None when unknown)."""
    rows = (
        await session.execute(
            select(PortfolioPosition.asset_symbol, PortfolioPosition.cost_basis_idr)
            .join(Portfolio, Portfolio.id == PortfolioPosition.portfolio_id)
            .where(Portfolio.code == portfolio, PortfolioPosition.status == "open")
            .order_by(PortfolioPosition.asset_symbol)
        )
    ).all()
    return {r.asset_symbol: r.cost_basis_idr for r in rows}


async def cluster_members(session: AsyncSession, cluster_id: int) -> list[Member]:
    """The members of a cluster as stored, earliest first (GDELT members under their publisher)."""
    sources = (await session.execute(select(NewsSource.url, NewsSource.owner_group, NewsSource.kind))).all()
    rows = (
        await session.execute(
            select(
                NewsItem.id,
                NewsItem.title,
                NewsItem.url,
                NewsItem.url_canonical,
                NewsItem.published_at,
                NewsItem.first_seen_at,
                NewsItem.categories,
                NewsItem.assets,
                NewsItem.exchanges,
                NewsItem.impact,
                NewsItem.relevant,
                NewsItem.verification,
                NewsItem.confirmations,
                NewsItem.assessed_by,
                NewsItem.llm_assets,
                NewsSource.code,
                NewsSource.name,
                NewsSource.kind,
                NewsSource.tier,
                NewsSource.owner_group,
            )
            .join(NewsSource, NewsSource.id == NewsItem.source_id)
            .where(NewsItem.cluster_id == cluster_id)
            .order_by(NewsItem.first_seen_at, NewsItem.id)
        )
    ).all()
    owners = _cluster_owners(sources, rows)
    return [
        Member(
            id=r.id,
            cluster_id=cluster_id,
            title=r.title,
            url=r.url,
            source_code=r.code,
            source_name=r.name,
            source_kind=r.kind,
            tier=r.tier,
            owner_group=gdelt_owner(r.url_canonical, owners) if r.kind == "gdelt" else r.owner_group,
            published_at=r.published_at,
            first_seen_at=r.first_seen_at,
            categories=tuple(r.categories),
            assets=tuple(r.assets),
            exchanges=tuple(r.exchanges),
            impact=r.impact,
            relevant=r.relevant,
            verification=r.verification,
            confirmations=r.confirmations,
            assessed_by=r.assessed_by,
            llm_assets=tuple(r.llm_assets),
        )
        for r in rows
    ]


async def notifications_by_event(
    session: AsyncSession, event_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """``outbox_event_id -> notifications.id`` of the events the notifier has stored."""
    if not event_ids:
        return {}
    rows = (
        await session.execute(
            select(Notification.outbox_event_id, Notification.id).where(
                Notification.outbox_event_id.in_(list(event_ids))
            )
        )
    ).all()
    return {r.outbox_event_id: r.id for r in rows}


async def routed_items(
    session: AsyncSession, *, since: datetime
) -> list[tuple[int, int, str, uuid.UUID | None]]:
    """``(id, cluster_id, priority, notification_id)`` of items first seen since ``since`` with priority P0
    or P2: the ones a cluster request may name."""
    rows = (
        await session.execute(
            select(NewsItem.id, NewsItem.cluster_id, NewsItem.priority, NewsItem.notification_id).where(
                NewsItem.first_seen_at >= since,
                NewsItem.priority.in_(["P0", "P2"]),
                NewsItem.cluster_id.is_not(None),
            )
        )
    ).all()
    return [(r.id, int(r.cluster_id), str(r.priority), r.notification_id) for r in rows]


async def set_notification(session: AsyncSession, item_id: int, notification_id: uuid.UUID) -> None:
    await session.execute(
        update(NewsItem).where(NewsItem.id == item_id).values(notification_id=notification_id)
    )


async def llm_candidates(session: AsyncSession, *, since: datetime, limit: int) -> list[LlmCandidate]:
    """Relevant NEUTRAL items first seen since ``since`` without an LLM verdict, newest first (the caller
    applies ``needs_llm``)."""
    rows = (
        await session.execute(
            select(
                NewsItem.id,
                NewsItem.cluster_id,
                NewsItem.title,
                NewsItem.summary,
                NewsItem.categories,
                NewsItem.assets,
                NewsItem.exchanges,
                NewsItem.sentiment,
                NewsItem.impact,
                NewsItem.confidence,
                NewsItem.verification,
            )
            .where(
                NewsItem.relevant.is_(True),
                NewsItem.impact == "NEUTRAL",
                NewsItem.llm_call_id.is_(None),
                NewsItem.first_seen_at >= since,
            )
            .order_by(NewsItem.first_seen_at.desc(), NewsItem.id.desc())
            .limit(limit)
        )
    ).all()
    return [
        LlmCandidate(
            id=r.id,
            cluster_id=r.cluster_id,
            title=r.title,
            summary=r.summary,
            categories=tuple(r.categories),
            assets=tuple(r.assets),
            exchanges=tuple(r.exchanges),
            sentiment=r.sentiment,
            impact=r.impact,
            confidence=r.confidence,
            verification=r.verification,
        )
        for r in rows
    ]


async def apply_llm(
    session: AsyncSession,
    item_id: int,
    *,
    sentiment: str,
    impact: str,
    assets: Sequence[str],
    categories: Sequence[str],
    llm_sentiment: str,
    llm_assets: Sequence[str],
    llm_call_id: int,
    priority: str | None,
) -> None:
    """Store merged labels (``assessed_by='rules+llm'``) and Gemini's own answer."""
    await session.execute(
        update(NewsItem)
        .where(NewsItem.id == item_id)
        .values(
            sentiment=sentiment,
            impact=impact,
            assets=list(assets),
            categories=list(categories),
            assessed_by="rules+llm",
            llm_sentiment=llm_sentiment,
            llm_assets=list(llm_assets),
            llm_call_id=llm_call_id,
            priority=priority,
        )
    )

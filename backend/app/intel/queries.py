"""Read-only queries over the S6 intel tables for the reports (SPEC §B.1 "Paper report integration", §D.5).

Every function sees the tables as they were at ``now`` (or ``until``): items first seen later, confirmations
made later, buckets observed later and Fear & Greed values fetched or published later are ignored. Nothing is
written. A story found by several sources is one cluster (``cluster_id``, or the item's own id without one);
news counts and lists are per cluster.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select

from app.intel.divergence import SPIKE_Z
from app.models.intel import FearGreedDaily, NewsItem, NewsSource, community_metrics

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

DAY = timedelta(days=1)
# Alternative.me dates day D at 00:00 UTC; the value counts as published from D 01:00 UTC (BLUEPRINT §13).
FNG_PUBLISH_DELAY = timedelta(hours=1)
FNG_COMPARE = timedelta(days=7)
# Report order of the impact classes (SPEC §B.1); within a class the newest item comes first.
IMPACT_ORDER = ("VERY_NEGATIVE", "VERY_POSITIVE", "NEGATIVE", "POSITIVE", "UNCERTAIN", "NEUTRAL")
_IMPACT_RANK = {impact: rank for rank, impact in enumerate(IMPACT_ORDER)}
BAD_IMPACTS = ("VERY_NEGATIVE", "NEGATIVE")
COMMUNITY_SOURCE = "bluesky"


@dataclass(frozen=True, slots=True)
class NewsView:
    """One verified story: the best-ranked item of its cluster, with the names of the cluster's sources."""

    id: int
    cluster_id: int
    title: str
    url: str
    impact: str
    verification: str
    first_seen_at: datetime
    assets: tuple[str, ...]
    sources: tuple[
        str, ...
    ]  # distinct source names of the cluster's items seen by ``until``, first seen first


@dataclass(frozen=True, slots=True)
class NewsCounts:
    """Clusters with an item first seen in the window: any, relevant, and relevant and verified."""

    items: int
    relevant: int
    verified: int


@dataclass(frozen=True, slots=True)
class FearGreedView:
    day: date
    value: int
    classification: str
    source: str
    source_ts: datetime
    fetched_at: datetime
    value_7d: int | None  # the value of ``day`` minus 7 days, fetched by ``now``


@dataclass(frozen=True, slots=True)
class AssetMentions:
    asset: str
    mentions: int  # sum over the buckets of the window
    z: float | None  # the z-score of the newest bucket (None while the baseline is too short)
    bucket: datetime  # start of the newest bucket


@dataclass(frozen=True, slots=True)
class CommunityView:
    since: datetime
    until: datetime
    assets: tuple[AssetMentions, ...]  # in the order asked for; assets without any bucket are left out


def _aware(*moments: datetime) -> None:
    for moment in moments:
        if moment.tzinfo is None:
            raise ValueError("intel queries need timezone-aware datetimes")


def _cluster(item_id: int, cluster_id: int | None) -> int:
    return item_id if cluster_id is None else cluster_id


def _verified(until: datetime) -> ColumnElement[bool]:
    """Official, or confirmed at or before ``until`` (a confirmation without a time counts)."""
    return or_(
        NewsItem.verification == "official",
        and_(
            NewsItem.verification == "confirmed",
            or_(NewsItem.confirmed_at.is_(None), NewsItem.confirmed_at <= until),
        ),
    )


def _seen(since: datetime, until: datetime) -> ColumnElement[bool]:
    return and_(NewsItem.first_seen_at > since, NewsItem.first_seen_at <= until)


def _rank(row: Any) -> tuple[int, float, int]:
    return (_IMPACT_RANK.get(row.impact, len(IMPACT_ORDER)), -row.first_seen_at.timestamp(), -row.id)


async def verified_news(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    assets: Iterable[str] | None = None,
    limit: int = 3,
) -> list[NewsView]:
    """Up to ``limit`` relevant, verified (official or confirmed) stories first seen in (since, until],
    one per cluster, ordered VERY_NEGATIVE, VERY_POSITIVE, NEGATIVE, POSITIVE, UNCERTAIN, NEUTRAL, then
    newest. ``assets``: only items naming one of them."""
    _aware(since, until)
    if limit < 1:
        return []
    query = select(
        NewsItem.id,
        NewsItem.cluster_id,
        NewsItem.title,
        NewsItem.url,
        NewsItem.impact,
        NewsItem.verification,
        NewsItem.first_seen_at,
        NewsItem.assets,
    ).where(NewsItem.relevant.is_(True), _seen(since, until), _verified(until))
    if assets is not None:
        wanted = sorted({asset.upper() for asset in assets})
        if not wanted:
            return []
        query = query.where(NewsItem.assets.overlap(wanted))
    best: dict[int, Any] = {}
    for row in (await session.execute(query)).all():
        key = _cluster(row.id, row.cluster_id)
        if key not in best or _rank(row) < _rank(best[key]):
            best[key] = row
    chosen = sorted(best.values(), key=_rank)[:limit]
    if not chosen:
        return []
    keys = [_cluster(row.id, row.cluster_id) for row in chosen]
    names = await _cluster_sources(session, keys, until)
    return [
        NewsView(
            id=row.id,
            cluster_id=key,
            title=row.title,
            url=row.url,
            impact=row.impact,
            verification=row.verification,
            first_seen_at=row.first_seen_at,
            assets=tuple(row.assets or ()),
            sources=names.get(key, ()),
        )
        for key, row in zip(keys, chosen, strict=True)
    ]


async def _cluster_sources(
    session: AsyncSession, keys: Sequence[int], until: datetime
) -> dict[int, tuple[str, ...]]:
    query = (
        select(NewsItem.id, NewsItem.cluster_id, NewsSource.name)
        .join(NewsSource, NewsSource.id == NewsItem.source_id)
        .where(or_(NewsItem.cluster_id.in_(keys), NewsItem.id.in_(keys)), NewsItem.first_seen_at <= until)
        .order_by(NewsItem.first_seen_at, NewsItem.id)
    )
    found: dict[int, list[str]] = {}
    for row in (await session.execute(query)).all():
        names = found.setdefault(_cluster(row.id, row.cluster_id), [])
        if row.name not in names:
            names.append(row.name)
    return {key: tuple(names) for key, names in found.items()}


async def news_counts(session: AsyncSession, *, since: datetime, until: datetime) -> NewsCounts:
    """Clusters with an item first seen in (since, until]: all, relevant, and relevant and verified by
    ``until``."""
    _aware(since, until)
    cluster = func.coalesce(NewsItem.cluster_id, NewsItem.id).distinct()
    relevant = NewsItem.relevant.is_(True)
    query = select(
        func.count(cluster),
        func.count(cluster).filter(relevant),
        func.count(cluster).filter(and_(relevant, _verified(until))),
    ).where(_seen(since, until))
    items, relevant_n, verified_n = (await session.execute(query)).one()
    return NewsCounts(items=int(items), relevant=int(relevant_n), verified=int(verified_n))


async def intel_alive(session: AsyncSession, *, now: datetime) -> bool:
    """A news source was fetched in (now - 24 h, now]: the intel runner is running."""
    _aware(now)
    query = (
        select(NewsSource.id)
        .where(NewsSource.last_fetch_at > now - DAY, NewsSource.last_fetch_at <= now)
        .limit(1)
    )
    return (await session.scalar(query)) is not None


async def bad_news_24h(
    session: AsyncSession, *, asset: str, exchanges: Iterable[str], now: datetime
) -> bool | None:
    """Whether a relevant, verified NEGATIVE or VERY_NEGATIVE item first seen in (now - 24 h, now] names
    ``asset`` or one of ``exchanges``. None when that cannot be told: no item at all in the window and no
    source fetched in it (the intel runner is not running)."""
    _aware(now)
    seen = _seen(now - DAY, now)
    touches = NewsItem.assets.contains([asset.upper()])
    names = sorted({name.lower() for name in exchanges})
    if names:
        touches = or_(touches, NewsItem.exchanges.overlap(names))
    bad = (
        select(NewsItem.id)
        .where(
            seen,
            NewsItem.relevant.is_(True),
            NewsItem.impact.in_(BAD_IMPACTS),
            _verified(now),
            touches,
        )
        .limit(1)
    )
    if (await session.scalar(bad)) is not None:
        return True
    if await intel_alive(session, now=now):
        return False
    return False if (await session.scalar(select(NewsItem.id).where(seen).limit(1))) is not None else None


async def fear_greed_latest(session: AsyncSession, *, now: datetime) -> FearGreedView | None:
    """The newest ``fear_greed_daily`` row fetched at or before ``now`` whose day is published by then
    (``day`` 00:00 UTC + 1 h <= now), with the value of 7 days earlier; None without one."""
    _aware(now)
    last_day = (now - FNG_PUBLISH_DELAY).astimezone(UTC).date()
    query = (
        select(FearGreedDaily)
        .where(FearGreedDaily.day <= last_day, FearGreedDaily.fetched_at <= now)
        .order_by(FearGreedDaily.day.desc())
        .limit(1)
    )
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        return None
    earlier = select(FearGreedDaily.value).where(
        FearGreedDaily.day == row.day - FNG_COMPARE, FearGreedDaily.fetched_at <= now
    )
    value_7d = await session.scalar(earlier)
    return FearGreedView(
        day=row.day,
        value=int(row.value),
        classification=row.classification,
        source=row.source,
        source_ts=row.source_ts,
        fetched_at=row.fetched_at,
        value_7d=None if value_7d is None else int(value_7d),
    )


async def community_24h(
    session: AsyncSession, *, assets: Iterable[str], now: datetime
) -> CommunityView | None:
    """Bluesky mentions per asset over the buckets that start in [now - 24 h, now) and were stored by ``now``,
    with the z-score of each asset's newest bucket. None when no asset has such a bucket."""
    _aware(now)
    symbols = list(dict.fromkeys(asset.upper() for asset in assets))
    if not symbols:
        return None
    since = now - DAY
    table = community_metrics.c
    query = (
        select(table.asset_symbol, table.bucket, table.mentions, table.z)
        .where(
            table.source == COMMUNITY_SOURCE,
            table.asset_symbol.in_(symbols),
            table.bucket >= since,
            table.bucket < now,
            table.observed_at <= now,
        )
        .order_by(table.asset_symbol, table.bucket)
    )
    totals: dict[str, int] = {}
    newest: dict[str, tuple[datetime, float | None]] = {}
    for row in (await session.execute(query)).all():
        totals[row.asset_symbol] = totals.get(row.asset_symbol, 0) + int(row.mentions)
        newest[row.asset_symbol] = (row.bucket, None if row.z is None else float(row.z))
    if not totals:
        return None
    rows = tuple(
        AssetMentions(asset=symbol, mentions=totals[symbol], z=newest[symbol][1], bucket=newest[symbol][0])
        for symbol in symbols
        if symbol in totals
    )
    return CommunityView(since=since, until=now, assets=rows)


async def community_spikes(
    session: AsyncSession, *, since: datetime, until: datetime, min_z: float = SPIKE_Z
) -> int | None:
    """Mention spikes (M10): Bluesky buckets with ``z >= min_z`` that start in ``[since, until)`` and were
    stored by ``until``, one per (asset, bucket). None when no bucket at all was stored for the window
    (the Jetstream counter is not running), so a report says "belum tersedia" instead of 0."""
    _aware(since, until)
    table = community_metrics.c
    query = select(func.count(), func.count().filter(table.z >= min_z)).where(
        table.source == COMMUNITY_SOURCE,
        table.bucket >= since,
        table.bucket < until,
        table.observed_at <= until,
    )
    buckets, spikes = (await session.execute(query)).one()
    return None if not buckets else int(spikes)

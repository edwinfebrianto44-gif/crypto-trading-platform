"""Community metrics persistence (S6, M10): Bluesky mention buckets, their same-hour history, the M10
divergence labels and the stored candles the labels are computed from."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.market.timeframes import Timeframe
from app.models.intel import community_metrics
from app.models.market import candles

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

BLUESKY = "bluesky"
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class CommunityMetric:
    """One ``community_metrics`` row. Baseline fields are None while the history is too short."""

    bucket: datetime
    asset_symbol: str
    mentions: int
    unique_authors: int
    spam_filtered: int
    baseline_mean: float | None = None
    baseline_std: float | None = None
    z: float | None = None
    source: str = BLUESKY


async def insert_metrics(session: AsyncSession, rows: Sequence[CommunityMetric]) -> int:
    """Insert bucket rows; a row already stored for the same bucket, asset and source is kept.
    Returns the number of rows inserted."""
    if not rows:
        return 0
    stmt = (
        insert(community_metrics)
        .values(
            [
                {
                    "bucket": row.bucket,
                    "asset_symbol": row.asset_symbol,
                    "source": row.source,
                    "mentions": row.mentions,
                    "unique_authors": row.unique_authors,
                    "spam_filtered": row.spam_filtered,
                    "baseline_mean": row.baseline_mean,
                    "baseline_std": row.baseline_std,
                    "z": row.z,
                }
                for row in rows
            ]
        )
        .on_conflict_do_nothing(index_elements=["bucket", "asset_symbol", "source"])
    )
    result = await session.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)


async def same_hour_history(
    session: AsyncSession,
    *,
    bucket: datetime,
    assets: Iterable[str],
    days: int = 7,
    source: str = BLUESKY,
) -> dict[str, list[tuple[datetime, int]]]:
    """(bucket start, mentions) per asset, oldest first, of the stored buckets that start in the UTC clock
    hour of ``bucket`` on each of the ``days`` previous days (the input of ``same_hour_baseline``)."""
    if bucket.tzinfo is None:
        raise ValueError(f"bucket must be timezone-aware, not {bucket.isoformat()}")
    symbols = sorted(set(assets))
    if not symbols or days < 1:
        return {}
    hour = bucket.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    column = community_metrics.c
    windows = [
        and_(
            column.bucket >= hour - timedelta(days=day),
            column.bucket < hour - timedelta(days=day) + timedelta(hours=1),
        )
        for day in range(1, days + 1)
    ]
    stmt = (
        select(column.asset_symbol, column.bucket, column.mentions)
        .where(column.source == source, column.asset_symbol.in_(symbols), or_(*windows))
        .order_by(column.asset_symbol, column.bucket)
    )
    history: dict[str, list[tuple[datetime, int]]] = {}
    for asset, start, mentions in (await session.execute(stmt)).all():
        history.setdefault(asset, []).append((start, int(mentions)))
    return history


# --- M10: divergence labels ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScoredBucket:
    """A stored bucket with a z-score and no divergence label yet."""

    bucket: datetime
    asset_symbol: str
    source: str
    mentions: int
    unique_authors: int
    baseline_mean: float | None
    baseline_std: float | None
    z: float


@dataclass(frozen=True, slots=True)
class HourCandle:
    open_time: datetime
    high: float
    low: float
    close: float


async def unlabelled_buckets(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    source: str = BLUESKY,
    limit: int = 1000,
) -> list[ScoredBucket]:
    """Buckets starting in ``[since, until]`` with a z-score and neither ``divergence`` nor
    ``price_move_atr`` stored, oldest first."""
    column = community_metrics.c
    stmt = (
        select(
            column.bucket,
            column.asset_symbol,
            column.source,
            column.mentions,
            column.unique_authors,
            column.baseline_mean,
            column.baseline_std,
            column.z,
        )
        .where(
            column.source == source,
            column.bucket >= since,
            column.bucket <= until,
            column.z.is_not(None),
            column.divergence.is_(None),
            column.price_move_atr.is_(None),
        )
        .order_by(column.bucket, column.asset_symbol)
        .limit(limit)
    )
    return [
        ScoredBucket(
            bucket=row.bucket,
            asset_symbol=row.asset_symbol,
            source=row.source,
            mentions=int(row.mentions),
            unique_authors=int(row.unique_authors),
            baseline_mean=None if row.baseline_mean is None else float(row.baseline_mean),
            baseline_std=None if row.baseline_std is None else float(row.baseline_std),
            z=float(row.z),
        )
        for row in (await session.execute(stmt)).all()
    ]


async def store_label(
    session: AsyncSession,
    *,
    bucket: datetime,
    asset_symbol: str,
    divergence: str | None,
    price_move_atr: float,
    source: str = BLUESKY,
) -> bool:
    """Store the divergence label of one bucket (``divergence`` None: no divergence). A bucket labelled
    before is left as it is. Returns whether the row was updated."""
    column = community_metrics.c
    result = await session.execute(
        update(community_metrics)
        .where(
            column.bucket == bucket,
            column.asset_symbol == asset_symbol,
            column.source == source,
            column.divergence.is_(None),
            column.price_move_atr.is_(None),
        )
        .values(divergence=divergence, price_move_atr=price_move_atr)
    )
    return bool(getattr(result, "rowcount", 0))


async def minute_closes(
    session: AsyncSession, market_id: int, *, start: datetime, end: datetime
) -> list[tuple[datetime, float]]:
    """``(close time, close)`` of the 1m candles that closed in ``(start, end]``, oldest first."""
    rows = (
        await session.execute(
            select(candles.c.open_time, candles.c.close)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == Timeframe.M1.value,
                candles.c.open_time > start - MINUTE,
                candles.c.open_time <= end - MINUTE,
            )
            .order_by(candles.c.open_time)
        )
    ).all()
    return [(row.open_time + MINUTE, float(row.close)) for row in rows]


async def hour_candles(
    session: AsyncSession, market_id: int, *, closed_by: datetime, count: int
) -> list[HourCandle]:
    """The ``count`` newest 1h candles that closed at or before ``closed_by``, oldest first."""
    rows = (
        await session.execute(
            select(candles.c.open_time, candles.c.high, candles.c.low, candles.c.close)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == Timeframe.H1.value,
                candles.c.open_time <= closed_by - HOUR,
            )
            .order_by(candles.c.open_time.desc())
            .limit(count)
        )
    ).all()
    return [
        HourCandle(open_time=row.open_time, high=float(row.high), low=float(row.low), close=float(row.close))
        for row in reversed(rows)
    ]

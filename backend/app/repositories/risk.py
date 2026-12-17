"""Storage of the risk agent (M7): open positions, ``portfolio_alerts``, the hysteresis state in
``bot_state``, order book statistics, decision notes, Fear & Greed pairs and critical exchange news.

Every function runs in the caller's transaction and never commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.intel.queries import fear_greed_latest
from app.models import BotState, FearGreedDaily, NewsItem, PortfolioAlert, PortfolioNote, PortfolioPosition

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

DAY = timedelta(days=1)
DECISION_NOTE_KINDS = ("user", "decision")
CRITICAL_EXCHANGES = ("ajaib", "indodax")
CRITICAL_ASSETS = ("USDT",)
PRECISION_LEVELS = ("HIGH", "CRITICAL")
PRECISION_KINDS = ("risk_level", "scenario_level")


def state_key(portfolio: str, asset: str) -> str:
    """``bot_state`` key of the hysteresis state of one position (SPEC §B.6)."""
    return f"risk:state:{portfolio}:{asset}"


async def held_positions(session: AsyncSession, portfolio_id: uuid.UUID) -> list[PortfolioPosition]:
    """Open positions of a portfolio, by asset."""
    query = (
        select(PortfolioPosition)
        .where(PortfolioPosition.portfolio_id == portfolio_id, PortfolioPosition.status == "open")
        .order_by(PortfolioPosition.asset_symbol)
    )
    return list((await session.execute(query)).scalars())


async def insert_portfolio_alert(session: AsyncSession, values: Mapping[str, Any]) -> uuid.UUID | None:
    """Insert one ``portfolio_alerts`` row; None when its ``dedupe_key`` is stored already (restart)."""
    stmt = (
        insert(PortfolioAlert)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[PortfolioAlert.dedupe_key])
        .returning(PortfolioAlert.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def latest_portfolio_alert(
    session: AsyncSession, portfolio_id: uuid.UUID, asset: str, *, kinds: tuple[str, ...] | None = None
) -> PortfolioAlert | None:
    query = select(PortfolioAlert).where(
        PortfolioAlert.portfolio_id == portfolio_id, PortfolioAlert.asset_symbol == asset
    )
    if kinds is not None:
        query = query.where(PortfolioAlert.kind.in_(kinds))
    query = query.order_by(PortfolioAlert.created_at.desc(), PortfolioAlert.evaluated_at.desc()).limit(1)
    return (await session.execute(query)).scalar_one_or_none()


async def due_precision(
    session: AsyncSession, *, now: datetime, horizon_h: int, limit: int = 100
) -> list[PortfolioAlert]:
    """HIGH and CRITICAL alerts evaluated at least ``horizon_h`` hours ago without ``outcome_4h``."""
    query = (
        select(PortfolioAlert)
        .where(
            PortfolioAlert.level.in_(PRECISION_LEVELS),
            PortfolioAlert.kind.in_(PRECISION_KINDS),
            PortfolioAlert.outcome_4h.is_(None),
            PortfolioAlert.evaluated_at <= now - timedelta(hours=horizon_h),
        )
        .order_by(PortfolioAlert.evaluated_at)
        .limit(limit)
    )
    return list((await session.execute(query)).scalars())


async def set_outcome(session: AsyncSession, alert_id: uuid.UUID, outcome: Mapping[str, Any]) -> None:
    await session.execute(
        update(PortfolioAlert)
        .where(PortfolioAlert.id == alert_id, PortfolioAlert.outcome_4h.is_(None))
        .values(outcome_4h=dict(outcome))
    )


async def alerts_since(
    session: AsyncSession, *, since: datetime, until: datetime, portfolio_id: uuid.UUID | None = None
) -> list[PortfolioAlert]:
    query = select(PortfolioAlert).where(
        PortfolioAlert.evaluated_at > since, PortfolioAlert.evaluated_at <= until
    )
    if portfolio_id is not None:
        query = query.where(PortfolioAlert.portfolio_id == portfolio_id)
    return list((await session.execute(query.order_by(PortfolioAlert.evaluated_at))).scalars())


@dataclass(frozen=True, slots=True)
class BookStats:
    """Order book statistics of one market at ``now`` (question 9 and the scenarios' depth)."""

    spread_1h: float | None  # median spread_bps of the last hour
    spread_7d: float | None  # median spread_bps of the last 7 days
    depth_now: float | None  # bid_depth_1pct of the newest snapshot of the last hour (quote currency)
    depth_7d: float | None  # median bid_depth_1pct of the last 7 days
    snapshots_1h: int


_BOOK_SQL = text(
    """
    SELECT
        count(*) FILTER (WHERE ts > :hour) AS snapshots_1h,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY spread_bps) FILTER (WHERE ts > :hour) AS spread_1h,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY spread_bps) AS spread_7d,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY bid_depth_1pct) AS depth_7d
      FROM orderbook_snapshots
     WHERE market_id = :market_id AND ts > :week AND ts <= :now
    """
)
_DEPTH_SQL = text(
    """
    SELECT bid_depth_1pct
      FROM orderbook_snapshots
     WHERE market_id = :market_id AND ts > :hour AND ts <= :now AND bid_depth_1pct IS NOT NULL
     ORDER BY ts DESC
     LIMIT 1
    """
)


async def book_stats(session: AsyncSession, market_id: int, *, now: datetime) -> BookStats:
    params = {"market_id": market_id, "now": now, "hour": now - timedelta(hours=1), "week": now - 7 * DAY}
    row = (await session.execute(_BOOK_SQL, params)).one()
    depth = (await session.execute(_DEPTH_SQL, params)).scalar_one_or_none()

    def number(value: Any) -> float | None:
        return None if value is None else float(value)

    return BookStats(
        spread_1h=number(row.spread_1h),
        spread_7d=number(row.spread_7d),
        depth_now=number(depth),
        depth_7d=number(row.depth_7d),
        snapshots_1h=int(row.snapshots_1h or 0),
    )


async def decision_note_since(
    session: AsyncSession, portfolio_id: uuid.UUID, asset: str, since: datetime
) -> bool:
    """A ``portfolio_notes`` row of kind ``user`` or ``decision`` for the asset at or after ``since``."""
    query = (
        select(PortfolioNote.id)
        .where(
            PortfolioNote.portfolio_id == portfolio_id,
            PortfolioNote.asset_symbol == asset,
            PortfolioNote.kind.in_(DECISION_NOTE_KINDS),
            PortfolioNote.created_at >= since,
        )
        .limit(1)
    )
    return (await session.scalar(query)) is not None


async def load_state(session: AsyncSession, key: str) -> dict[str, Any] | None:
    value = (await session.execute(select(BotState.value).where(BotState.key == key))).scalar_one_or_none()
    return dict(value) if isinstance(value, dict) else None


async def save_state(session: AsyncSession, key: str, value: Mapping[str, Any]) -> None:
    stmt = insert(BotState).values(key=key, value=dict(value))
    stmt = stmt.on_conflict_do_update(
        index_elements=[BotState.key], set_={"value": stmt.excluded.value, "updated_at": func.now()}
    )
    await session.execute(stmt)


async def fear_greed_pair(session: AsyncSession, *, now: datetime) -> tuple[int | None, int | None]:
    """The latest published Fear & Greed value and the value of the day before it (question 7)."""
    latest = await fear_greed_latest(session, now=now)
    if latest is None:
        return None, None
    previous = await session.scalar(
        select(FearGreedDaily.value).where(
            FearGreedDaily.day == latest.day - DAY, FearGreedDaily.fetched_at <= now
        )
    )
    return latest.value, None if previous is None else int(previous)


def _verified(until: datetime) -> Any:
    """Official, or confirmed at or before ``until`` (as app.intel.queries)."""
    return or_(
        NewsItem.verification == "official",
        and_(
            NewsItem.verification == "confirmed",
            or_(NewsItem.confirmed_at.is_(None), NewsItem.confirmed_at <= until),
        ),
    )


async def critical_news(session: AsyncSession, *, now: datetime) -> bool:
    """A relevant, verified VERY_NEGATIVE item about Ajaib, Indodax or USDT first seen in the last 24 h
    (the CRITICAL override)."""
    query = (
        select(NewsItem.id)
        .where(
            NewsItem.first_seen_at > now - DAY,
            NewsItem.first_seen_at <= now,
            NewsItem.relevant.is_(True),
            NewsItem.impact == "VERY_NEGATIVE",
            _verified(now),
            or_(
                NewsItem.exchanges.overlap(list(CRITICAL_EXCHANGES)),
                NewsItem.assets.overlap(list(CRITICAL_ASSETS)),
            ),
        )
        .limit(1)
    )
    return (await session.scalar(query)) is not None

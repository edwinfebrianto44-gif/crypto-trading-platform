"""Data of the full ``/detail <ASET>`` (SPEC M4-M11 §B.6): risk, scenarios, technical context and news.

The risk part is a light evaluation at ``now`` (app.risk.runner.evaluate with ``full=False``), so the level
and its start follow the runner's stored hysteresis state; nothing is written.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.intel.queries import verified_news
from app.models import Portfolio
from app.notifier.contracts import DetailContext
from app.repositories.ta import levels_for as ta_levels_for
from app.risk.runner import LevelsFor, evaluate

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import RiskSettings

NEWS_WINDOW = timedelta(hours=24)
NEWS_LIMIT = 10


async def detail_context(
    session: AsyncSession,
    *,
    portfolio_code: str,
    asset: str,
    now: datetime,
    settings: RiskSettings | None = None,
    levels_for: LevelsFor = ta_levels_for,
) -> DetailContext:
    """``risk`` (template B data plus ``level_since``), ``technical`` (trends, S1/R1, RSI, ATR%) and the
    confirmed news of the last 24 hours about the asset, newest first."""
    portfolio = await session.scalar(select(Portfolio).where(Portfolio.code == portfolio_code))
    if portfolio is None:
        return DetailContext(risk=None, technical=None, news=[])
    evaluation = await evaluate(
        session,
        portfolio,
        asset,
        now=now,
        full=False,
        settings=settings,
        levels_for=levels_for,
        technical=True,
    )
    stories = await verified_news(
        session, since=now - NEWS_WINDOW, until=now, assets=[asset], limit=NEWS_LIMIT
    )
    stories.sort(key=lambda story: story.first_seen_at, reverse=True)
    news = [
        {
            "title": story.title,
            "impact": story.impact,
            "verification": story.verification,
            "first_seen_at": story.first_seen_at.isoformat(),
        }
        for story in stories
    ]
    return DetailContext(risk=evaluation.data, technical=evaluation.technical, news=news)

"""Persistence for the research runtime (M6): bulk candles, live signal outcomes, latest statistics.

Bulk candles come from data.binance.vision files. They are refused while a paper run is ``frozen`` or
``running`` (SPEC §0.3: the run recomputes its decisions from stored candles), and they never replace a
stored candle (ON CONFLICT DO NOTHING).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, exists, select
from sqlalchemy.dialects.postgresql import insert

from app.models import Market, SignalStat
from app.models.market import candles
from app.models.paper import PaperRun
from app.models.signals import signal_outcomes, ta_signals
from app.opportunity.grade import StatRef
from app.repositories.market import dt_to_ms, ms_to_dt

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.market.candles import Candle
    from app.market.timeframes import Timeframe

BULK = "bulk"
ACTIVE_RUN_STATUSES = ("frozen", "running")
TA_DETECTOR = "ta20"
PATTERN_PREFIX = "pattern."
OUT_OF_SAMPLE = "out_of_sample"
ALL_SCOPE = "ALL"
_BATCH = 1000


class PaperRunActiveError(RuntimeError):
    """A paper run is frozen or running: bulk candles may not be stored (SPEC §0.3)."""


@dataclass(frozen=True, slots=True)
class PendingOutcome:
    """A ``ta_signals`` row whose outcome at ``horizon`` candles is due and not stored yet."""

    market_id: int
    timeframe: str
    open_time_ms: int
    name: str
    detector_version: int
    horizon: int


async def paper_run_active(session: AsyncSession) -> bool:
    """True while any ``paper_runs`` row is ``frozen`` or ``running``."""
    stmt = select(exists().where(PaperRun.status.in_(ACTIVE_RUN_STATUSES)))
    return bool((await session.execute(stmt)).scalar_one())


async def binance_market_id(session: AsyncSession, exchange_symbol: str) -> int | None:
    stmt = select(Market.id).where(Market.exchange == "binance", Market.exchange_symbol == exchange_symbol)
    return (await session.execute(stmt)).scalar_one_or_none()


async def insert_bulk_candles(session: AsyncSession, market_id: int, items: Sequence[Candle]) -> int:
    """Store candles with ``source='bulk'``; existing candles stay as they are. Returns rows inserted.

    Raises ``PaperRunActiveError`` (before writing anything) while a paper run is frozen or running; the
    check runs in the caller's transaction.
    """
    if not items:
        return 0
    if await paper_run_active(session):
        raise PaperRunActiveError("a paper run is frozen or running: bulk candles are not stored (SPEC 0.3)")
    inserted = 0
    for start in range(0, len(items), _BATCH):
        batch = items[start : start + _BATCH]
        stmt = (
            insert(candles)
            .values(
                [
                    {
                        "market_id": market_id,
                        "timeframe": c.timeframe.value,
                        "open_time": ms_to_dt(c.open_time),
                        "close_time": ms_to_dt(c.close_time),
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                        "quote_volume": c.quote_volume,
                        "trades": c.trades,
                        "taker_buy_base": c.taker_buy_base,
                        "taker_buy_quote": c.taker_buy_quote,
                        "source": BULK,
                    }
                    for c in batch
                ]
            )
            .on_conflict_do_nothing(index_elements=["market_id", "timeframe", "open_time"])
            .returning(candles.c.open_time)
        )
        inserted += len((await session.execute(stmt)).all())
    return inserted


async def pending_outcomes(
    session: AsyncSession,
    *,
    timeframe: Timeframe,
    horizon: int,
    cost_model: str,
    now: datetime,
    since: datetime,
    limit: int = 1000,
) -> list[PendingOutcome]:
    """Stable, non-neutral ta20 pattern rows of ``timeframe`` whose exit candle has closed by ``now``
    (``open_time + (horizon + 1) x timeframe <= now``), opened at or after ``since``, without an outcome for
    this horizon and cost model; oldest first."""
    cutoff = ms_to_dt(dt_to_ms(now) - (horizon + 1) * timeframe.duration_ms)
    o = signal_outcomes.c
    s = ta_signals.c
    stored = exists().where(
        and_(
            o.market_id == s.market_id,
            o.timeframe == s.timeframe,
            o.open_time == s.open_time,
            o.name == s.name,
            o.detector_version == s.detector_version,
            o.horizon == horizon,
            o.cost_model == cost_model,
        )
    )
    stmt = (
        select(s.market_id, s.timeframe, s.open_time, s.name, s.detector_version)
        .where(
            s.timeframe == timeframe.value,
            s.open_time >= since,
            s.open_time <= cutoff,
            s.direction != "neutral",
            s.name.startswith(PATTERN_PREFIX),
            s.context["detector"].astext == TA_DETECTOR,
            s.context["warmup"]["stable"].astext == "true",
            ~stored,
        )
        .order_by(s.open_time, s.market_id, s.name)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [
        PendingOutcome(
            market_id=r.market_id,
            timeframe=r.timeframe,
            open_time_ms=dt_to_ms(r.open_time),
            name=r.name,
            detector_version=r.detector_version,
            horizon=horizon,
        )
        for r in rows
    ]


async def insert_outcomes(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> int:
    """Store ``signal_outcomes`` rows; a stored outcome is kept (ON CONFLICT DO NOTHING). Returns rows
    inserted."""
    inserted = 0
    for start in range(0, len(rows), _BATCH):
        stmt = (
            insert(signal_outcomes)
            .values(list(rows[start : start + _BATCH]))
            .on_conflict_do_nothing(constraint="pk_signal_outcomes")
            .returning(signal_outcomes.c.open_time)
        )
        inserted += len((await session.execute(stmt)).all())
    return inserted


async def stats_of_run(session: AsyncSession, run_id: Any) -> list[SignalStat]:
    """Every ``signal_stats`` row of a run, in insertion order."""
    stmt = select(SignalStat).where(SignalStat.run_id == run_id).order_by(SignalStat.id)
    return list((await session.execute(stmt)).scalars())


async def latest_stats(
    session: AsyncSession,
    *,
    name: str,
    timeframe: str,
    detector_version: int,
    cost_model: str = "ajaib_assumed_v1",
    horizon: str | None = None,
    scope: str = ALL_SCOPE,
) -> StatRef | None:
    """The newest out-of-sample row (not a walk-forward fold) of a setup, for the evidence grade.

    Without ``horizon``, the first stored row of the newest run wins (the shortest horizon of the run).
    """
    conditions = [
        SignalStat.name == name,
        SignalStat.timeframe == timeframe,
        SignalStat.detector_version == detector_version,
        SignalStat.cost_model == cost_model,
        SignalStat.scope == scope,
        SignalStat.split == OUT_OF_SAMPLE,
        SignalStat.fold.is_(None),
    ]
    if horizon is not None:
        conditions.append(SignalStat.horizon == horizon)
    stmt = (
        select(SignalStat).where(*conditions).order_by(SignalStat.computed_at.desc(), SignalStat.id).limit(1)
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None
    return StatRef(
        id=row.id,
        n_oos=row.n,
        passes_claim_rule=bool(row.passes_claim_rule),
        hit_rate=row.hit_rate,
        wilson_lo=row.wilson_lo,
        wilson_hi=row.wilson_hi,
        mean_net=row.mean_net,
        baseline_hit_rate=row.baseline_hit_rate,
    )

"""Persistence for rule signals, paper trades and validation statistics (docs/SIGNALS.md)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.models import Asset, Market, PaperTrade, SignalStat
from app.models.market import candles
from app.models.signals import ta_signals
from app.repositories.market import dt_to_ms, ms_to_dt
from app.ta.bars import Bar

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.market.timeframes import Timeframe
    from app.ta.paper import ClosedTrade
    from app.ta.rules import Evaluation

SHADOW = "shadow"


def _bars(rows: Sequence[Any]) -> list[Bar]:
    return [Bar(dt_to_ms(r.open_time), r.open, r.high, r.low, r.close) for r in rows]


def _candle_columns() -> tuple[Any, ...]:
    return (candles.c.open_time, candles.c.open, candles.c.high, candles.c.low, candles.c.close)


async def load_bars(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, start_ms: int, end_ms: int
) -> list[Bar]:
    """Candles with ``start_ms <= open_time < end_ms``, oldest first."""
    rows = (
        await session.execute(
            select(*_candle_columns())
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time >= ms_to_dt(start_ms),
                candles.c.open_time < ms_to_dt(end_ms),
            )
            .order_by(candles.c.open_time)
        )
    ).all()
    return _bars(rows)


async def recent_bars(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, until_ms: int, limit: int
) -> list[Bar]:
    """The ``limit`` newest candles with ``open_time <= until_ms``, oldest first."""
    rows = (
        await session.execute(
            select(*_candle_columns())
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time <= ms_to_dt(until_ms),
            )
            .order_by(candles.c.open_time.desc())
            .limit(limit)
        )
    ).all()
    return _bars(list(reversed(rows)))


async def latest_signal_time(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, name: str, version: int
) -> int | None:
    value = (
        await session.execute(
            select(func.max(ta_signals.c.open_time)).where(
                ta_signals.c.market_id == market_id,
                ta_signals.c.timeframe == timeframe.value,
                ta_signals.c.name == name,
                ta_signals.c.detector_version == version,
            )
        )
    ).scalar_one()
    return dt_to_ms(value) if value is not None else None


async def signal_direction_at(
    session: AsyncSession, market_id: int, timeframe: Timeframe, open_time_ms: int, *, name: str, version: int
) -> str | None:
    value: str | None = (
        await session.execute(
            select(ta_signals.c.direction).where(
                ta_signals.c.market_id == market_id,
                ta_signals.c.timeframe == timeframe.value,
                ta_signals.c.open_time == ms_to_dt(open_time_ms),
                ta_signals.c.name == name,
                ta_signals.c.detector_version == version,
            )
        )
    ).scalar_one_or_none()
    return value


async def insert_signal(
    session: AsyncSession,
    *,
    market_id: int,
    timeframe: Timeframe,
    name: str,
    version: int,
    params_hash: str,
    evaluation: Evaluation,
    shadow: bool,
) -> bool:
    """Store one evaluation; False when this candle was evaluated already (nothing written)."""
    stmt = (
        insert(ta_signals)
        .values(
            market_id=market_id,
            timeframe=timeframe.value,
            open_time=ms_to_dt(evaluation.open_time),
            name=name,
            detector_version=version,
            direction=evaluation.direction,
            params_hash=params_hash,
            context=evaluation.context(),
            checks_passed=evaluation.checks_passed,
            shadow=shadow,
        )
        .on_conflict_do_nothing(
            index_elements=["market_id", "timeframe", "open_time", "name", "detector_version"]
        )
    )
    result = await session.execute(stmt)
    return bool(getattr(result, "rowcount", 0))


async def open_paper_trade(
    session: AsyncSession, market_id: int, *, rule_name: str, rule_version: int, source: str = SHADOW
) -> PaperTrade | None:
    return (
        await session.execute(
            select(PaperTrade).where(
                PaperTrade.market_id == market_id,
                PaperTrade.rule_name == rule_name,
                PaperTrade.rule_version == rule_version,
                PaperTrade.source == source,
                PaperTrade.status == "open",
            )
        )
    ).scalar_one_or_none()


def new_paper_trade(
    *,
    market_id: int,
    asset_symbol: str,
    timeframe: Timeframe,
    rule_name: str,
    rule_version: int,
    params_hash: str,
    cost_model: str,
    entry_signal_time: int,
    entry_time: int,
    entry_price: float,
    source: str = SHADOW,
) -> PaperTrade:
    return PaperTrade(
        source=source,
        market_id=market_id,
        asset_symbol=asset_symbol,
        timeframe=timeframe.value,
        rule_name=rule_name,
        rule_version=rule_version,
        params_hash=params_hash,
        cost_model=cost_model,
        entry_signal_time=ms_to_dt(entry_signal_time),
        entry_time=ms_to_dt(entry_time),
        entry_price=entry_price,
        status="open",
    )


def close_paper_trade(trade: PaperTrade, closed: ClosedTrade) -> None:
    trade.exit_signal_time = (
        ms_to_dt(closed.exit_signal_time) if closed.exit_signal_time is not None else None
    )
    trade.exit_time = ms_to_dt(closed.exit_time)
    trade.exit_price = closed.exit_price
    trade.ret_gross = closed.ret_gross
    trade.ret_net = closed.ret_net
    trade.mae = closed.mae
    trade.mfe = closed.mfe
    trade.candles_held = closed.candles_held
    trade.exit_reason = closed.exit_reason
    trade.status = "closed"


@dataclass(frozen=True, slots=True)
class SignalRow:
    asset: str
    open_time: datetime
    direction: str
    context: dict[str, Any]


async def signals_since(
    session: AsyncSession, timeframe: Timeframe, *, name: str, version: int, since: datetime
) -> list[SignalRow]:
    """Every evaluation since ``since``, oldest first, with the asset symbol."""
    rows = (
        await session.execute(
            select(Asset.symbol, ta_signals.c.open_time, ta_signals.c.direction, ta_signals.c.context)
            .join(Market, Market.id == ta_signals.c.market_id)
            .join(Asset, Asset.id == Market.asset_id)
            .where(
                ta_signals.c.timeframe == timeframe.value,
                ta_signals.c.name == name,
                ta_signals.c.detector_version == version,
                ta_signals.c.open_time >= since,
            )
            .order_by(ta_signals.c.open_time, Asset.symbol)
        )
    ).all()
    return [SignalRow(r.symbol, r.open_time, r.direction, dict(r.context)) for r in rows]


async def paper_trades_since(
    session: AsyncSession, *, rule_name: str, rule_version: int, since: datetime, source: str = SHADOW
) -> list[PaperTrade]:
    """Trades entered since ``since`` plus any trade still open, oldest first."""
    rows = (
        await session.execute(
            select(PaperTrade)
            .where(
                PaperTrade.rule_name == rule_name,
                PaperTrade.rule_version == rule_version,
                PaperTrade.source == source,
                (PaperTrade.entry_time >= since) | (PaperTrade.status == "open"),
            )
            .order_by(PaperTrade.entry_time, PaperTrade.asset_symbol)
        )
    ).scalars()
    return list(rows)


async def save_signal_stats(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> int:
    if not rows:
        return 0
    # A multi-row INSERT needs the same columns in every row.
    columns = sorted({key for row in rows for key in row})
    await session.execute(insert(SignalStat).values([{c: row.get(c) for c in columns} for row in rows]))
    return len(rows)


async def latest_stats_run(session: AsyncSession, *, name_prefix: str, version: int) -> list[SignalStat]:
    """All rows of the newest saved backtest run of a rule."""
    run_id = (
        await session.execute(
            select(SignalStat.run_id)
            .where(SignalStat.name.startswith(name_prefix), SignalStat.detector_version == version)
            .order_by(SignalStat.computed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if run_id is None:
        return []
    return list((await session.execute(select(SignalStat).where(SignalStat.run_id == run_id))).scalars())

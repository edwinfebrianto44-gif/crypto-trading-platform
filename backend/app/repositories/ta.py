"""Persistence for the TA engine (M5, shadow): candle frames, ATR% history, ``ta_signals`` rows of detector
``ta20`` (app/ta/engine_core.py) and the runner's catch-up progress in ``bot_state``.

Progress is stored per series under ``ta:progress:<market_id>:<timeframe>`` as
``{"open_time": <ms>, "detector_version": <n>}``: every candle of the series up to that open time has been
evaluated. It only moves forward, and a stored progress of another detector version counts as none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app.market.timeframes import DAY_MS, Timeframe, floor_open_time
from app.models import BotState
from app.models.market import candles
from app.models.signals import ta_signals
from app.repositories.market import dt_to_ms, ms_to_dt
from app.ta import indicators
from app.ta.engine_core import DETECTOR_VERSION, PATTERN_PREFIX, REGIME_PREFIX, TaSignal
from app.ta.frame import CandleFrame, CandleRow
from app.ta.levels import LEVEL_TIMEFRAMES, LevelSet, level_set

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.repositories.market import MarketRef

PROGRESS_PREFIX = "ta:progress:"
ATR_PERIOD = 14
# Candles before the ATR% window, so the first ATR14 values in it are warmed up.
ATR_WARMUP_CANDLES = 100
_INSERT_BATCH = 1000
_PK = ["market_id", "timeframe", "open_time", "name", "detector_version"]
# Price for levels_for: the newest close of the first of these timeframes that has a closed candle.
_PRICE_TIMEFRAMES = (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4)


def progress_key(market_id: int, timeframe: Timeframe) -> str:
    return f"{PROGRESS_PREFIX}{market_id}:{timeframe.value}"


def _candle_row(row: Any) -> CandleRow:
    return CandleRow(
        open_time=dt_to_ms(row.open_time),
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
        quote_volume=row.quote_volume,
        taker_buy_quote=row.taker_buy_quote,
    )


async def load_frame(
    session: AsyncSession,
    market_id: int,
    timeframe: Timeframe,
    *,
    until_ms: int,
    limit: int,
    after_ms: int | None = None,
) -> CandleFrame:
    """The ``limit`` newest candles with ``after_ms < open_time <= until_ms``, oldest first."""
    query = select(
        candles.c.open_time,
        candles.c.open,
        candles.c.high,
        candles.c.low,
        candles.c.close,
        candles.c.volume,
        candles.c.quote_volume,
        candles.c.taker_buy_quote,
    ).where(
        candles.c.market_id == market_id,
        candles.c.timeframe == timeframe.value,
        candles.c.open_time <= ms_to_dt(until_ms),
    )
    if after_ms is not None:
        query = query.where(candles.c.open_time > ms_to_dt(after_ms))
    rows = (await session.execute(query.order_by(candles.c.open_time.desc()).limit(limit))).all()
    return CandleFrame(timeframe, tuple(_candle_row(row) for row in reversed(rows)))


async def stored_candles(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, after_ms: int, until_ms: int, limit: int
) -> list[tuple[int, str]]:
    """(open time, source) of the stored candles with ``after_ms < open_time <= until_ms``, oldest first, at
    most ``limit``."""
    rows = (
        await session.execute(
            select(candles.c.open_time, candles.c.source)
            .where(
                candles.c.market_id == market_id,
                candles.c.timeframe == timeframe.value,
                candles.c.open_time > ms_to_dt(after_ms),
                candles.c.open_time <= ms_to_dt(until_ms),
            )
            .order_by(candles.c.open_time)
            .limit(limit)
        )
    ).all()
    return [(dt_to_ms(row.open_time), row.source) for row in rows]


async def atr_pct_history(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, as_of_ms: int, days: int
) -> list[float]:
    """ATR% (100 x ATR14 / close) of the ``timeframe`` candles that closed within the ``days`` before the
    newest close at or before ``as_of_ms``, oldest first. It depends only on that close, so every evaluation
    between two closes of ``timeframe`` gets the same history."""
    duration = timeframe.duration_ms
    newest_close = floor_open_time(as_of_ms, timeframe)
    window = days * DAY_MS
    frame = await load_frame(
        session,
        market_id,
        timeframe,
        until_ms=newest_close - duration,
        limit=window // duration + ATR_WARMUP_CANDLES,
    )
    atr = indicators.atr(frame.highs(), frame.lows(), frame.closes(), ATR_PERIOD)
    start = newest_close - window
    return [
        100.0 * value / row.close
        for row, value in zip(frame.rows, atr, strict=True)
        if value is not None and row.close > 0 and row.open_time + duration > start
    ]


async def insert_ta_signals(session: AsyncSession, signals: Sequence[TaSignal]) -> list[TaSignal]:
    """Store rows; a row whose key (market, timeframe, open time, name, detector version) exists is left
    alone. Returns the rows actually inserted."""
    inserted: set[tuple[int, str, int, str, int]] = set()
    for start in range(0, len(signals), _INSERT_BATCH):
        batch = signals[start : start + _INSERT_BATCH]
        stmt = (
            insert(ta_signals)
            .values(
                [
                    {
                        "market_id": signal.market_id,
                        "timeframe": signal.timeframe,
                        "open_time": ms_to_dt(signal.open_time_ms),
                        "name": signal.name,
                        "detector_version": signal.detector_version,
                        "direction": signal.direction,
                        "params_hash": signal.params_hash,
                        "context": signal.context,
                        "checks_passed": signal.checks_passed,
                        "shadow": signal.shadow,
                    }
                    for signal in batch
                ]
            )
            .on_conflict_do_nothing(index_elements=_PK)
            .returning(*(ta_signals.c[name] for name in _PK))
        )
        for row in (await session.execute(stmt)).all():
            inserted.add(
                (row.market_id, row.timeframe, dt_to_ms(row.open_time), row.name, row.detector_version)
            )
    return [signal for signal in signals if _key(signal) in inserted]


def _key(signal: TaSignal) -> tuple[int, str, int, str, int]:
    return (signal.market_id, signal.timeframe, signal.open_time_ms, signal.name, signal.detector_version)


async def ta_progress(session: AsyncSession, market_id: int, timeframe: Timeframe) -> int | None:
    """Open time of the newest candle of the series evaluated in order, or None (never, or another detector
    version)."""
    value = (
        await session.execute(
            select(BotState.value).where(BotState.key == progress_key(market_id, timeframe))
        )
    ).scalar_one_or_none()
    if not value or value.get("detector_version") != DETECTOR_VERSION or "open_time" not in value:
        return None
    return int(value["open_time"])


async def set_ta_progress(
    session: AsyncSession, market_id: int, timeframe: Timeframe, open_time_ms: int
) -> None:
    """Record progress; an older open time than the stored one (same detector version) changes nothing."""
    stmt = insert(BotState).values(
        key=progress_key(market_id, timeframe),
        value={"open_time": open_time_ms, "detector_version": DETECTOR_VERSION},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[BotState.key],
        set_={"value": stmt.excluded.value, "updated_at": func.now()},
        where=text(
            "(bot_state.value->>'detector_version') IS DISTINCT FROM (excluded.value->>'detector_version') "
            "OR (bot_state.value->>'open_time') IS NULL "
            "OR (bot_state.value->>'open_time')::bigint < (excluded.value->>'open_time')::bigint"
        ),
    )
    await session.execute(stmt)


def _signal(row: Any) -> TaSignal:
    return TaSignal(
        market_id=row.market_id,
        timeframe=row.timeframe,
        open_time_ms=dt_to_ms(row.open_time),
        name=row.name,
        detector_version=row.detector_version,
        direction=row.direction,
        params_hash=row.params_hash,
        context=dict(row.context),
        checks_passed=row.checks_passed,
        shadow=row.shadow,
    )


def _columns() -> tuple[Any, ...]:
    c = ta_signals.c
    return (
        c.market_id,
        c.timeframe,
        c.open_time,
        c.name,
        c.detector_version,
        c.direction,
        c.params_hash,
        c.context,
        c.checks_passed,
        c.shadow,
    )


async def recent_ta_signals(
    session: AsyncSession,
    *,
    since_ms: int,
    market_id: int | None = None,
    timeframe: Timeframe | None = None,
    prefix: str | None = None,
    limit: int = 1000,
) -> list[TaSignal]:
    """TA engine rows (``pattern.*`` and ``regime.*`` of the current detector version) whose candle opened
    at or after ``since_ms``, newest first; ``prefix`` narrows the names (e.g. ``"pattern."``)."""
    query = select(*_columns()).where(
        ta_signals.c.open_time >= ms_to_dt(since_ms),
        ta_signals.c.detector_version == DETECTOR_VERSION,
    )
    if prefix is not None:
        query = query.where(ta_signals.c.name.startswith(prefix, autoescape=True))
    else:
        query = query.where(
            or_(
                ta_signals.c.name.startswith(PATTERN_PREFIX, autoescape=True),
                ta_signals.c.name.startswith(REGIME_PREFIX, autoescape=True),
            )
        )
    if market_id is not None:
        query = query.where(ta_signals.c.market_id == market_id)
    if timeframe is not None:
        query = query.where(ta_signals.c.timeframe == timeframe.value)
    query = query.order_by(ta_signals.c.open_time.desc(), ta_signals.c.name).limit(limit)
    return [_signal(row) for row in (await session.execute(query)).all()]


async def latest_regime(
    session: AsyncSession, market_id: int, timeframe: Timeframe, *, at_ms: int | None = None
) -> TaSignal | None:
    """The newest regime row of the series, of a candle closed at ``at_ms`` when given."""
    query = select(*_columns()).where(
        ta_signals.c.market_id == market_id,
        ta_signals.c.timeframe == timeframe.value,
        ta_signals.c.detector_version == DETECTOR_VERSION,
        ta_signals.c.name.startswith(REGIME_PREFIX, autoescape=True),
    )
    if at_ms is not None:
        query = query.where(ta_signals.c.open_time <= ms_to_dt(at_ms - timeframe.duration_ms))
    row = (await session.execute(query.order_by(ta_signals.c.open_time.desc()).limit(1))).first()
    return None if row is None else _signal(row)


async def levels_for(
    session: AsyncSession,
    market: MarketRef,
    now: datetime,
    *,
    min_touches: int = 1,
    history: int = 600,
) -> LevelSet | None:
    """Support and resistance of ``market`` from the candles closed at ``now`` (the ``history`` newest of
    15m, 1h and 4h, and the previous day's 1d candle), at the newest close of 5m, 15m, 1h or 4h; None when
    no such candle is stored."""
    as_of_ms = dt_to_ms(now)
    frames: dict[Timeframe, CandleFrame] = {}
    for timeframe in (*LEVEL_TIMEFRAMES, Timeframe.D1):
        limit = 2 if timeframe is Timeframe.D1 else history
        frames[timeframe] = await load_frame(
            session,
            market.market_id,
            timeframe,
            until_ms=floor_open_time(as_of_ms, timeframe) - timeframe.duration_ms,
            limit=limit,
        )
    price: float | None = None
    for timeframe in _PRICE_TIMEFRAMES:
        frame = frames.get(timeframe)
        if frame is None:
            frame = await load_frame(
                session,
                market.market_id,
                timeframe,
                until_ms=floor_open_time(as_of_ms, timeframe) - timeframe.duration_ms,
                limit=1,
            )
        if frame.rows:
            price = frame.rows[-1].close
            break
    if price is None:
        return None
    return level_set(frames, as_of_ms=as_of_ms, price=price, min_touches=min_touches)

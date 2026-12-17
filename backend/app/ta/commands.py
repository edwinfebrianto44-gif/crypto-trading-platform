"""CLI commands of the TA engine (M5, shadow): ``ta-scan`` and ``ta-bench``.

ta-scan   evaluate the stored candles of the last days with the TA engine and print the rows per timeframe
          and name; ``--store`` also inserts them (ON CONFLICT DO NOTHING, progress is not touched)
ta-bench  time one 4h-boundary pass (every watched market x the pattern timeframes, the candles closing at
          the newest stored 4h close) through ``TaRunner.on_candle`` without storing: cold (empty frame
          cache) and warm (cached frames); SPEC M5 target: under 5 s per pass
"""

from __future__ import annotations

import statistics
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.core.clock import FakeClock, SystemClock
from app.core.config import DatabaseSettings, TaSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.market.timeframes import DAY_MS, Timeframe, last_closed_open_time
from app.repositories.market import MarketRef, active_markets, latest_open_time, ms_to_dt
from app.ta.runner import TaRunner

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

EXCHANGE = "binance"
BENCH_TARGET_S = 5.0


def _chosen(markets: Sequence[MarketRef], assets: Sequence[str]) -> list[MarketRef]:
    wanted = {asset.upper() for asset in assets}
    return [m for m in markets if not wanted or m.asset.upper() in wanted]


async def scan(
    sessions: async_sessionmaker[AsyncSession],
    markets: Sequence[MarketRef],
    settings: TaSettings,
    *,
    now_ms: int,
    days: float,
    store: bool,
) -> Counter[tuple[str, str]]:
    """Rows per (timeframe, name) of the candles closed in the ``days`` before ``now_ms``."""
    runner = TaRunner(sessions, SystemClock(), settings, store=store)
    counts: Counter[tuple[str, str]] = Counter()
    start_ms = now_ms - int(days * DAY_MS)
    for market in markets:
        for timeframe in runner.timeframes:
            rows = await runner.evaluate_range(
                market,
                timeframe,
                start_ms=start_ms,
                end_ms=last_closed_open_time(now_ms, timeframe),
            )
            counts.update((row.timeframe, row.name) for row in rows)
    return counts


async def ta_scan(*, days: float = 1.0, assets: Sequence[str] = (), store: bool = False) -> int:
    settings = load_settings(TaSettings)
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        sessions = create_session_factory(engine)
        async with sessions() as session:
            markets = _chosen(await active_markets(session, EXCHANGE), assets)
        if not markets:
            print("No watched Binance market matches.")
            return 1
        now_ms = int(time.time() * 1000)
        counts = await scan(sessions, markets, settings, now_ms=now_ms, days=days, store=store)
    finally:
        await engine.dispose()
    print(f"TA engine (shadow, nothing is sent): last {days:g} days, {len(markets)} markets")
    if not counts:
        print("No rows: no stored candles in the window.")
        return 1
    for (timeframe, name), count in sorted(counts.items()):
        print(f"  {timeframe:>4} {name:36} {count:6}")
    print(f"Total {sum(counts.values())} rows" + (" (stored where new)" if store else " (not stored)"))
    return 0


@dataclass(frozen=True, slots=True)
class BenchResult:
    boundary_ms: int
    calls: int
    rows: int
    cold_s: list[float]
    warm_s: list[float]


async def bench(
    sessions: async_sessionmaker[AsyncSession],
    markets: Sequence[MarketRef],
    settings: TaSettings,
    *,
    passes: int = 5,
    timeframes: Sequence[Timeframe] = (Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4),
) -> BenchResult | None:
    """Time 4h-boundary passes; None without a stored 4h candle."""
    async with sessions() as session:
        newest = await latest_open_time(session, markets[0].market_id, Timeframe.H4)
    if newest is None:
        return None
    boundary = newest + Timeframe.H4.duration_ms
    clock = FakeClock(ms_to_dt(boundary + 30_000))
    cold: list[float] = []
    warm: list[float] = []
    rows = calls = 0
    for _ in range(passes):
        runner = TaRunner(sessions, clock, settings, store=False)
        for target in (cold, warm):
            calls = rows = 0
            started = time.perf_counter()
            for market in markets:
                for timeframe in timeframes:
                    rows += await runner.on_candle(market, timeframe, boundary - timeframe.duration_ms)
                    calls += 1
            target.append(time.perf_counter() - started)
    return BenchResult(boundary, calls, rows, cold, warm)


async def ta_bench(*, passes: int = 5, assets: Sequence[str] = ()) -> int:
    settings = load_settings(TaSettings)
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        sessions = create_session_factory(engine)
        async with sessions() as session:
            markets = _chosen(await active_markets(session, EXCHANGE), assets)
        if not markets:
            print("No watched Binance market matches.")
            return 1
        result = await bench(sessions, markets, settings, passes=passes)
    finally:
        await engine.dispose()
    if result is None:
        print("No stored 4h candle: nothing to time.")
        return 1
    print(report(result, len(markets)))
    return 0 if statistics.median(result.cold_s) < BENCH_TARGET_S else 1


def report(result: BenchResult, markets: int) -> str:
    boundary = datetime.fromtimestamp(result.boundary_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"ta-bench: 4h boundary {boundary}, {markets} markets, {result.calls} on_candle calls per pass, "
        f"{result.rows} rows (not stored)"
    ]
    for label, values in (("cold (empty cache)", result.cold_s), ("warm (cached frames)", result.warm_s)):
        lines.append(
            f"  {label:21} min {min(values):.3f} s  median {statistics.median(values):.3f} s  "
            f"max {max(values):.3f} s  ({len(values)} passes)"
        )
    lines.append(f"  target: under {BENCH_TARGET_S:g} s per pass")
    return "\n".join(lines)

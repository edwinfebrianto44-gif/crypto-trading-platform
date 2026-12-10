"""CLI commands for the signal rule: ``signals-backtest`` and ``signals-report`` (docs/SIGNALS.md)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from app import __version__
from app.core.config import DatabaseSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.core.timefmt import format_wib
from app.repositories.market import active_markets
from app.repositories.signals import (
    latest_stats_run,
    load_bars,
    paper_trades_since,
    save_signal_stats,
    signals_since,
)
from app.research.backtest import ALL_SCOPE, BACKTEST_VERSION, WARMUP_CANDLES, run_backtest, stat_rows
from app.research.report import ACTION_LABELS, pct, render
from app.research.stats import summarize
from app.ta.bars import Bar, gaps
from app.ta.paper import AJAIB_ASSUMED
from app.ta.rules import ACTIONS, DEFAULT_PARAMS, RULE_NAME, RULE_TIMEFRAME, RULE_VERSION, Action

if TYPE_CHECKING:
    from app.models import PaperTrade, SignalStat

EXCHANGE = "binance"
CODE_VERSION = f"app {__version__}, backtest v{BACKTEST_VERSION}"
CANDLE = timedelta(milliseconds=RULE_TIMEFRAME.duration_ms)


def add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def default_period(today: date) -> tuple[date, date, date]:
    """The last 12 full calendar months; the last 4 of them are out-of-sample."""
    end = date(today.year, today.month, 1)
    return add_months(end, -12), add_months(end, -4), end


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


async def signals_backtest(
    *, start: date | None, split: date | None, end: date | None, save: bool, detail: bool, allow_gaps: bool
) -> int:
    default_start, default_split, default_end = default_period(datetime.now(UTC).date())
    start, split, end = start or default_start, split or default_split, end or default_end
    if not start < split < end:
        print("expected --start < --split < --end")
        return 2
    duration = RULE_TIMEFRAME.duration_ms
    start_ms, split_ms, end_ms = _ms(start), _ms(split), _ms(end)
    load_from = start_ms - WARMUP_CANDLES * duration

    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    sessions = create_session_factory(engine)
    try:
        async with sessions() as session:
            markets = await active_markets(session, EXCHANGE)
            series: dict[str, list[Bar]] = {}
            for market in markets:
                series[market.asset] = await load_bars(
                    session, market.market_id, RULE_TIMEFRAME, start_ms=load_from, end_ms=end_ms
                )
        problems = _data_problems(series, load_from, end_ms, duration, allow_gaps=allow_gaps)
        if problems:
            for problem in problems:
                print(problem)
            return 1
        result = run_backtest(
            series,
            start=start_ms,
            split_at=split_ms,
            end=end_ms,
            params=DEFAULT_PARAMS,
            costs=AJAIB_ASSUMED,
            duration_ms=duration,
        )
        for line in render(result, detail=detail):
            print(line)
        if save:
            run_id = uuid.uuid4()
            rows = stat_rows(
                result,
                run_id=run_id,
                code_version=CODE_VERSION,
                timeframe=RULE_TIMEFRAME.value,
                name=RULE_NAME,
                version=RULE_VERSION,
            )
            async with sessions() as session, session.begin():
                await save_signal_stats(session, rows)
            print(f"saved {len(rows)} rows to signal_stats, run_id {run_id}")
        return 0
    finally:
        await engine.dispose()


def _data_problems(
    series: dict[str, list[Bar]], start_ms: int, end_ms: int, duration: int, *, allow_gaps: bool
) -> list[str]:
    if not series:
        return ["no watched Binance markets: run seed-watchlist first"]
    expected = (end_ms - start_ms) // duration
    problems: list[str] = []
    for asset, bars in sorted(series.items()):
        if not bars or bars[0].open_time > start_ms:
            first = format_wib(datetime.fromtimestamp(bars[0].open_time / 1000, UTC)) if bars else "none"
            problems.append(
                f"{asset}: 4h candles start at {first}; the test needs them from the warm-up start"
            )
            continue
        found = gaps(bars, duration)
        if found and not allow_gaps:
            problems.append(
                f"{asset}: {len(found)} gaps, {len(bars)} of {expected} candles (use --allow-gaps)"
            )
    return problems


async def signals_report(*, days: int) -> int:
    since = datetime.now(UTC) - timedelta(days=days)
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        async with create_session_factory(engine)() as session:
            signals = await signals_since(
                session, RULE_TIMEFRAME, name=RULE_NAME, version=RULE_VERSION, since=since
            )
            trades = await paper_trades_since(
                session, rule_name=RULE_NAME, rule_version=RULE_VERSION, since=since
            )
            stats = await latest_stats_run(session, name_prefix=RULE_NAME, version=RULE_VERSION)
    finally:
        await engine.dispose()

    print(f"Signal rule {RULE_NAME} v{RULE_VERSION}: paper trading, nothing is sent to Telegram")
    print(f"Window: last {days} days, since {format_wib(since)}")
    if not signals:
        print("No evaluations yet. The analysis service stores one per asset at every 4h close.")
        return 1
    first = signals[0].open_time
    print(f"Evaluations: {len(signals)} since {format_wib(first)}")

    print("\nLatest decision per asset (candle close time):")
    latest: dict[str, tuple[datetime, str, dict[str, object]]] = {}
    for row in signals:
        latest[row.asset] = (row.open_time, row.direction, row.context)
    for asset, (open_time, direction, context) in sorted(latest.items()):
        closed_at = open_time + CANDLE
        print(
            f"  {asset:5} {ACTION_LABELS[ACTIONS[direction]]:4} at {format_wib(closed_at, with_utc=False)}: "
            f"close {context.get('close')}, RSI {_fmt(context.get('rsi'))}, "
            f"trend {'up' if context.get('trend_up') else 'down'}"
        )

    print("\nSignal starts in the window (BELI/JUAL after another decision):")
    previous: dict[str, str] = {}
    starts = 0
    for row in signals:
        before = previous.get(row.asset)
        previous[row.asset] = row.direction
        action = ACTIONS[row.direction]
        if action is Action.HOLD or before is None or before == row.direction:
            continue
        starts += 1
        print(
            f"  {format_wib(row.open_time + CANDLE, with_utc=False)} {row.asset:5} "
            f"{ACTION_LABELS[action]} close {row.context.get('close')}"
        )
    if not starts:
        print("  none")

    _print_trades(trades)
    _print_backtest(stats, days)
    return 0


def _fmt(value: object) -> str:
    return f"{value:.1f}" if isinstance(value, float) else "-"


def _print_trades(trades: list[PaperTrade]) -> None:
    print("\nPaper trades (fills at the next 4h open; costs: assumption ajaib_assumed_v1):")
    if not trades:
        print("  none")
        return
    for trade in trades:
        entry = format_wib(trade.entry_time, with_utc=False)
        if trade.status == "open":
            print(f"  {trade.asset_symbol:5} open since {entry} at {trade.entry_price}")
            continue
        exit_time = format_wib(trade.exit_time, with_utc=False) if trade.exit_time else "-"
        print(
            f"  {trade.asset_symbol:5} {entry} at {trade.entry_price} -> {exit_time} at {trade.exit_price}: "
            f"{pct(trade.ret_net)} after costs"
        )
    closed = [t.ret_net for t in trades if t.status == "closed" and t.ret_net is not None]
    summary = summarize(closed)
    if summary.n:
        compounded = 1.0
        for value in closed:
            compounded *= 1 + value
        print(
            f"  closed: {summary.n}, after costs above zero: {pct(summary.hit_rate, 0, signed=False)}, "
            f"average {pct(summary.mean)}, all trades compounded {pct(compounded - 1)}"
        )


def _print_backtest(stats: list[SignalStat], days: int) -> None:
    strategy = next(
        (
            s
            for s in stats
            if s.name == f"{RULE_NAME}.strategy" and s.scope == ALL_SCOPE and s.split == "full"
        ),
        None,
    )
    if strategy is None:
        print("\nNo saved backtest. Run: python -m app.cli signals-backtest --save")
        return
    period_days = (strategy.period_end - strategy.period_start).days
    per_window = strategy.n / period_days * days if period_days else 0.0
    assets = {s.scope for s in stats if s.name == strategy.name and s.scope != ALL_SCOPE}
    print(
        f"\nSaved backtest ({strategy.period_start:%Y-%m-%d} to {strategy.period_end:%Y-%m-%d}, run "
        f"{strategy.run_id}): {strategy.n} trades over {len(assets)} assets, about {per_window:.0f} per "
        f"{days} days; average per trade {pct(strategy.mean_net)} after costs"
    )
    total = strategy.details.get("total_return")
    hold = strategy.details.get("buy_hold_return")
    if isinstance(total, float) and isinstance(hold, float):
        print(f"  following every signal: {pct(total, 1)} per asset on average; buy and hold: {pct(hold, 1)}")


def parse_day(value: str) -> date:
    return date.fromisoformat(value)

"""CLI commands of the risk agent (M7): ``risk-evaluate``, ``risk-replay`` and ``risk-precision``.

- ``risk-evaluate``: one evaluation per open position of a portfolio at the current time, printed; nothing
  is stored and nothing is sent.
- ``risk-replay``: hourly evaluations over the stored candles of the last days with a synthetic position per
  asset (quantity 1, bought at the first replayed close), printing per WIB day how many alerts each priority
  would get (P0/P1/P2, stored only) and samples. Prices are the Binance 1h closes x the newest USDT/IDR
  quote, so the data gate is reduced to the warm-up; news, order book and Fear & Greed are unknown.
- ``risk-precision``: HIGH/CRITICAL alerts of the last days with ``outcome_4h``: how often the price fell
  another ATR within 4 hours.
"""

from __future__ import annotations

import bisect
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.core.clock import SystemClock
from app.core.config import DatabaseSettings, RiskSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.core.timefmt import WIB
from app.market.timeframes import Timeframe, last_closed_open_time
from app.models import Portfolio
from app.portfolio.prices import usdt_idr
from app.portfolio.valuation import plain
from app.repositories import risk as repo
from app.repositories.market import MarketRef, active_markets, dt_to_ms, ms_to_dt
from app.repositories.ta import levels_for, load_frame
from app.risk.checklist import CheckAnswer, RiskInputs, answer_all, answer_counts
from app.risk.levels import HysteresisState, RiskLevel, apply_overrides, level_from_answers, step_hysteresis
from app.risk.metrics import daily_log_returns, stdev
from app.risk.runner import (
    HISTORY_1D,
    HISTORY_1H,
    HISTORY_4H,
    LEVEL_PRIORITY,
    NEAR_BEARISH_ATR,
    SIGMA_RETURNS,
    evaluate,
    market_context,
    supports_idr,
)
from app.risk.scenarios import ScenarioInputs, scenarios
from app.ta import indicators
from app.ta.frame import CandleRow
from app.ta.paper import AJAIB_ASSUMED

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

Printer = Callable[[str], None]
SAMPLES = 10


async def risk_evaluate(*, portfolio: str = "utama", out: Printer = print) -> int:
    """Print the evaluation of every open position; exit 1 when the portfolio does not exist."""
    settings = load_settings(RiskSettings)
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        sessions = create_session_factory(engine)
        now = SystemClock().now()
        async with sessions() as session:
            row = await session.scalar(select(Portfolio).where(Portfolio.code == portfolio))
            if row is None:
                out(f"portfolio {portfolio} not found")
                return 1
            context = await market_context(session, now)
            held = await repo.held_positions(session, row.id)
            out(f"risk-evaluate {portfolio} at {now.astimezone(WIB):%Y-%m-%d %H:%M} WIB: {len(held)} open")
            for position in held:
                evaluation = await evaluate(
                    session,
                    row,
                    position.asset_symbol,
                    now=now,
                    full=True,
                    settings=settings,
                    context=context,
                )
                counts = evaluation.data["counts"]
                out(
                    f"{position.asset_symbol}: {evaluation.level.value} "
                    f"(computed {evaluation.computed.value}, "
                    f"stored {evaluation.previous_level.value if evaluation.previous_level else '-'}) · "
                    f"{counts['yes']} ya · {counts['no']} tidak · {counts['unknown']} tidak diketahui · "
                    f"gate {','.join(evaluation.gate.missing) or 'ok'}"
                )
                for item in evaluation.data["scenarios"]:
                    out(f"  {item['name']}: {item['price_idr']} ({item['pct_from_price']})")
        return 0
    finally:
        await engine.dispose()


@dataclass(frozen=True, slots=True)
class ReplayEvent:
    at: datetime
    asset: str
    level: RiskLevel
    previous: RiskLevel | None
    trigger: str
    priority: str  # P0, P1, P2 or "stored"
    counts: dict[str, int]
    bearish_idr: str | None


def _upto(
    rows: Sequence[CandleRow], open_times: Sequence[int], last_open: int, limit: int
) -> list[CandleRow]:
    end = bisect.bisect_right(open_times, last_open)
    return list(rows[max(0, end - limit) : end])


def _ret_24h(rows: Sequence[CandleRow]) -> float | None:
    if len(rows) < 25 or rows[-25].open_time != rows[-1].open_time - 24 * Timeframe.H1.duration_ms:
        return None
    return rows[-1].close / rows[-25].close - 1 if rows[-25].close > 0 else None


async def replay_events(
    session: AsyncSession, *, end: datetime, days: float, assets: Sequence[str] = ()
) -> list[ReplayEvent]:
    """Hourly evaluations from ``end - days`` to ``end`` over the stored candles (module docstring)."""
    wanted = {asset.upper() for asset in assets}
    markets = [
        m
        for m in await active_markets(session, "binance")
        if m.exchange_symbol.endswith("USDT") and (not wanted or m.asset in wanted)
    ]
    benchmark = [m for m in await active_markets(session, "binance") if m.exchange_symbol.endswith("USDT")]
    rate = await usdt_idr(session, None, now=end)
    k = rate.rate if rate is not None else Decimal(1)
    hours = max(1, int(days * 24))
    end_ms = last_closed_open_time(dt_to_ms(end), Timeframe.H1)
    frames: dict[str, dict[Timeframe, list[CandleRow]]] = {}
    for market in {m.asset: m for m in [*markets, *benchmark]}.values():
        frames[market.asset] = {}
        for timeframe, limit in (
            (Timeframe.H1, HISTORY_1H),
            (Timeframe.H4, HISTORY_4H),
            (Timeframe.D1, HISTORY_1D),
        ):
            span = hours * Timeframe.H1.duration_ms // timeframe.duration_ms + 1
            frame = await load_frame(
                session,
                market.market_id,
                timeframe,
                until_ms=last_closed_open_time(dt_to_ms(end), timeframe),
                limit=limit + span,
            )
            frames[market.asset][timeframe] = list(frame.rows)
    events: list[ReplayEvent] = []
    for market in markets:
        events += await _replay_market(session, market, frames, end_ms=end_ms, hours=hours, k=k)
    return sorted(events, key=lambda event: (event.at, event.asset))


async def _replay_market(
    session: AsyncSession,
    market: MarketRef,
    frames: dict[str, dict[Timeframe, list[CandleRow]]],
    *,
    end_ms: int,
    hours: int,
    k: Decimal,
) -> list[ReplayEvent]:
    own = frames[market.asset]
    times = {tf: [row.open_time for row in rows] for tf, rows in own.items()}
    state: HysteresisState | None = None
    stored_bearish: Decimal | None = None
    stored_severe: Decimal | None = None
    was_below = was_near = False
    cost: Decimal | None = None
    events: list[ReplayEvent] = []
    hour_ms = Timeframe.H1.duration_ms
    for step in range(hours, -1, -1):
        last_open = end_ms - step * hour_ms
        at = ms_to_dt(last_open + hour_ms)
        h1 = _upto(own[Timeframe.H1], times[Timeframe.H1], last_open, HISTORY_1H)
        at_ms = dt_to_ms(at)
        h4 = _upto(
            own[Timeframe.H4], times[Timeframe.H4], last_closed_open_time(at_ms, Timeframe.H4), HISTORY_4H
        )
        d1 = _upto(
            own[Timeframe.D1], times[Timeframe.D1], last_closed_open_time(at_ms, Timeframe.D1), HISTORY_1D
        )
        if len(h1) < 150 or len(h4) < 15 or h1[-1].open_time != last_open:
            continue  # warm-up or a missing candle: no evaluation (INSUFFICIENT, stored only)
        closes = [row.close for row in h1]
        price = Decimal(repr(closes[-1])) * k
        cost = cost or price
        atr_1h = indicators.atr([r.high for r in h1], [r.low for r in h1], closes, 14)[-1] or 0.0
        closes_4h = [row.close for row in h4]
        atr_4h = indicators.atr([r.high for r in h4], [r.low for r in h4], closes_4h, 14)[-1] or 0.0
        supports = supports_idr(await levels_for(session, market, at), k)
        returns = daily_log_returns([row.close for row in d1])
        sigma = stdev(returns[-SIGMA_RETURNS:]) if len(returns) >= SIGMA_RETURNS else None
        atr_idr = Decimal(repr(atr_1h)) * k
        result = scenarios(
            ScenarioInputs(
                price=price,
                atr_1h=atr_idr,
                atr_4h=Decimal(repr(atr_4h)) * k,
                sigma_daily=sigma,
                s1=None if supports["s1"] is None else Decimal(supports["s1"]),
                s2=None if supports["s2"] is None else Decimal(supports["s2"]),
                r1=None if supports["r1"] is None else Decimal(supports["r1"]),
                quantity=Decimal(1),
                cost_basis=cost,
                portfolio_cost=cost,
                depth_1pct_idr=None,
                costs=AJAIB_ASSUMED,
            )
        )
        levels = {item["name"]: item["price_idr"] for item in result.scenarios}
        bearish = None if levels["bearish"] is None else Decimal(levels["bearish"])
        severe = None if levels["severe"] is None else Decimal(levels["severe"])
        universe = {
            asset: _ret_24h(_upto(tfs[Timeframe.H1], [r.open_time for r in tfs[Timeframe.H1]], last_open, 25))
            for asset, tfs in frames.items()
        }
        kf = float(k)
        answers: list[CheckAnswer] = answer_all(
            RiskInputs(
                close_1h=[c * kf for c in closes],
                volume_1h=[r.volume for r in h1],
                taker_buy_quote_1h=[r.taker_buy_quote for r in h1],
                quote_volume_1h=[r.quote_volume for r in h1],
                atr_1h=atr_1h * kf or None,
                ewma_z_1h=None,
                close_4h=[c * kf for c in closes_4h],
                ema20_4h=[None if v is None else v * kf for v in indicators.ema(closes_4h, 20)],
                ema50_4h=[None if v is None else v * kf for v in indicators.ema(closes_4h, 50)],
                support=None if supports["s1"] is None else float(supports["s1"]),
                bearish_level=None if bearish is None else float(bearish),
                ret_24h=universe.get(market.asset),
                btc_ret_24h=universe.get("BTC"),
                universe_ret_24h=[value for value in universe.values() if value is not None],
                is_btc=market.asset == "BTC",
                fear_greed=None,
                fear_greed_prev=None,
                news_bad_24h=None,
                spread_now=None,
                spread_median_7d=None,
                depth_now=None,
                depth_median_7d=None,
                unrealized_pct=float((price / cost - 1) * 100),
                position_cost_share=1.0,
                quantity_known=True,
                price=float(price),
            )
        )
        below = stored_bearish is not None and price < stored_bearish
        computed = apply_overrides(
            level_from_answers(answers),
            below_bearish=below,
            below_severe=stored_severe is not None and price < stored_severe,
            critical_news=False,
        )
        previous = None if state is None else state.level
        state = step_hysteresis(state, computed, now=at, full_evaluation=True)
        near = bearish is not None and price > bearish and price - bearish <= NEAR_BEARISH_ATR * atr_idr
        trigger = None
        if previous is not state.level:
            trigger = "level"
        elif below and not was_below:
            trigger = "bearish_break"
        elif near and not was_near and state.level is RiskLevel.ELEVATED:
            trigger = "near_bearish"
        if trigger is not None:
            priority = "P1" if trigger == "near_bearish" else LEVEL_PRIORITY.get(state.level)
            events.append(
                ReplayEvent(
                    at=at,
                    asset=market.asset,
                    level=state.level,
                    previous=previous,
                    trigger=trigger,
                    priority="stored" if priority is None else str(priority),
                    counts=answer_counts(answers),
                    bearish_idr=None if bearish is None else plain(bearish),
                )
            )
        stored_bearish, stored_severe, was_below, was_near = bearish, severe, below, near
    return events


def replay_report(events: Sequence[ReplayEvent]) -> list[str]:
    days: dict[str, Counter[str]] = defaultdict(Counter)
    for event in events:
        days[event.at.astimezone(WIB).date().isoformat()][event.priority] += 1
    lines = ["day (WIB)   P0  P1  P2  stored"]
    for day in sorted(days):
        c = days[day]
        lines.append(f"{day}  {c['P0']:>2}  {c['P1']:>2}  {c['P2']:>2}  {c['stored']:>6}")
    lines.append(f"samples (first {SAMPLES} pushed, then stored):")
    pushed = [event for event in events if event.priority != "stored"]
    for event in [*pushed, *[e for e in events if e.priority == "stored"]][:SAMPLES]:
        before = "-" if event.previous is None else event.previous.value
        lines.append(
            f"  {event.at.astimezone(WIB):%Y-%m-%d %H:%M} {event.asset} {before} -> {event.level.value} "
            f"({event.trigger}, {event.priority}) · {event.counts['yes']} ya · {event.counts['unknown']} ? "
            f"· Bearish {event.bearish_idr or '-'}"
        )
    return lines


async def risk_replay(*, days: float = 30.0, assets: Sequence[str] = (), out: Printer = print) -> int:
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        sessions = create_session_factory(engine)
        async with sessions() as session:
            events = await replay_events(session, end=SystemClock().now(), days=days, assets=assets)
        for line in replay_report(events):
            out(line)
        return 0
    finally:
        await engine.dispose()


def precision_report(rows: Sequence[tuple[str, str, dict[str, object] | None]]) -> list[str]:
    """Rows of (asset, level, outcome_4h) -> lines with the share of alerts that fell another ATR."""
    lines = ["level     alerts  measured  fell_further"]
    for level in ("HIGH", "CRITICAL"):
        chosen = [outcome for _, row_level, outcome in rows if row_level == level]
        measured = [o for o in chosen if o is not None and o.get("fell_further") is not None]
        fell = sum(1 for o in measured if o.get("fell_further") is True)
        share = f"{fell / len(measured) * 100:.0f}%" if measured else "-"
        lines.append(f"{level:<9} {len(chosen):>6}  {len(measured):>8}  {fell:>4} ({share})")
    return lines


async def risk_precision(*, days: float = 7.0, out: Printer = print) -> int:
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        sessions = create_session_factory(engine)
        now = SystemClock().now()
        async with sessions() as session:
            alerts = await repo.alerts_since(session, since=now - timedelta(days=days), until=now)
        rows = [(a.asset_symbol, a.level, a.outcome_4h) for a in alerts if a.level in repo.PRECISION_LEVELS]
        out(
            f"risk-precision, last {days:g} days "
            f"(outcome after {load_settings(RiskSettings).precision_horizon_h} h)"
        )
        for line in precision_report(rows):
            out(line)
        return 0
    finally:
        await engine.dispose()

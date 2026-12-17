"""Reports of the 30-day paper-trading run (docs/paper-trading/BLUEPRINT.md §1, §7, §9 to §11;
IMPLEMENTATION_PLAN.md §5). Virtual money only.

Every function reads the database as it was at ``now``: hourly marks with ts <= now, fills with
fill_time <= now and decisions processed at or before now. The results are JSON-safe: rupiah, prices and
quantities as decimal strings, ratios and indicators as floats, percentages as floats in percent (keys
ending in ``_pct``), times as ISO 8601 strings. Nothing is estimated: a value that the stored rows do not
give stays None.

- ``daily_report``: market briefing (A) and paper trading (C, D) for the 07:05 WIB message.
- ``weekly_report``: metrics since T0 for the Sunday message.
- ``status_view``: the /paper reply.
- ``final_report_markdown``: the text of docs/paper-trading/PAPER_TRADING_30_DAY_FINAL_REPORT.md.

Accounts are compared at one time, ``as_of``: the newest hour that every account has marked. Liquidation
values (after exit costs) rank the accounts (§9). The briefing also carries the S6/S7 observations as stored
at ``now`` (SPEC §B.1, §B.2; CONTRACTS-S6S7 §3): verified news, Fear & Greed and Bluesky mentions from the
intel tables (app/intel/queries.py), and the day's risk report from ``paper_observations``.
"""

from __future__ import annotations

import math
import statistics
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import defer

from app.core.timefmt import WIB
from app.intel import queries as intel
from app.market.timeframes import Timeframe
from app.models import PaperAccount, PaperDecision, PaperEquity, PaperEvent, PaperFill, PaperRun
from app.models.market import candles
from app.models.observations import PaperObservation
from app.notifier.paper_templates import (
    EN_DASH,
    EXIT_HORIZONS,
    PATTERN_TEXT,
    RUN_STATUS_TEXT,
    SIMULATION_LABEL,
    account_text,
    almost_text,
    amount,
    duration,
    money,
    number,
    percent,
    reason_text,
    reasons_text,
    signed_pct,
    unit_price,
    when,
)
from app.notifier.portfolio_templates import MINUS
from app.paper import metrics, store
from app.paper.accounts import CENT, replay
from app.paper.config import CASH, EQUAL_WEIGHT, UTAMA, Criteria, RunConfig
from app.paper.engine import HOUR, INITIAL, MARK_DELAY
from app.paper.features import build_features
from app.paper.prices import MarketIds, mark_quote, market_ids
from app.repositories.market import MarketRef, fx_market

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)
ZERO = Decimal(0)
ACTIONS = ("hold", "enter", "exit", "skip")
RULES = ("X1", "X2", "N")
BRIEFING_PATTERN_TIMEFRAMES = ("1h", "4h", "1d")
MIN_PATTERN_CHECKS = 3  # of the five context checks (BLUEPRINT §7)
# Without an hourly mark holding the asset, the briefing takes the newest Binance close x USDT/IDR this old.
BRIEFING_PRICE_MAX_AGE = timedelta(hours=1)
BRIEFING_NEWS = 3  # verified news items in the daily report (SPEC §B.1)
RISK_OBSERVATION = "risk"  # paper_observations.kind of the daily risk report (CONTRACTS-S6S7 §1)
HORIZONS = (("24h", timedelta(hours=24)), ("72h", timedelta(hours=72)), ("7d", timedelta(days=7)))
RECENT_DECISIONS = 5
FINAL_REPORT_NAME = "PAPER_TRADING_30_DAY_FINAL_REPORT.md"
ALMOST_ROWS = 50  # newest "almost" decisions listed one by one in the final report; all are counted

PASS, FAIL, NOT_COMPUTED, NOT_MEASURABLE = "lulus", "gagal", "belum dihitung", "tidak terukur"
HARD, EVIDENCE, QUALITY = "wajib", "bukti", "mutu"
NOT_READY = "NOT READY"
INSUFFICIENT = "INSUFFICIENT EVIDENCE"
READY = "READY FOR LIMITED MANUAL REVIEW"
CONDITIONAL = "CONDITIONALLY READY FOR FURTHER PAPER TESTING"
UNDECIDED = "BELUM DITENTUKAN"


# --- small helpers ---------------------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    """Decimal and UUID as strings, datetimes as ISO 8601, non-finite floats as None, tuples as lists."""
    if isinstance(value, Decimal | uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return value


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _pct(part: Decimal, whole: Decimal) -> float | None:
    return None if not whole else float(part / whole * 100)


def _days(run: PaperRun) -> int:
    return max(1, math.ceil((run.t_end - run.t0) / DAY))


def _day(run: PaperRun, now: datetime) -> int:
    """Day N of the run: 1 from T0 to T0 + 24 h and so on, at most the run's length; 0 before T0."""
    if now < run.t0:
        return 0
    return min(_days(run), (now - run.t0) // DAY + 1)


async def _get_run(session: AsyncSession, run_id: uuid.UUID) -> PaperRun:
    run = await session.get(PaperRun, run_id)
    if run is None:
        raise LookupError(f"paper run {run_id} does not exist")
    return run


def _run_view(run: PaperRun, config: RunConfig, now: datetime) -> dict[str, Any]:
    return {
        "id": run.id,
        "code": run.code,
        "kind": run.kind,
        "status": run.status,
        "t0": run.t0,
        "t_end": run.t_end,
        "started_at": run.started_at,
        "closed_at": run.closed_at,
        "capital_idr": run.capital_idr,
        "assets": list(run.assets or []),
        "day": _day(run, now),
        "days": _days(run),
        "planned_days": config.days,
        "strategy": config.strategy.name,
        "costs": config.costs.get("name"),
        "config_sha256": run.config_sha256,
        "code_sha256": run.code_sha256,
    }


def _ordered(accounts: Sequence[PaperAccount], config: RunConfig) -> list[PaperAccount]:
    """utama, bh_ew5, the single-asset benchmarks in the configured order, kas, then anything else."""
    order = [UTAMA, EQUAL_WEIGHT, *(f"bh_{asset.lower()}" for asset in config.benchmark_assets), CASH]
    position = {code: index for index, code in enumerate(order)}
    return sorted(accounts, key=lambda account: (position.get(account.code, len(order)), account.code))


def _account(accounts: Iterable[PaperAccount], code: str) -> PaperAccount | None:
    return next((account for account in accounts if account.code == code), None)


def _initial(decision: PaperDecision | None) -> bool:
    return decision is not None and INITIAL in decision.reasons


# --- database reads --------------------------------------------------------------------------------------


async def _latest_mark(session: AsyncSession, account_id: uuid.UUID, at: datetime) -> PaperEquity | None:
    query = (
        select(PaperEquity)
        .where(PaperEquity.account_id == account_id, PaperEquity.ts <= at)
        .order_by(PaperEquity.ts.desc())
        .limit(1)
    )
    mark: PaperEquity | None = (await session.execute(query)).scalar_one_or_none()
    return mark


async def _common_marks(
    session: AsyncSession, accounts: Sequence[PaperAccount], now: datetime
) -> tuple[datetime | None, dict[uuid.UUID, PaperEquity]]:
    """The newest hour every marked account has reached, and each account's newest mark at or before it."""
    latest = {account.id: await _latest_mark(session, account.id, now) for account in accounts}
    times = [mark.ts for mark in latest.values() if mark is not None]
    if not times:
        return None, {}
    as_of = min(times)
    marks: dict[uuid.UUID, PaperEquity] = {}
    for account_id, mark in latest.items():
        if mark is not None and mark.ts > as_of:
            mark = await _latest_mark(session, account_id, as_of)
        if mark is not None:
            marks[account_id] = mark
    return as_of, marks


async def _series(
    session: AsyncSession, account_id: uuid.UUID, now: datetime
) -> list[tuple[datetime, Decimal, Decimal]]:
    """(hour, market value, liquidation value) of every mark up to ``now``, oldest first."""
    query = (
        select(PaperEquity.ts, PaperEquity.market_value_idr, PaperEquity.liquidation_value_idr)
        .where(PaperEquity.account_id == account_id, PaperEquity.ts <= now)
        .order_by(PaperEquity.ts)
    )
    rows = (await session.execute(query)).all()
    return [(row.ts, row.market_value_idr, row.liquidation_value_idr) for row in rows]


async def _decisions(
    session: AsyncSession,
    run_id: uuid.UUID,
    now: datetime,
    *,
    account_id: uuid.UUID | None = None,
    newest_first: bool = False,
    limit: int | None = None,
) -> list[PaperDecision]:
    """Decisions processed at or before ``now``, without their feature snapshots (never read from these)."""
    query = (
        select(PaperDecision)
        .options(defer(PaperDecision.features))
        .where(PaperDecision.run_id == run_id, PaperDecision.processed_at <= now)
    )
    if account_id is not None:
        query = query.where(PaperDecision.account_id == account_id)
    if newest_first:
        query = query.order_by(PaperDecision.decision_time.desc(), PaperDecision.asset)
    else:
        query = query.order_by(PaperDecision.decision_time, PaperDecision.asset)
    if limit is not None:
        query = query.limit(limit)
    return list((await session.execute(query)).scalars())


async def _fills(session: AsyncSession, account_id: uuid.UUID, now: datetime) -> list[PaperFill]:
    return [fill for fill in await store.fills(session, account_id) if fill.fill_time <= now]


async def _minute_count(session: AsyncSession, market_id: int, start: datetime, end: datetime) -> int:
    query = (
        select(func.count())
        .select_from(candles)
        .where(
            candles.c.market_id == market_id,
            candles.c.timeframe == Timeframe.M1.value,
            candles.c.open_time >= start,
            candles.c.open_time < end,
        )
    )
    return int((await session.execute(query)).scalar_one())


async def _price_at(
    session: AsyncSession,
    market: MarketIds | None,
    fx: MarketRef | None,
    at: datetime,
    max_age: timedelta,
) -> Decimal | None:
    """The simulation price (BUSD) of the last minute before ``at``, taken as an hourly mark takes it."""
    if market is None or fx is None:
        return None
    quote = await mark_quote(session, market, fx.market_id, at, max_age=max_age)
    return None if quote is None else quote.mid_idr


async def fear_greed(session: AsyncSession, *, now: datetime) -> dict[str, Any]:
    """Fear & Greed for the briefing (BLUEPRINT §8, §11, §13): the newest ``fear_greed_daily`` value fetched
    at or before ``now`` whose day is published by then (00:00 UTC + 1 h), with the value of 7 days earlier.
    ``{"available": False}`` without one; never a guessed value."""
    latest = await intel.fear_greed_latest(session, now=now)
    if latest is None:
        return {"available": False}
    return {
        "available": True,
        "value": latest.value,
        "classification": latest.classification,
        "day": latest.day.isoformat(),
        "value_7d": latest.value_7d,
        "source": latest.source,
    }


async def _news(session: AsyncSession, now: datetime) -> dict[str, Any] | None:
    """Verified news of the 24 hours before ``now`` (SPEC §B.1); None while the intel runner has stored no
    item in that time and fetched no source (the module is not running)."""
    since = now - DAY
    counts = await intel.news_counts(session, since=since, until=now)
    if not counts.items and not await intel.intel_alive(session, now=now):
        return None
    items = await intel.verified_news(session, since=since, until=now, limit=BRIEFING_NEWS)
    return {
        "verified_24h": counts.verified,
        "relevant_24h": counts.relevant,
        "items": [
            {
                "title": item.title,
                "impact": item.impact,
                "sources": list(item.sources),
                "first_seen_at": item.first_seen_at,
                "assets": list(item.assets),
                "verification": item.verification,
            }
            for item in items
        ],
    }


async def _community(session: AsyncSession, assets: Sequence[str], now: datetime) -> dict[str, Any] | None:
    """Bluesky mentions of the run's assets over 24 hours with the newest z-score; None without a bucket."""
    view = await intel.community_24h(session, assets=assets, now=now)
    if view is None:
        return None
    return {
        "assets": [{"asset": row.asset, "mentions_24h": row.mentions, "z": row.z} for row in view.assets],
        "since": view.since,
    }


async def _risks(session: AsyncSession, run_id: uuid.UUID, now: datetime) -> dict[str, Any] | None:
    """The risk report (CONTRACTS-S6S7 §1) of the run for the WIB date of ``now``, stored at or before
    ``now``: its ``report`` object plus ``as_of``. None without one."""
    day_start = now.astimezone(WIB).replace(hour=0, minute=0, second=0, microsecond=0)
    query = (
        select(PaperObservation.as_of, PaperObservation.data)
        .where(
            PaperObservation.run_id == run_id,
            PaperObservation.kind == RISK_OBSERVATION,
            PaperObservation.as_of >= day_start,
            PaperObservation.as_of < day_start + DAY,
            PaperObservation.as_of <= now,
            PaperObservation.created_at <= now,
        )
        .order_by(PaperObservation.as_of.desc(), PaperObservation.id.desc())
        .limit(1)
    )
    row = (await session.execute(query)).first()
    if row is None:
        return None
    body = row.data.get("report") if isinstance(row.data, Mapping) else None
    if not isinstance(body, Mapping):
        return None
    return {**body, "as_of": row.as_of}


# --- accounts --------------------------------------------------------------------------------------------


def _account_views(
    accounts: Sequence[PaperAccount], marks: Mapping[uuid.UUID, PaperEquity]
) -> list[dict[str, Any]]:
    values = {a.id: marks[a.id].liquidation_value_idr for a in accounts if a.id in marks}
    views = []
    for account in accounts:
        mark = marks.get(account.id)
        liquid = values.get(account.id)
        pnl = None if liquid is None else liquid - account.initial_cash_idr
        views.append(
            {
                "code": account.code,
                "kind": account.kind,
                "strategy": account.strategy,
                "initial_cash_idr": account.initial_cash_idr,
                "ts": None if mark is None else mark.ts,
                "cash_idr": None if mark is None else mark.cash_idr,
                "market_value_idr": None if mark is None else mark.market_value_idr,
                "liquidation_value_idr": liquid,
                "pnl_idr": pnl,
                "pnl_pct": None if pnl is None else _pct(pnl, account.initial_cash_idr),
                "rank": None if liquid is None else 1 + sum(1 for v in values.values() if v > liquid),
            }
        )
    return views


def _rank_view(views: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ranked = [view for view in views if view["rank"] is not None]
    utama = next((view for view in views if view["code"] == UTAMA), None)
    leader = min(ranked, key=lambda view: view["rank"]) if ranked else None
    return {
        "position": None if utama is None else utama["rank"],
        "of": len(ranked),
        "by": "liquidation_value",
        "leader": None if leader is None else leader["code"],
    }


def _sleeves(
    run: PaperRun, account: PaperAccount, mark: PaperEquity | None, fills: Sequence[PaperFill]
) -> list[dict[str, Any]]:
    """Cash or holding of each sleeve at the mark, in the run's asset order."""
    positions: Mapping[str, Any] = mark.positions if mark is not None else {}
    total = None if mark is None else mark.market_value_idr
    last_fill = {fill.asset: fill for fill in fills}
    assets = [asset for asset in run.assets or [] if asset in account.sleeves]
    assets += [asset for asset in account.sleeves if asset not in assets]
    rows = []
    for asset in assets:
        entry = positions.get(asset)
        entry = entry if isinstance(entry, Mapping) else {}
        cash = _dec(entry.get("cash_idr"))
        quantity = _dec(entry.get("quantity"))
        value = _dec(entry.get("value_idr"))
        liquidation = _dec(entry.get("liquidation_idr"))
        market_total = None if cash is None else cash + (value or ZERO)
        last = last_fill.get(asset)
        rows.append(
            {
                "asset": asset,
                "holding": quantity is not None and quantity > 0,
                "cash_idr": cash,
                "quantity": quantity,
                "mid_idr": _dec(entry.get("mid_idr")),
                "value_idr": value,
                "liquidation_idr": liquidation,
                "market_value_idr": market_total,
                "liquidation_value_idr": None if cash is None else cash + (liquidation or ZERO),
                "share_pct": None if market_total is None or not total else _pct(market_total, total),
                "last_fill_side": None if last is None else last.side,
                "last_fill_time": None if last is None else last.fill_time,
            }
        )
    return rows


# --- decisions and fills ---------------------------------------------------------------------------------


def _decision_view(decision: PaperDecision, config: RunConfig) -> dict[str, Any]:
    return {
        "decision_time": decision.decision_time,
        "processed_at": decision.processed_at,
        "asset": decision.asset,
        "action": decision.action,
        "reasons": list(decision.reasons),
        "late_s": decision.late_s,
        "late": decision.action != "skip" and decision.late_s > config.late_after_s,
        "initial": INITIAL in decision.reasons,
    }


def almost_rules(decision: PaperDecision) -> list[dict[str, Any]]:
    """The rules of a hold decision that had all conditions but one, or all of them while a time limit
    blocked the action (BLUEPRINT §6: "hampir keluar tetapi menahan")."""
    if decision.action != "hold":
        return []
    found = []
    for rule in RULES:
        conditions = decision.checks.get(rule)
        if not isinstance(conditions, Mapping) or len(conditions) < 2:
            continue
        failed = [str(name) for name, ok in conditions.items() if ok is not True]
        total = len(conditions)
        if not failed:
            prefix = f"{rule} blocked: "
            blocked = next((r[len(prefix) :] for r in decision.reasons if r.startswith(prefix)), None)
            found.append({"rule": rule, "met": total, "total": total, "failed": [], "blocked": blocked})
        elif len(failed) == 1:
            found.append({"rule": rule, "met": total - 1, "total": total, "failed": failed, "blocked": None})
    return found


def _almost(decisions: Iterable[PaperDecision]) -> list[dict[str, Any]]:
    items = []
    for decision in decisions:
        rules = almost_rules(decision)
        if rules:
            items.append(
                {
                    "decision_time": decision.decision_time,
                    "asset": decision.asset,
                    "action": decision.action,
                    "reasons": list(decision.reasons),
                    "rules": rules,
                }
            )
    return items


def _decision_summary(decisions: Sequence[PaperDecision], config: RunConfig) -> dict[str, Any]:
    counts = Counter(decision.action for decision in decisions)
    skips = Counter(d.reasons[0] if d.reasons else "unknown" for d in decisions if d.action == "skip")
    return {
        "total": len(decisions),
        "counts": {action: counts.get(action, 0) for action in ACTIONS},
        "waiting": sum(1 for d in decisions if d.action == "hold" and d.reasons[:1] == ["wait"]),
        "late": sum(1 for d in decisions if d.action != "skip" and d.late_s > config.late_after_s),
        "skips": dict(skips),
        "trades": [_decision_view(d, config) for d in decisions if d.action in ("enter", "exit")],
        "almost": _almost(decisions),
    }


def _fill_rows(
    fills: Sequence[PaperFill],
    decisions: Mapping[uuid.UUID, PaperDecision],
    codes: Mapping[uuid.UUID, str],
) -> list[dict[str, Any]]:
    """Fills in time order with their decision's reasons and, for a sale, the round trip's P/L."""
    entries: dict[tuple[uuid.UUID, str], PaperFill] = {}
    rows = []
    for fill in fills:
        decision = decisions.get(fill.decision_id)
        row: dict[str, Any] = {
            "account": codes.get(fill.account_id),
            "fill_time": fill.fill_time,
            "asset": fill.asset,
            "side": fill.side,
            "decision_time": None if decision is None else decision.decision_time,
            "late_s": None if decision is None else decision.late_s,
            "reasons": [] if decision is None else list(decision.reasons),
            "initial": _initial(decision),
            "price_usdt": fill.price_usdt,
            "usdt_idr": fill.usdt_idr,
            "mid_price_idr": fill.mid_price_idr,
            "fill_price_idr": fill.fill_price_idr,
            "idx_price_idr": fill.idx_price_idr,
            "quantity": fill.quantity,
            "gross_idr": fill.gross_idr,
            "fee_idr": fill.fee_idr,
            "tax_idr": fill.tax_idr,
            "slippage_idr": fill.slippage_idr,
            "costs_idr": fill.fee_idr + fill.tax_idr + fill.slippage_idr,
            "cash_idr": fill.cash_idr,
            "cash_after_idr": fill.cash_after_idr,
        }
        key = (fill.account_id, fill.asset)
        if fill.side == "buy":
            entries[key] = fill
        elif (entry := entries.pop(key, None)) is not None:
            pnl = fill.cash_idr - entry.cash_idr
            row |= {"entry_cash_idr": entry.cash_idr, "pnl_idr": pnl, "pnl_pct": _pct(pnl, entry.cash_idr)}
        rows.append(row)
    return rows


def _costs(fills: Sequence[PaperFill]) -> dict[str, Any]:
    fee = sum((fill.fee_idr for fill in fills), ZERO)
    tax = sum((fill.tax_idr for fill in fills), ZERO)
    slippage = sum((fill.slippage_idr for fill in fills), ZERO)
    total = fee + tax + slippage
    return {"fills": len(fills), "fee_idr": fee, "tax_idr": tax, "slippage_idr": slippage, "total_idr": total}


def _record(fill: PaperFill, decision: PaperDecision | None) -> metrics.FillRecord:
    """A fill for app.paper.metrics. 1R of an entry is the position at the mid price times the decision's
    risk_fraction (distance from the 4h close to swing low - 0.5 x ATR, BLUEPRINT §6); the initial
    allocation has none."""
    risk = None
    if fill.side == "buy" and decision is not None:
        fraction = decision.checks.get("risk_fraction")
        if isinstance(fraction, int | float) and not isinstance(fraction, bool) and math.isfinite(fraction):
            value = (fill.quantity * fill.mid_price_idr * Decimal(str(fraction))).quantize(CENT)
            risk = value if value > 0 else None
    return metrics.FillRecord(
        asset=fill.asset,
        side=fill.side,
        time=fill.fill_time,
        quantity=fill.quantity,
        cash_idr=fill.cash_idr,
        risk_idr=risk,
    )


def _round_trips(
    fills: Sequence[PaperFill], decisions: Mapping[uuid.UUID, PaperDecision]
) -> tuple[dict[str, Any], list[metrics.RoundTrip], list[metrics.FillRecord]]:
    try:
        closed, open_legs = metrics.round_trips([_record(f, decisions.get(f.decision_id)) for f in fills])
    except ValueError as error:
        return {"error": str(error)}, [], []
    stats = metrics.trade_stats(closed)
    trips = [
        {
            "asset": trip.asset,
            "entry_time": trip.entry_time,
            "exit_time": trip.exit_time,
            "cost_idr": trip.cost_idr,
            "proceeds_idr": trip.proceeds_idr,
            "pnl_idr": trip.pnl_idr,
            "pnl_pct": trip.pnl_pct * 100,
            "r_multiple": trip.r_multiple,
        }
        for trip in closed
    ]
    view = {
        "count": stats.count,
        "wins": stats.wins,
        "losses": stats.losses,
        "win_rate_pct": None if stats.win_rate is None else stats.win_rate * 100,
        "wilson_lo_pct": None if stats.wilson_lo is None else stats.wilson_lo * 100,
        "wilson_hi_pct": None if stats.wilson_hi is None else stats.wilson_hi * 100,
        "avg_win_idr": stats.avg_win_idr,
        "avg_loss_idr": stats.avg_loss_idr,
        "profit_factor": stats.profit_factor,
        "total_pnl_idr": stats.total_pnl_idr,
        "avg_r": stats.avg_r_multiple,
        "r_count": stats.r_count,
        "open_legs": len(open_legs),
        "trips": trips,
    }
    return view, closed, open_legs


# --- series metrics --------------------------------------------------------------------------------------


def _drawdown(points: Sequence[tuple[datetime, Decimal]]) -> dict[str, Any] | None:
    values = [value for _, value in points]
    if not values or min(values) <= 0:
        return None
    drawdown = metrics.max_drawdown(values)
    return {
        "max_pct": drawdown.max_drawdown * 100,
        "peak_ts": points[drawdown.peak_index][0],
        "trough_ts": points[drawdown.trough_index][0],
        "peak_idr": values[drawdown.peak_index],
        "trough_idr": values[drawdown.trough_index],
        "recovered": drawdown.recovered,
    }


def _series_metrics(series: Sequence[tuple[datetime, Decimal, Decimal]], config: RunConfig) -> dict[str, Any]:
    """Drawdowns of the hourly market and liquidation values; Sharpe of the daily liquidation values at
    00:00 UTC (§9), with its bootstrap interval only when metrics.sharpe gives a value."""
    market = [(ts, value) for ts, value, _ in series]
    liquid = [(ts, value) for ts, _, value in series]
    try:
        returns = metrics.daily_returns(metrics.daily_values(liquid))
        missing = len(metrics.missing_days(liquid))
    except ValueError:
        returns, missing = [], 0
    periods = config.sharpe_periods_per_year
    sharpe = metrics.sharpe(returns, periods_per_year=periods)
    interval = metrics.sharpe_interval(returns, periods_per_year=periods) if sharpe is not None else None
    return {
        "marks": len(series),
        "drawdown_market": _drawdown(market),
        "drawdown_liquidation": _drawdown(liquid),
        "daily_returns": len(returns),
        "missing_midnights": missing,
        "sharpe": sharpe,
        "sharpe_interval": None if interval is None else list(interval),
    }


def _missing_marks(run: PaperRun, series: Sequence[tuple[datetime, Decimal, Decimal]], now: datetime) -> int:
    """Hourly marks due by ``now`` (T0, T0 + 1 h and so on, each 2 minutes after its hour) but not stored."""
    latest = min(now - MARK_DELAY, run.t_end)
    if latest < run.t0:
        return 0
    expected = int((latest - run.t0) // HOUR) + 1
    last_due = run.t0 + (expected - 1) * HOUR
    return max(0, expected - sum(1 for ts, _, _ in series if ts <= last_due))


def _coverage(
    run: PaperRun, config: RunConfig, decisions: Sequence[PaperDecision], now: datetime
) -> dict[str, Any]:
    """Decisions of the strategy account per schedule point (T0, then every 4h close before the end).

    A point is due once ``late_after_s`` has passed. Due points are on time (hold, enter or exit within
    ``late_after_s``), late, skipped or missing; coverage = on time / due (§9). ``longest_streak`` is the
    most consecutive due points of one asset that were not on time.
    """
    step = timedelta(milliseconds=Timeframe(config.decision_timeframe).duration_ms)
    grace = timedelta(seconds=config.late_after_s)
    by_key = {(decision.asset, decision.decision_time): decision for decision in decisions}
    outcomes: Counter[str] = Counter()
    skips: Counter[str] = Counter()
    scheduled = longest = 0
    for asset in run.assets or []:
        streak = 0
        moment = run.t0
        while moment < run.t_end:
            scheduled += 1
            if moment + grace > now:
                if moment <= now:
                    outcomes["pending"] += 1
                moment += step
                continue
            decision = by_key.get((asset, moment))
            if decision is None:
                outcome = "missing"
            elif decision.action == "skip":
                outcome = "skipped"
                skips[decision.reasons[0] if decision.reasons else "unknown"] += 1
            elif decision.late_s > config.late_after_s:
                outcome = "late"
            else:
                outcome = "on_time"
            outcomes[outcome] += 1
            streak = 0 if outcome == "on_time" else streak + 1
            longest = max(longest, streak)
            moment += step
    due = sum(outcomes[key] for key in ("on_time", "late", "skipped", "missing"))
    return {
        "scheduled": scheduled,
        "due": due,
        "pending": outcomes["pending"],
        "on_time": outcomes["on_time"],
        "late": outcomes["late"],
        "skipped": outcomes["skipped"],
        "missing": outcomes["missing"],
        "pct": None if not due else outcomes["on_time"] / due * 100,
        "skip_reasons": dict(skips),
        "longest_streak": longest,
        "step_hours": step / HOUR,
        "max_late_s": max((decision.late_s for decision in decisions), default=None),
    }


# --- market briefing -------------------------------------------------------------------------------------


def _marked_prices(marks: Iterable[PaperEquity]) -> dict[str, dict[str, Any]]:
    """The newest simulation price per asset found in the hourly marks."""
    found: dict[str, dict[str, Any]] = {}
    for mark in marks:
        for asset, entry in (mark.positions or {}).items():
            if not isinstance(entry, Mapping) or entry.get("mid_idr") is None:
                continue
            current = found.get(asset)
            if current is not None and str(current["minute"]) >= str(entry.get("minute") or ""):
                continue
            found[asset] = {
                "price_idr": Decimal(str(entry["mid_idr"])),
                "price_usdt": _dec(entry.get("price_usdt")),
                "usdt_idr": _dec(entry.get("usdt_idr")),
                "idx_idr": _dec(entry.get("idx_idr")),
                "minute": entry.get("minute"),
                "source": "hourly_mark",
            }
    return found


def _briefing_row(asset: str, snapshot: Mapping[str, Any], quote: Mapping[str, Any] | None) -> dict[str, Any]:
    frames: Mapping[str, Any] = snapshot.get("timeframes") or {}
    day, four = frames.get("1d") or {}, frames.get("4h") or {}
    patterns = [
        {"timeframe": timeframe, **{key: hit.get(key) for key in ("name", "direction", "passed", "checks")}}
        for timeframe in BRIEFING_PATTERN_TIMEFRAMES
        for hit in (snapshot.get("patterns") or {}).get(timeframe) or []
        if int(hit.get("passed") or 0) >= MIN_PATTERN_CHECKS
    ]
    mtf: Mapping[str, Any] = snapshot.get("mtf") or {}
    changes: Mapping[str, Any] = snapshot.get("changes") or {}
    price = quote or {}
    return {
        "asset": asset,
        "available": True,
        "price_idr": price.get("price_idr"),
        "price_usdt": price.get("price_usdt"),
        "usdt_idr": price.get("usdt_idr"),
        "idx_idr": price.get("idx_idr"),
        "price_minute": price.get("minute"),
        "price_source": price.get("source"),
        "change_24h_pct": changes.get("24h"),
        "change_7d_pct": changes.get("7d"),
        "trends": mtf.get("trends") or {},
        "mtf_note": mtf.get("note"),
        "rsi14_1d": day.get("rsi14"),
        "atr14_pct_4h": four.get("atr14_pct"),
        "structure_4h": four.get("structure"),
        "patterns": patterns,
        "data_cutoff": snapshot.get("data_cutoff"),
        "missing": snapshot.get("missing") or [],
    }


async def _briefing(
    session: AsyncSession, run: PaperRun, config: RunConfig, marks: Iterable[PaperEquity], now: datetime
) -> dict[str, Any]:
    """Part A of the daily report for the run's assets, from candles closed at or before ``now``. Changes
    over 24 hours and 7 days are those of the Binance USDT closes (features.py)."""
    assets = list(run.assets or [])
    ids = await market_ids(session, assets)
    fx = await fx_market(session)
    marked = _marked_prices(marks)
    rows = []
    for asset in assets:
        market = ids.get(asset)
        if market is None:
            rows.append({"asset": asset, "available": False})
            continue
        features = await build_features(session, market.usdt, asset, now, config.strategy, entry_time=None)
        quote = marked.get(asset)
        if quote is None and fx is not None:
            latest = await mark_quote(session, market, fx.market_id, now, max_age=BRIEFING_PRICE_MAX_AGE)
            if latest is not None:
                quote = {
                    "price_idr": latest.mid_idr,
                    "price_usdt": latest.price_usdt,
                    "usdt_idr": latest.usdt_idr,
                    "idx_idr": latest.idx_idr,
                    "minute": latest.minute,
                    "source": "binance_close",
                }
        rows.append(_briefing_row(asset, features.as_json(), quote))
    return {
        "assets": rows,
        "fear_greed": await fear_greed(session, now=now),
        "news": await _news(session, now),
        "community": await _community(session, assets, now),
        "risks": await _risks(session, run.id, now),
    }


# --- daily report and /paper -----------------------------------------------------------------------------


async def daily_report(session: AsyncSession, run_id: uuid.UUID, *, now: datetime) -> dict[str, Any]:
    """The 07:05 WIB report (BLUEPRINT §11): market briefing (A), then every account's value, the strategy
    account's allocation, its decisions and trades of the 24 hours before ``now`` and its rank (C, D)."""
    run = await _get_run(session, run_id)
    config = RunConfig.from_dict(run.config)
    accounts = _ordered(await store.accounts(session, run.id), config)
    as_of, marks = await _common_marks(session, accounts, now)
    views = _account_views(accounts, marks)
    utama = _account(accounts, UTAMA)
    since = now - DAY
    decisions = await _decisions(session, run.id, now, account_id=utama.id) if utama else []
    by_id = {decision.id: decision for decision in decisions}
    utama_fills = await _fills(session, utama.id, now) if utama else []
    codes = {account.id: account.code for account in accounts}
    trades = [row for row in _fill_rows(utama_fills, by_id, codes) if row["fill_time"] > since]
    recent_fills = [f for f in await store.run_fills(session, run.id) if since < f.fill_time <= now]
    sleeves = [] if utama is None else _sleeves(run, utama, marks.get(utama.id), utama_fills)
    data = {
        "report": "daily",
        "generated_at": now,
        "period": {"since": since, "until": now},
        "run": _run_view(run, config, now),
        "as_of": as_of,
        "market": await _briefing(session, run, config, marks.values(), now),
        "accounts": views,
        "rank": _rank_view(views),
        "utama": None if utama is None else {"code": UTAMA, "sleeves": sleeves},
        "decisions": _decision_summary([d for d in decisions if d.decision_time >= since], config),
        "trades": trades,
        "benchmark_fills": sum(1 for f in recent_fills if utama is None or f.account_id != utama.id),
    }
    result: dict[str, Any] = _jsonable(data)
    return result


async def status_view(session: AsyncSession, *, now: datetime) -> dict[str, Any]:
    """The /paper reply: the active forward run, or the latest one, with every account's value, the
    strategy account's sleeves and its last decisions. ``{"run": None}`` before any run exists. Read only."""
    run = await store.active_run(session) or await store.latest_run(session)
    if run is None:
        return {"run": None, "generated_at": now.isoformat()}
    config = RunConfig.from_dict(run.config)
    accounts = _ordered(await store.accounts(session, run.id), config)
    as_of, marks = await _common_marks(session, accounts, now)
    views = _account_views(accounts, marks)
    utama = _account(accounts, UTAMA)
    recent: list[PaperDecision] = []
    sleeves: list[dict[str, Any]] = []
    if utama is not None:
        recent = await _decisions(
            session, run.id, now, account_id=utama.id, newest_first=True, limit=RECENT_DECISIONS
        )
        sleeves = _sleeves(run, utama, marks.get(utama.id), await _fills(session, utama.id, now))
    data = {
        "generated_at": now,
        "run": _run_view(run, config, now),
        "as_of": as_of,
        "accounts": views,
        "rank": _rank_view(views),
        "utama": None if utama is None else {"code": UTAMA, "sleeves": sleeves},
        "recent_decisions": [_decision_view(decision, config) for decision in recent],
    }
    result: dict[str, Any] = _jsonable(data)
    return result


# --- weekly report ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Loaded:
    """Everything the weekly and final reports read, as of ``now``."""

    run: PaperRun
    config: RunConfig
    accounts: list[PaperAccount]
    as_of: datetime | None
    marks: dict[uuid.UUID, PaperEquity]
    decisions: list[PaperDecision]  # all accounts
    fills: dict[uuid.UUID, list[PaperFill]]
    series: dict[uuid.UUID, list[tuple[datetime, Decimal, Decimal]]]
    events: list[PaperEvent]

    @property
    def by_id(self) -> dict[uuid.UUID, PaperDecision]:
        return {decision.id: decision for decision in self.decisions}

    @property
    def codes(self) -> dict[uuid.UUID, str]:
        return {account.id: account.code for account in self.accounts}

    def account(self, code: str) -> PaperAccount | None:
        return _account(self.accounts, code)

    def decisions_of(self, account: PaperAccount | None) -> list[PaperDecision]:
        return [] if account is None else [d for d in self.decisions if d.account_id == account.id]

    def fills_of(self, account: PaperAccount | None) -> list[PaperFill]:
        return [] if account is None else self.fills[account.id]


async def _load(session: AsyncSession, run_id: uuid.UUID, now: datetime) -> _Loaded:
    run = await _get_run(session, run_id)
    config = RunConfig.from_dict(run.config)
    accounts = _ordered(await store.accounts(session, run.id), config)
    as_of, marks = await _common_marks(session, accounts, now)
    return _Loaded(
        run=run,
        config=config,
        accounts=accounts,
        as_of=as_of,
        marks=marks,
        decisions=await _decisions(session, run.id, now),
        fills={account.id: await _fills(session, account.id, now) for account in accounts},
        series={account.id: await _series(session, account.id, now) for account in accounts},
        events=[event for event in await store.events(session, run.id) if event.at <= now],
    )


async def _exits(session: AsyncSession, loaded: _Loaded, now: datetime) -> list[dict[str, Any]]:
    """Each exit of the strategy account with the price change after it (§9 "keluar vs tetap memegang").

    Prices are simulation prices before costs, at +24 h, +72 h, +7 days and at the end of the test; a
    horizon after ``now`` or after the end stays None.
    """
    run, by_id = loaded.run, loaded.by_id
    sells = [fill for fill in loaded.fills_of(loaded.account(UTAMA)) if fill.side == "sell"]
    if not sells:
        return []
    ids = await market_ids(session, sorted({fill.asset for fill in sells}))
    fx = await fx_market(session)
    max_age = timedelta(seconds=loaded.config.mark_max_age_s)
    limit = min(now, run.t_end)
    rows = []
    for fill in sells:
        market = ids.get(fill.asset)
        prices: dict[str, Decimal | None] = {}
        for label, delta in HORIZONS:
            target = fill.fill_time + delta
            prices[label] = await _price_at(session, market, fx, target, max_age) if target <= limit else None
        prices["end"] = await _price_at(session, market, fx, run.t_end, max_age) if now >= run.t_end else None
        later = {key: None if value is None else float(value) for key, value in prices.items()}
        changes = metrics.exit_vs_hold(float(fill.mid_price_idr), later)
        decision = by_id.get(fill.decision_id)
        rows.append(
            {
                "asset": fill.asset,
                "exit_time": fill.fill_time,
                "exit_price_idr": fill.mid_price_idr,
                "reasons": [] if decision is None else list(decision.reasons),
                "prices_idr": prices,
                "changes_pct": {
                    key: None if value is None else value * 100 for key, value in changes.items()
                },
            }
        )
    return rows


async def _candle_completeness(session: AsyncSession, run: PaperRun, now: datetime) -> list[dict[str, Any]]:
    """Share of the minutes from T0 to now (or the end) with a stored 1m candle, per asset and USDTIDR."""
    end = min(run.t_end, (now - MARK_DELAY).replace(second=0, microsecond=0))
    expected = int((end - run.t0) // MINUTE) if end > run.t0 else 0
    ids = await market_ids(session, list(run.assets or []))
    markets = [(asset, market.usdt) for asset, market in ids.items()]
    fx = await fx_market(session)
    if fx is not None:
        markets.append((fx.exchange_symbol, fx.market_id))
    rows = []
    for name, market_id in markets:
        count = await _minute_count(session, market_id, run.t0, end) if expected else 0
        pct = None if not expected else count / expected * 100
        rows.append({"market": name, "count": count, "expected": expected, "pct": pct})
    return rows


async def _idx_spreads(session: AsyncSession, loaded: _Loaded, now: datetime) -> list[dict[str, Any]]:
    """IDX (Indodax) against BUSD per asset, IDX / BUSD - 1, from the hourly marks of bh_ew5 (it holds every
    asset all the time)."""
    bench = loaded.account(EQUAL_WEIGHT)
    if bench is None:
        return []
    query = select(PaperEquity.positions).where(PaperEquity.account_id == bench.id, PaperEquity.ts <= now)
    spreads: dict[str, list[float]] = {}
    for positions in (await session.execute(query)).scalars():
        for asset, entry in (positions or {}).items():
            if not isinstance(entry, Mapping):
                continue
            mid, idx = _dec(entry.get("mid_idr")), _dec(entry.get("idx_idr"))
            if mid and idx:
                spreads.setdefault(asset, []).append(float((idx / mid - 1) * 100))
    rows = []
    for asset in loaded.run.assets or []:
        values = spreads.get(asset, [])
        rows.append(
            {
                "asset": asset,
                "samples": len(values),
                "median_pct": statistics.median(values) if values else None,
                "max_abs_pct": max((abs(value) for value in values), default=None),
            }
        )
    return rows


def _accounting(loaded: _Loaded) -> dict[str, Any]:
    """Every sleeve's fills replayed up to the account's last mark and compared with that mark (§12, H1)."""
    checked = 0
    problems: list[dict[str, Any]] = []

    def problem(account: PaperAccount, asset: str | None, text: str) -> None:
        problems.append({"account": account.code, "asset": asset, "problem": text})

    for account in loaded.accounts:
        mark = loaded.marks.get(account.id)
        if mark is None:
            continue
        positions: Mapping[str, Any] = mark.positions or {}
        if not account.sleeves:
            checked += 1
            cash = account.initial_cash_idr
            if not mark.cash_idr == mark.market_value_idr == mark.liquidation_value_idr == cash:
                problem(account, None, "value_differs_from_cash")
            continue
        cash_total = value_total = liquid_total = ZERO
        for asset in account.sleeves:
            checked += 1
            rows = [f for f in loaded.fills[account.id] if f.asset == asset and f.fill_time < mark.ts]
            try:
                fills = [store.as_fill(row) for row in rows]
                sleeve = replay(asset, store.sleeve_cash(account, asset), fills)
            except ValueError as error:
                problem(account, asset, f"replay: {error}")
                continue
            entry = positions.get(asset)
            entry = entry if isinstance(entry, Mapping) else {}
            if (_dec(entry.get("cash_idr")), _dec(entry.get("quantity"))) != (
                sleeve.cash_idr,
                sleeve.quantity,
            ):
                problem(account, asset, "sleeve_differs_from_replay")
            cash_total += sleeve.cash_idr
            value_total += _dec(entry.get("value_idr")) or ZERO
            liquid_total += _dec(entry.get("liquidation_idr")) or ZERO
        totals = (cash_total, cash_total + value_total, cash_total + liquid_total)
        if (mark.cash_idr, mark.market_value_idr, mark.liquidation_value_idr) != totals:
            problem(account, None, "totals_differ_from_sleeves")
    return {"as_of": loaded.as_of, "checked": checked, "problems": problems}


def _look_ahead(loaded: _Loaded) -> dict[str, Any]:
    """Database facts for H3: data cut-offs after the decision time, fills not after the processing."""
    by_id = loaded.by_id
    early = 0
    for fills in loaded.fills.values():
        for fill in fills:
            decision = by_id.get(fill.decision_id)
            if decision is not None and fill.fill_time <= decision.processed_at:
                early += 1
    cutoffs = sum(
        1 for d in loaded.decisions if d.data_cutoff is not None and d.data_cutoff > d.decision_time
    )
    return {
        "decisions": len(loaded.decisions),
        "cutoff_after_decision": cutoffs,
        "fills_not_after_processing": early,
    }


def _sleeve_comparison(loaded: _Loaded) -> list[dict[str, Any]]:
    """Each sleeve of utama against the same sleeve of bh_ew5 (§9 "per aset"): the decision value."""
    run = loaded.run
    rows: dict[str, dict[str, dict[str, Any]]] = {}
    for code in (UTAMA, EQUAL_WEIGHT):
        account = loaded.account(code)
        if account is not None:
            rows[code] = {s["asset"]: s for s in _sleeves(run, account, loaded.marks.get(account.id), [])}
    by_id = loaded.by_id
    strategy = Counter(
        f.asset for f in loaded.fills_of(loaded.account(UTAMA)) if not _initial(by_id.get(f.decision_id))
    )
    result = []
    for asset in run.assets or []:
        own = rows.get(UTAMA, {}).get(asset) or {}
        other = rows.get(EQUAL_WEIGHT, {}).get(asset) or {}
        mine, theirs = own.get("liquidation_value_idr"), other.get("liquidation_value_idr")
        result.append(
            {
                "asset": asset,
                "utama_idr": mine,
                "benchmark_idr": theirs,
                "difference_idr": None if mine is None or theirs is None else mine - theirs,
                "utama_market_idr": own.get("market_value_idr"),
                "benchmark_market_idr": other.get("market_value_idr"),
                "utama_holding": own.get("holding"),
                "strategy_fills": strategy.get(asset, 0),
            }
        )
    return result


async def _summary(session: AsyncSession, loaded: _Loaded, now: datetime) -> dict[str, Any]:
    run, config = loaded.run, loaded.config
    utama = loaded.account(UTAMA)
    by_id = loaded.by_id
    views = _account_views(loaded.accounts, loaded.marks)
    for view, account in zip(views, loaded.accounts, strict=True):
        view |= _series_metrics(loaded.series[account.id], config)
        view["costs"] = _costs(loaded.fills[account.id])
        view["missing_marks"] = _missing_marks(run, loaded.series[account.id], now)
    utama_fills = loaded.fills_of(utama)
    trips, closed, open_legs = _round_trips(utama_fills, by_id)
    strategy_fills = [fill for fill in utama_fills if not _initial(by_id.get(fill.decision_id))]
    per_sleeve = Counter(fill.asset for fill in strategy_fills)
    strategy_costs = _costs(strategy_fills)
    decisions = loaded.decisions_of(utama)
    summary = _decision_summary(decisions, config)
    reasons = Counter(d.reasons[0] if d.reasons else "unknown" for d in decisions if not _initial(d))
    utama_series = [] if utama is None else loaded.series[utama.id]
    events = Counter(event.kind for event in loaded.events)
    return {
        "generated_at": now,
        "run": _run_view(run, config, now),
        "as_of": loaded.as_of,
        "accounts": views,
        "rank": _rank_view(views),
        "round_trips": trips,
        "costs": {
            "all": _costs([fill for fills in loaded.fills.values() for fill in fills]),
            "utama_strategy": {
                **strategy_costs,
                "pct_of_capital": _pct(strategy_costs["total_idr"], run.capital_idr),
                "fills_per_sleeve": dict(per_sleeve),
                "max_fills_per_sleeve": max(per_sleeve.values(), default=0),
            },
        },
        "sleeves": _sleeve_comparison(loaded),
        "exits": await _exits(session, loaded, now),
        "whipsaws": metrics.whipsaws(closed, open_legs),
        "coverage": _coverage(run, config, decisions, now),
        "decisions": {
            "total": summary["total"],
            "counts": summary["counts"],
            "waiting": summary["waiting"],
            "late": summary["late"],
            "skips": summary["skips"],
            "reasons": dict(reasons),
            "almost_count": len(summary["almost"]),
        },
        "data_quality": {
            "candles_1m": await _candle_completeness(session, run, now),
            "idx_vs_busd": await _idx_spreads(session, loaded, now),
            "missing_marks": {view["code"]: view["missing_marks"] for view in views},
            "missing_midnights": len(metrics.missing_days([(ts, value) for ts, _, value in utama_series])),
            "incidents": events.get("incident", 0),
            "fill_cancelled": events.get("fill_cancelled", 0),
            "data_missing_skips": summary["skips"].get("data_missing", 0),
        },
        "accounting": _accounting(loaded),
        "look_ahead": _look_ahead(loaded),
    }


async def weekly_report(session: AsyncSession, run_id: uuid.UUID, *, now: datetime) -> dict[str, Any]:
    """The Sunday 19:00 WIB report (BLUEPRINT §9, §11), all since T0: per account total return, net P/L,
    maximum drawdown and Sharpe; the strategy account's round trips, costs, decision value per asset, exits
    against holding, whipsaws, decision coverage and data quality."""
    loaded = await _load(session, run_id, now)
    data = {"report": "weekly", **await _summary(session, loaded, now)}
    result: dict[str, Any] = _jsonable(data)
    return result


# --- readiness (BLUEPRINT §10) ---------------------------------------------------------------------------


def _gate_texts(criteria: Criteria, days: int) -> dict[str, tuple[str, str, str]]:
    """Gate code: (group, title, criterion), with the thresholds frozen in the run configuration."""
    c = criteria
    return {
        "H1": (
            HARD,
            "Akuntansi",
            "replay semua fill menghasilkan kas, kuantitas, dan nilai yang sama persis; property test lulus",
        ),
        "H2": (
            HARD,
            "Keputusan bisa diulang",
            "100% keputusan, termasuk HOLD, dihitung ulang dari data tersimpan dengan aksi dan hash input "
            "yang sama",
        ),
        "H3": (
            HARD,
            "Tanpa look-ahead",
            "semua data_cutoff ≤ waktu keputusan, dan semua fill sesudah keputusan; uji pemotongan data "
            "lulus",
        ),
        "H4": (
            HARD,
            "Data",
            f"candle 1m untuk aset dan USDTIDR lengkap ≥ {number(c.min_candle_completeness_pct, 1)}% menit; "
            "tidak ada keputusan dari data basi",
        ),
        "H5": (
            HARD,
            "Konsisten setelah restart",
            "semua uji pemulihan lulus tanpa transaksi hilang atau ganda",
        ),
        "H6": (
            HARD,
            "Telegram",
            f"0 pesan ganda; laporan harian terkirim ≥ {c.min_daily_reports} dari {days} hari, dan sisanya "
            "tercatat sebagai insiden",
        ),
        "H7": (HARD, "Keamanan", "tidak ada API key exchange atau endpoint order; pemindaian rahasia bersih"),
        "E1": (EVIDENCE, "Periode penuh", f"periode penuh {days} hari"),
        "E2": (
            EVIDENCE,
            "Cakupan keputusan",
            f"cakupan keputusan ≥ {number(c.min_decision_coverage_pct, 1)}%",
        ),
        "E3": (
            EVIDENCE,
            "Gangguan",
            f"tidak ada gangguan tunggal lebih dari {number(c.max_single_outage_hours, 0)} jam",
        ),
        "Q1": (
            QUALITY,
            "Risiko",
            f"drawdown utama ≤ drawdown bh_ew5 + {number(c.max_drawdown_excess_pp, 1)} poin persen",
        ),
        "Q2": (
            QUALITY,
            "Biaya",
            f"biaya transaksi strategi (di luar pembelian awal dan nilai likuidasi akhir) ≤ "
            f"{number(c.max_strategy_cost_pct, 1)}% modal; tidak ada kantong dengan lebih dari "
            f"{c.max_trades_per_sleeve} transaksi",
        ),
        "Q3": (
            QUALITY,
            "Analisis teknikal",
            f"indikator dan pola lulus uji acuan; {c.technical_sample_decisions} keputusan acak diperiksa "
            "ulang dari data mentah dan sesuai aturan",
        ),
        "Q4": (
            QUALITY,
            "Berita",
            f"presisi label dampak ≥ {number(c.min_news_precision_pct, 0)}% pada set berlabel Anda",
        ),
        "Q5": (
            QUALITY,
            "Alert penting",
            "presisi dan jumlah per hari terukur; 0 alert ganda untuk satu pergerakan",
        ),
        "Q6": (QUALITY, "Tinjauan pengguna", "Anda meninjau contoh laporan dan keputusan, lalu setuju"),
    }


def _measured(summary: Mapping[str, Any], criteria: Criteria) -> dict[str, tuple[str | None, str | None]]:
    """Gate code: (value from the database, result it decides). The result is None when the database alone
    cannot decide; for H1, H3 and H4 the database can only show a failure."""
    run, coverage = summary["run"], summary["coverage"]
    accounting, look = summary["accounting"], summary["look_ahead"]
    accounts = {account["code"]: account for account in summary["accounts"]}
    found: dict[str, tuple[str | None, str | None]] = {}

    problems = len(accounting["problems"])
    found["H1"] = (
        f"replay vs nilai per jam terakhir: {accounting['checked'] - problems} dari {accounting['checked']} "
        "kantong cocok",
        FAIL if problems else None,
    )
    found["H2"] = (f"keputusan tersimpan: {look['decisions']}", None)
    early = look["cutoff_after_decision"] + look["fills_not_after_processing"]
    found["H3"] = (
        f"data_cutoff sesudah waktu keputusan: {look['cutoff_after_decision']}; fill tidak sesudah keputusan "
        f"diproses: {look['fills_not_after_processing']}",
        FAIL if early else None,
    )
    shares = [row for row in summary["data_quality"]["candles_1m"] if row["pct"] is not None]
    if shares:
        lowest = min(row["pct"] for row in shares)
        text = ", ".join(f"{row['market']} {percent(row['pct'], 2)}" for row in shares)
        found["H4"] = (
            f"candle 1m lengkap: {text}",
            FAIL if lowest < criteria.min_candle_completeness_pct else None,
        )

    length = (datetime.fromisoformat(run["t_end"]) - datetime.fromisoformat(run["t0"])) / DAY
    closed = run["status"] == "closed"
    if run["status"] == "aborted" or (closed and length < run["planned_days"]):
        period: str | None = FAIL
    else:
        period = PASS if closed else None
    found["E1"] = (
        f"periode run {number(length, 1)} hari; {RUN_STATUS_TEXT.get(run['status'], run['status'])}",
        period,
    )
    if coverage["pct"] is not None:
        covered = PASS if coverage["pct"] >= criteria.min_decision_coverage_pct else FAIL
        found["E2"] = (
            f"{percent(coverage['pct'], 2)} ({coverage['on_time']} dari {coverage['due']} jadwal "
            "tepat waktu)",
            covered,
        )
    # k consecutive schedule points not decided on time mean an outage of at least k - 1 and less than k + 1
    # decision steps; a decision late by L means at least L. Between the bounds only heartbeats can tell.
    step = float(coverage["step_hours"])
    late_hours = (coverage["max_late_s"] or 0.0) / 3600
    low = max((coverage["longest_streak"] - 1) * step, late_hours, 0.0)
    high = max((coverage["longest_streak"] + 1) * step, late_hours + step)
    limit = criteria.max_single_outage_hours
    found["E3"] = (
        f"perkiraan dari jadwal keputusan (resolusi {number(step, 0)} jam): gangguan terpanjang "
        f"{number(low, 1)}{EN_DASH}{number(high, 1)} jam",
        FAIL if low > limit else (PASS if high <= limit else None),
    )

    mine = (accounts.get(UTAMA) or {}).get("drawdown_market")
    theirs = (accounts.get(EQUAL_WEIGHT) or {}).get("drawdown_market")
    if mine is not None and theirs is not None:
        excess = criteria.max_drawdown_excess_pp
        found["Q1"] = (
            f"utama {percent(mine['max_pct'], 2)}; bh_ew5 {percent(theirs['max_pct'], 2)} "
            f"(+{number(excess, 1)} pp)",
            PASS if mine["max_pct"] <= theirs["max_pct"] + excess else FAIL,
        )
    strategy = summary["costs"]["utama_strategy"]
    budget = Decimal(str(run["capital_idr"])) * Decimal(str(criteria.max_strategy_cost_pct)) / 100
    cost = Decimal(str(strategy["total_idr"]))
    most = int(strategy["max_fills_per_sleeve"])
    found["Q2"] = (
        f"biaya {money(cost)} dari batas {money(budget)} ({percent(strategy['pct_of_capital'], 2)} modal); "
        f"transaksi strategi per kantong maks {most}",
        PASS if cost <= budget and most <= criteria.max_trades_per_sleeve else FAIL,
    )
    return found


def _check(checks: Mapping[str, Any], code: str) -> tuple[str | None, str | None]:
    """(result, value) of a check module result: True/False or {"passed": bool | None, "value": text,
    "measurable": bool}; (None, None) when nothing was passed in for ``code``."""
    item = checks.get(code)
    if item is None:
        return None, None
    if isinstance(item, bool):
        return (PASS if item else FAIL), None
    if isinstance(item, Mapping):
        passed = item.get("passed")
        value = None if item.get("value") is None else str(item["value"])
        if passed is True:
            return PASS, value
        if passed is False:
            return FAIL, value
        return (NOT_MEASURABLE if item.get("measurable") is False else NOT_COMPUTED), value
    return None, str(item)


def readiness_gates(
    summary: Mapping[str, Any], criteria: Criteria, checks: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The §10 table. A failure the database shows always fails; otherwise a check module result passed in
    ``checks`` (keyed by gate code) decides, then the database's result, else "belum dihitung" (Q4:
    "tidak terukur", it needs the user's labelled headlines)."""
    measured = _measured(summary, criteria)
    gates = []
    for code, (group, title, criterion) in _gate_texts(criteria, summary["run"]["planned_days"]).items():
        value, computed = measured.get(code, (None, None))
        checked, checked_value = _check(checks, code)
        if FAIL in (computed, checked):
            result = FAIL
        elif checked is not None:
            result = checked
        else:
            result = computed or (NOT_MEASURABLE if code == "Q4" else NOT_COMPUTED)
        shown = "; ".join(text for text in (value, checked_value) if text) or "-"
        gates.append(
            {
                "code": code,
                "group": group,
                "title": title,
                "criterion": criterion,
                "value": shown,
                "result": result,
            }
        )
    return gates


def readiness_status(gates: Sequence[Mapping[str, Any]]) -> tuple[str, str | None]:
    """(status, ceiling) by the rules of §10. While a mandatory gate is not computed the status is
    BELUM DITENTUKAN, and ``ceiling`` is the best status the other gates still allow."""

    def results(group: str) -> list[str]:
        return [str(gate["result"]) for gate in gates if gate["group"] == group]

    hard = results(HARD)
    if FAIL in hard:
        return NOT_READY, None
    if any(result != PASS for result in results(EVIDENCE)):
        best = INSUFFICIENT
    else:
        best = READY if all(result == PASS for result in results(QUALITY)) else CONDITIONAL
    if any(result != PASS for result in hard):
        return UNDECIDED, best
    return best, None


# --- final report ----------------------------------------------------------------------------------------


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    return lines


def _text_lines(value: Any) -> list[str]:
    """Text a check module passed in for a section: a string or a list of strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Sequence):
        return [str(item) for item in value]
    return [str(value)]


def _event_text(kind: str, details: Mapping[str, Any]) -> str:
    """Event details on one line: the final liquidation values of a closing, key=value pairs otherwise."""
    final = (details or {}).get("final")
    if kind == "closed" and isinstance(final, Mapping):
        values = [
            f"{code} {money((value or {}).get('liquidation_value_idr'))}" for code, value in final.items()
        ]
        return "nilai likuidasi akhir: " + ", ".join(values)
    text = ", ".join(f"{key}={value}" for key, value in (details or {}).items())
    return text if len(text) <= 300 else f"{text[:299]}…"


def _drawdown_cell(drawdown: Mapping[str, Any] | None) -> str:
    if not drawdown:
        return "-"
    recovered = "pulih" if drawdown["recovered"] else "belum pulih"
    span = f"{when(drawdown['peak_ts'])} → {when(drawdown['trough_ts'])}"
    return f"{percent(drawdown['max_pct'], 2)} ({span}, {recovered})"


async def _pattern_counts(session: AsyncSession, loaded: _Loaded) -> list[tuple[str, str, int, int]]:
    """(timeframe, pattern, recorded, with at least 3 of 5 context checks) over the decision snapshots of the
    strategy account."""
    ids = [d.id for d in loaded.decisions_of(loaded.account(UTAMA)) if d.action != "skip"]
    if not ids:
        return []
    query = select(PaperDecision.features).where(PaperDecision.id.in_(ids))
    recorded: Counter[tuple[str, str]] = Counter()
    strong: Counter[tuple[str, str]] = Counter()
    for features in (await session.execute(query)).scalars():
        for timeframe, hits in ((features or {}).get("patterns") or {}).items():
            for hit in hits or []:
                key = (str(timeframe), str(hit.get("name")))
                recorded[key] += 1
                if int(hit.get("passed") or 0) >= MIN_PATTERN_CHECKS:
                    strong[key] += 1
    return [(tf, name, count, strong[(tf, name)]) for (tf, name), count in sorted(recorded.items())]


@dataclass(frozen=True, slots=True)
class _Final:
    """What the Markdown of the final report is written from; every value is JSON-safe."""

    summary: dict[str, Any]
    gates: list[dict[str, Any]]
    status: str
    ceiling: str | None
    almost: list[dict[str, Any]]
    fills: list[dict[str, Any]]
    patterns: list[tuple[str, str, int, int]]
    events: list[dict[str, Any]]
    checks: Mapping[str, Any]
    now: datetime

    def gate(self, code: str) -> dict[str, Any]:
        return next(gate for gate in self.gates if gate["code"] == code)

    def account(self, code: str) -> dict[str, Any]:
        found: dict[str, Any] = next((a for a in self.summary["accounts"] if a["code"] == code), {})
        return found


async def final_report_markdown(
    session: AsyncSession, run_id: uuid.UUID, *, now: datetime, checks: dict[str, Any] | None = None
) -> str:
    """The text of PAPER_TRADING_30_DAY_FINAL_REPORT.md (IMPLEMENTATION_PLAN.md §5) in Indonesian, with the 15
    sections of the brief.

    Every number comes from the database as of ``now``. ``checks`` carries the check module's results keyed
    by gate code (H1 to H7, E1 to E3, Q1 to Q6), each True/False or {"passed": True | False | None, "value":
    "...", "measurable": False}, and optional text per section under "risk", "technical", "news",
    "sentiment", "recovery" and "analysis". A gate with neither a database value nor a passed-in result is
    written "belum dihitung" or "tidak terukur"; nothing is filled in.
    """
    given: Mapping[str, Any] = checks or {}
    loaded = await _load(session, run_id, now)
    summary: dict[str, Any] = _jsonable(await _summary(session, loaded, now))
    gates = readiness_gates(summary, loaded.config.criteria, given)
    status, ceiling = readiness_status(gates)
    fills = sorted(
        (f for account_fills in loaded.fills.values() for f in account_fills), key=lambda f: f.fill_time
    )
    final = _Final(
        summary=summary,
        gates=gates,
        status=status,
        ceiling=ceiling,
        almost=_jsonable(_almost(loaded.decisions_of(loaded.account(UTAMA)))),
        fills=_jsonable(_fill_rows(fills, loaded.by_id, loaded.codes)),
        patterns=await _pattern_counts(session, loaded),
        events=_jsonable([{"at": e.at, "kind": e.kind, "details": e.details} for e in loaded.events]),
        checks=given,
        now=now,
    )
    lines = _header(final)
    for section in _SECTIONS:
        lines += ["", *section(final)]
    return "\n".join(lines) + "\n"


def _header(final: _Final) -> list[str]:
    run = final.summary["run"]
    closed = f", ditutup {when(run['closed_at'])}" if run["closed_at"] else ""
    lines = [
        "# Laporan akhir paper trading 30 hari",
        "",
        f"**{SIMULATION_LABEL}.** Semua transaksi di laporan ini memakai uang virtual. Sistem tidak "
        "terhubung ke API order exchange mana pun dan tidak memakai API key exchange.",
        "",
        *_table(
            ("Data", "Nilai"),
            [
                ("Run", f"`{run['code']}` ({run['kind']}, strategi {run['strategy']}, biaya {run['costs']})"),
                ("Periode", f"{when(run['t0'])} s.d. {when(run['t_end'])}"),
                ("Status run", f"{RUN_STATUS_TEXT.get(run['status'], run['status'])}{closed}"),
                ("Nilai per jam terakhir", when(final.summary["as_of"])),
                ("Laporan dibuat", when(final.now)),
                ("Hash konfigurasi", f"`{run['config_sha256'] or '-'}`"),
                ("Hash kode", f"`{run['code_sha256'] or '-'}`"),
            ],
        ),
        "",
        "Angka di laporan ini dihasilkan generator (`app/paper/report.py`) dari database. Bagian analisis "
        'ditulis setelah angka ditinjau. Nilai yang tidak bisa dihitung ditulis "belum dihitung" atau '
        '"tidak terukur"; tidak ada angka yang ditebak.',
    ]
    if run["status"] != "closed":
        lines += [
            "",
            f"> Run belum selesai ({RUN_STATUS_TEXT.get(run['status'], run['status'])}): angka sampai "
            f"{when(final.summary['as_of'])}.",
        ]
    return lines


def _executive_summary(final: _Final) -> list[str]:
    summary = final.summary
    utama, bench = final.account(UTAMA), final.account(EQUAL_WEIGHT)
    coverage, trips, quality, rank = (
        summary["coverage"],
        summary["round_trips"],
        summary["data_quality"],
        summary["rank"],
    )
    status = f"**{final.status}**"
    if final.ceiling:
        pending = ", ".join(g["code"] for g in final.gates if g["group"] == HARD and g["result"] != PASS)
        status += (
            f" (syarat wajib belum dihitung: {pending}; bila semua lulus, paling tinggi {final.ceiling})"
        )
    differences = [
        Decimal(str(s["difference_idr"])) for s in summary["sleeves"] if s["difference_idr"] is not None
    ]
    decision_value = sum(differences, ZERO) if differences else None
    mine = (utama.get("drawdown_market") or {}).get("max_pct")
    theirs = (bench.get("drawdown_market") or {}).get("max_pct")
    position = "-" if rank["position"] is None else rank["position"]
    fills = (utama.get("costs") or {}).get("fills", 0)
    return [
        "## 1. Executive Summary",
        "",
        f"- Status kesiapan (Blueprint §10): {status}.",
        f"- Nilai likuidasi akhir utama: {money(utama.get('liquidation_value_idr'))} (P/L "
        f"{money(utama.get('pnl_idr'), signed=True)}, {signed_pct(utama.get('pnl_pct'), 2)}); bh_ew5: "
        f"{money(bench.get('liquidation_value_idr'))} ({signed_pct(bench.get('pnl_pct'), 2)}).",
        f"- Peringkat utama: {position} dari {rank['of']} akun (nilai likuidasi).",
        f"- Nilai keputusan (kantong utama {MINUS} kantong bh_ew5, total): "
        f"{money(decision_value, signed=True)}.",
        f"- Maximum drawdown nilai pasar: utama {percent(mine, 2)}, bh_ew5 {percent(theirs, 2)}.",
        f"- Transaksi utama: {fills} fill, {trips.get('count', 0)} round trip ditutup, "
        f"{trips.get('open_legs', 0)} posisi terbuka.",
        f"- Cakupan keputusan: {percent(coverage['pct'], 2)} ({coverage['on_time']} dari {coverage['due']} "
        "jadwal).",
        f"- Insiden: {quality['incidents']}; fill dibatalkan: {quality['fill_cancelled']}.",
        "- Untung atau rugi simulasi dilaporkan, tetapi tidak menentukan status kesiapan (Blueprint §1).",
        "",
        "### Syarat kesiapan (Blueprint §10)",
        "",
        *_table(
            ("Syarat", "Jenis", "Isi", "Nilai", "Hasil"),
            [
                (f"{g['code']} {g['title']}", g["group"], g["criterion"], g["value"], g["result"])
                for g in final.gates
            ],
        ),
        "",
        f"Aturan: satu syarat wajib gagal berarti {NOT_READY}; satu syarat bukti gagal atau belum terpenuhi "
        f"berarti {INSUFFICIENT}; semua syarat mutu lulus berarti {READY}, selain itu {CONDITIONAL}. Bila "
        f"ragu, dipakai status yang lebih rendah. {READY} bukan izin memakai uang sungguhan secara otomatis.",
    ]


def _capital_section(final: _Final) -> list[str]:
    run = final.summary["run"]
    rows = [
        (
            a["code"],
            account_text(a),
            money(a["initial_cash_idr"]),
            money(a["market_value_idr"]),
            money(a["liquidation_value_idr"]),
            money(a["pnl_idr"], signed=True),
            signed_pct(a["pnl_pct"], 2),
            when(a["ts"]),
        )
        for a in final.summary["accounts"]
    ]
    return [
        "## 2. Modal awal dan kondisi akhir",
        "",
        f"Modal setiap akun: {money(run['capital_idr'])}. Nilai likuidasi adalah nilai setelah biaya jual; "
        "perbandingan memakai nilai likuidasi.",
        "",
        *_table(
            ("Akun", "Isi", "Modal", "Nilai pasar", "Nilai likuidasi", "P/L", "Return", "Waktu nilai"), rows
        ),
    ]


def _assets_section(final: _Final) -> list[str]:
    def held(value: Any) -> str:
        return "-" if value is None else ("ya" if value else "tidak (kas)")

    rows = [
        (
            s["asset"],
            money(s["utama_idr"]),
            money(s["benchmark_idr"]),
            money(s["difference_idr"], signed=True),
            held(s["utama_holding"]),
            s["strategy_fills"],
        )
        for s in final.summary["sleeves"]
    ]
    return [
        "## 3. Performa setiap aset",
        "",
        "Kantong utama dibanding kantong yang sama di bh_ew5 (nilai likuidasi). Selisihnya adalah nilai "
        "keputusan.",
        "",
        *_table(
            ("Aset", "Kantong utama", "Kantong bh_ew5", "Selisih", "Utama memegang", "Transaksi strategi"),
            rows,
        ),
    ]


def _history_section(final: _Final) -> list[str]:
    decisions = final.summary["decisions"]
    counts = decisions["counts"]
    lines = [
        "## 4. Histori transaksi simulasi",
        "",
        f"Keputusan akun utama: {decisions['total']} (tahan {counts['hold'] - decisions['waiting']}, "
        f"tunggu di kas {decisions['waiting']}, masuk {counts['enter']}, keluar {counts['exit']}, dilewati "
        f"{counts['skip']}; terlambat {decisions['late']}).",
        "",
    ]
    if not final.fills:
        return [*lines, "Belum ada fill."]
    headers = (
        "Waktu fill",
        "Akun",
        "Aset",
        "Sisi",
        "Harga",
        "Kuantitas",
        "Nilai",
        "Fee",
        "Pajak",
        "Slippage",
    )
    rows = [
        (
            when(f["fill_time"]),
            f["account"],
            f["asset"],
            "beli" if f["side"] == "buy" else "jual",
            unit_price(f["mid_price_idr"]),
            amount(f["quantity"]),
            money(f["cash_idr"]),
            money(f["fee_idr"]),
            money(f["tax_idr"]),
            money(f["slippage_idr"]),
            money(f.get("pnl_idr"), signed=True),
            reasons_text(f["reasons"]),
        )
        for f in final.fills
    ]
    return [*lines, *_table((*headers, "P/L", "Alasan"), rows)]


def _round_trip_lines(trips: Mapping[str, Any]) -> list[str]:
    if "error" in trips:
        return [f"Round trip tidak bisa dihitung: {trips['error']}."]
    if not trips.get("count"):
        return [f"Round trip utama: belum ada yang ditutup; posisi terbuka {trips.get('open_legs', 0)}."]
    interval = f"{percent(trips['wilson_lo_pct'])}{EN_DASH}{percent(trips['wilson_hi_pct'])}"
    rows = [
        (
            t["asset"],
            when(t["entry_time"]),
            when(t["exit_time"]),
            money(t["cost_idr"]),
            money(t["proceeds_idr"]),
            f"{money(t['pnl_idr'], signed=True)} ({signed_pct(t['pnl_pct'], 2)})",
            number(t["r_multiple"]),
        )
        for t in trips["trips"]
    ]
    parts = [
        f"{trips['count']} ditutup, menang {trips['wins']}, kalah {trips['losses']}",
        f"win rate {percent(trips['win_rate_pct'])} (Wilson 95% {interval})",
    ]
    if trips["avg_win_idr"] is not None:
        parts.append(f"rata-rata untung {money(trips['avg_win_idr'], signed=True)}")
    if trips["avg_loss_idr"] is not None:
        parts.append(f"rata-rata rugi {money(trips['avg_loss_idr'], signed=True)}")
    if trips["profit_factor"] is not None:
        parts.append(f"profit factor {number(trips['profit_factor'])}")
    parts.append(f"total {money(trips['total_pnl_idr'], signed=True)}")
    if trips["avg_r"] is None:
        parts.append("rata-rata R tidak terukur (tidak ada trip dengan 1R)")
    else:
        parts.append(f"rata-rata R {number(trips['avg_r'])} ({trips['r_count']} trip dengan 1R)")
    return [
        f"Round trip utama (bersih biaya): {'; '.join(parts)}.",
        "",
        *_table(("Aset", "Masuk", "Keluar", "Modal", "Hasil", "P/L", "R"), rows),
    ]


def _strategy_section(final: _Final) -> list[str]:
    summary = final.summary
    reasons = summary["decisions"]["reasons"]
    lines = [
        "## 5. Analisis strategi",
        "",
        "Kode alasan pertama keputusan utama (di luar pembelian awal):",
        "",
    ]
    if reasons:
        lines += _table(
            ("Kode", "Arti", "Jumlah"), [(k, reason_text(k), n) for k, n in sorted(reasons.items())]
        )
    else:
        lines.append("Belum ada keputusan di luar pembelian awal.")
    almost = final.almost
    lines += [
        "",
        'Keputusan "hampir" (tahan dengan semua syarat kecuali satu, atau tertahan batas waktu): '
        f"{len(almost)}.",
    ]
    if almost:
        tally = Counter((item["asset"], rule["rule"]) for item in almost for rule in item["rules"])
        latest = [
            (when(i["decision_time"]), i["asset"], almost_text(i["rules"])) for i in almost[-ALMOST_ROWS:]
        ]
        lines += [
            "",
            *_table(
                ("Aset", "Aturan", "Jumlah"), [(asset, rule, n) for (asset, rule), n in sorted(tally.items())]
            ),
            "",
            f"{len(latest)} terbaru:",
            "",
            *_table(("Waktu keputusan", "Aset", "Rincian"), latest),
        ]
    lines += [
        "",
        "Keluar vs tetap memegang (perubahan harga simulasi sesudah keluar; negatif = penurunan terhindar):",
        "",
    ]
    exits = summary["exits"]
    if exits:
        rows = [
            (
                e["asset"],
                when(e["exit_time"]),
                unit_price(e["exit_price_idr"]),
                reasons_text(e["reasons"][:1]),
                *(signed_pct(e["changes_pct"].get(key), 2) for key, _ in EXIT_HORIZONS),
            )
            for e in exits
        ]
        lines += _table(
            ("Aset", "Waktu keluar", "Harga keluar", "Alasan", *(t for _, t in EXIT_HORIZONS)), rows
        )
    else:
        lines.append("Belum ada keluar.")
    return [*lines, "", *_round_trip_lines(summary["round_trips"]), "", f"Whipsaw: {summary['whipsaws']}."]


def _benchmark_section(final: _Final) -> list[str]:
    def interval(account: Mapping[str, Any]) -> str:
        bounds = account["sharpe_interval"]
        return "-" if not bounds else f"{number(bounds[0])} s.d. {number(bounds[1])}"

    accounts = sorted(final.summary["accounts"], key=lambda a: (a["rank"] is None, a["rank"] or 0))
    rows = [
        (
            "-" if a["rank"] is None else a["rank"],
            a["code"],
            account_text(a),
            money(a["liquidation_value_idr"]),
            signed_pct(a["pnl_pct"], 2),
            "belum dihitung" if a["sharpe"] is None else number(a["sharpe"]),
            interval(a),
            a["daily_returns"],
        )
        for a in accounts
    ]
    headers = (
        "Peringkat",
        "Akun",
        "Isi",
        "Nilai likuidasi",
        "Return",
        "Sharpe",
        "Interval 95%",
        "Return harian",
    )
    return [
        "## 6. Perbandingan benchmark",
        "",
        *_table(headers, rows),
        "",
        "Sharpe dari return harian nilai likuidasi pukul 00:00 UTC, rf 0, dikali √365, hanya bila ada ≥ 20 "
        "return harian; interval dari bootstrap blok. Pembanding signal_v1 hanya ada bila tercantum di "
        "tabel.",
    ]


def _drawdown_section(final: _Final) -> list[str]:
    rows = [
        (
            a["code"],
            _drawdown_cell(a["drawdown_market"]),
            _drawdown_cell(a["drawdown_liquidation"]),
            a["marks"],
        )
        for a in final.summary["accounts"]
    ]
    headers = ("Akun", "Dari nilai pasar per jam", "Dari nilai likuidasi per jam", "Nilai per jam")
    return ["## 7. Maximum drawdown", "", *_table(headers, rows)]


def _risk_section(final: _Final) -> list[str]:
    sleeves = final.summary["sleeves"]
    holding = sum(1 for s in sleeves if s["utama_holding"])
    text = _text_lines(final.checks.get("risk")) or [
        "Laporan risiko harian dan skenario (Blueprint §8.1): belum dihitung; modul risiko S7 belum "
        "menyimpan hasil."
    ]
    return [
        "## 8. Risiko portofolio",
        "",
        *text,
        "",
        f"Kantong utama yang memegang aset pada nilai per jam terakhir: {holding} dari {len(sleeves)}.",
    ]


def _gate_line(final: _Final, code: str) -> str:
    gate = final.gate(code)
    value = "" if gate["value"] == "-" else f" ({gate['value']})"
    return f"{code} {gate['title']}: {gate['result']}{value}."


def _technical_section(final: _Final) -> list[str]:
    lines = ["## 9. Kualitas analisis teknikal", "", _gate_line(final, "Q3"), ""]
    lines += _text_lines(final.checks.get("technical"))
    if not final.patterns:
        return [*lines, "Pola candle di snapshot fitur keputusan utama: tidak ada."]
    rows = [(tf, PATTERN_TEXT.get(name, name), n, strong) for tf, name, n, strong in final.patterns]
    return [
        *lines,
        "Pola candle di snapshot fitur keputusan utama (Blueprint §7; tidak dipakai risk_overlay_v1):",
        "",
        *_table(("Timeframe", "Pola", "Tercatat", f"≥ {MIN_PATTERN_CHECKS} dari 5 cek konteks"), rows),
    ]


def _news_section(final: _Final) -> list[str]:
    text = _text_lines(final.checks.get("news")) or [
        "Presisi label dampak tidak terukur tanpa set judul berlabel (Blueprint §15 #11)."
    ]
    return ["## 10. Kualitas analisis berita", "", _gate_line(final, "Q4"), "", *text]


def _sentiment_section(final: _Final) -> list[str]:
    text = _text_lines(final.checks.get("sentiment")) or [
        "Fear & Greed dan volume percakapan Bluesky belum tersimpan di database, jadi hubungannya dengan "
        "harga belum dihitung."
    ]
    return ["## 11. Kualitas sentimen", "", *text]


def _data_section(final: _Final) -> list[str]:
    quality = final.summary["data_quality"]
    candles_rows = [
        (c["market"], c["count"], c["expected"], percent(c["pct"], 2)) for c in quality["candles_1m"]
    ]
    spread_rows = [
        (s["asset"], s["samples"], signed_pct(s["median_pct"], 2), percent(s["max_abs_pct"], 2))
        for s in quality["idx_vs_busd"]
    ]
    missing = ", ".join(f"{code} {n}" for code, n in quality["missing_marks"].items()) or "-"
    return [
        "## 12. Akurasi data",
        "",
        *_table(("Pasar", "Candle 1m", "Menit", "Lengkap"), candles_rows),
        "",
        *_table(("Aset", "Sampel", "Median IDX vs BUSD", "Selisih mutlak terbesar"), spread_rows),
        "",
        f"Keputusan dilewati karena data belum lengkap: {quality['data_missing_skips']}. Nilai per jam "
        f"hilang: {missing}. Tengah malam UTC tanpa nilai (utama): {quality['missing_midnights']}.",
    ]


def _stability_section(final: _Final) -> list[str]:
    coverage = final.summary["coverage"]
    skips = ", ".join(f"{reason_text(k)} {n}" for k, n in sorted(coverage["skip_reasons"].items()))
    row = (
        coverage["scheduled"],
        coverage["due"],
        coverage["on_time"],
        coverage["late"],
        coverage["skipped"],
        coverage["missing"],
        percent(coverage["pct"], 2),
    )
    headers = ("Jadwal", "Jatuh tempo", "Tepat waktu", "Terlambat", "Dilewati", "Tidak ada", "Cakupan")
    events = [(when(e["at"]), e["kind"], _event_text(e["kind"], e["details"])) for e in final.events]
    recovery = _text_lines(final.checks.get("recovery")) or ["Uji pemulihan (rencana §4): belum dihitung."]
    return [
        "## 13. Stabilitas sistem",
        "",
        *_table(headers, [row]),
        "",
        f"Keputusan dilewati menurut alasan: {skips or 'tidak ada'}.",
        f"Keterlambatan keputusan terbesar: {duration(coverage['max_late_s'])}. "
        f"E3: {final.gate('E3')['value']}.",
        *recovery,
        "",
        "Event run:",
        "",
        *(_table(("Waktu", "Jenis", "Rincian"), events) if events else ["Tidak ada event."]),
    ]


def _limits(final: _Final) -> list[str]:
    trips = final.summary["round_trips"]
    returns = int(final.account(UTAMA).get("daily_returns") or 0)
    count = int(trips.get("count") or 0)
    if count:
        interval = f"{percent(trips['wilson_lo_pct'])}{EN_DASH}{percent(trips['wilson_hi_pct'])}"
        win = (
            f"- Keunggulan strategi tidak terbukti. Dari {count} round trip ditutup ({trips['wins']} "
            f"menang), interval Wilson 95% win rate adalah {interval}. Contoh Blueprint: 5 menang dari 10 "
            f"memberi 24%{EN_DASH}76%."
        )
    else:
        win = (
            "- Keunggulan strategi tidak terbukti: belum ada round trip yang ditutup, jadi win rate tidak "
            "terukur."
        )
    if returns:
        error = number(math.sqrt(365 / returns))
        sharpe = (
            f"- Sharpe tidak bisa dibedakan dari 0 secara meyakinkan. Dari {returns} return harian, galat "
            f'baku Sharpe tahunan sekitar √(365/{returns}) = {error} (Lo, "The Statistics of Sharpe Ratios", '
            "2002)."
        )
    else:
        sharpe = "- Sharpe tidak terukur: belum ada return harian."
    return [
        win,
        sharpe,
        "- Kinerja di kondisi pasar lain tidak teruji. Fear & Greed saat T0 belum tersimpan di database; "
        "Blueprint mencatat nilai 6 (Extreme Fear) pada 14 Des 2026.",
        "- Hasil hanya berlaku untuk aset, model biaya, dan periode run ini.",
        f"- Karena itu, bila semua berjalan benar, hasil yang paling mungkin adalah {CONDITIONAL}.",
    ]


def _failures_section(final: _Final) -> list[str]:
    problems = [e for e in final.events if e["kind"] in ("incident", "fill_cancelled")]
    listed = [f"- {when(e['at'])} {e['kind']}: {_event_text(e['kind'], e['details'])}" for e in problems]
    return [
        "## 14. Kegagalan dan keterbatasan",
        "",
        *(listed or ["- Tidak ada insiden tercatat."]),
        "",
        "Batas bukti (Blueprint §1):",
        "",
        *_limits(final),
    ]


def _recommendations(final: _Final) -> list[str]:
    summary = final.summary
    items = []
    for gate in final.gates:
        if gate["result"] == FAIL:
            items.append(f"{gate['code']} {gate['title']} gagal ({gate['value']}): cari penyebabnya.")
        elif gate["result"] in (NOT_COMPUTED, NOT_MEASURABLE):
            items.append(
                f"{gate['code']} {gate['title']}: {gate['result']}; hitung sebelum status ditetapkan."
            )
    coverage = summary["coverage"]
    if coverage["late"] or coverage["skipped"] or coverage["missing"]:
        items.append(
            f"Keputusan tidak tepat waktu: {coverage['late']} terlambat, {coverage['skipped']} dilewati, "
            f"{coverage['missing']} tidak ada; penyebabnya di bagian 13."
        )
    if summary["whipsaws"]:
        items.append(
            f"Tinjau {summary['whipsaws']} whipsaw (keluar lalu masuk lagi lebih mahal dalam 72 jam)."
        )
    if summary["decisions"]["almost_count"]:
        items.append(
            f'Tinjau {summary["decisions"]["almost_count"]} keputusan "hampir" di bagian 5, tanpa mengubah '
            "aturan selama uji."
        )
    quality = summary["data_quality"]
    missing = sum(quality["missing_marks"].values())
    if missing:
        items.append(f"{missing} nilai per jam hilang: periksa data harga dan service paper pada jam itu.")
    if quality["incidents"] or quality["fill_cancelled"]:
        items.append(
            f"Tindak lanjuti {quality['incidents']} insiden dan {quality['fill_cancelled']} fill yang "
            "dibatalkan (bagian 14)."
        )
    items.append(
        "Jangan menyimpulkan keunggulan strategi dari periode ini (Blueprint §1); keputusan memakai uang "
        "sungguhan tetap manual."
    )
    analysis = _text_lines(final.checks.get("analysis")) or [
        "Analisis: ditulis setelah angka di atas ditinjau."
    ]
    return ["## 15. Rekomendasi peningkatan", "", *(f"- {item}" for item in items), "", *analysis]


_SECTIONS = (
    _executive_summary,
    _capital_section,
    _assets_section,
    _history_section,
    _strategy_section,
    _benchmark_section,
    _drawdown_section,
    _risk_section,
    _technical_section,
    _news_section,
    _sentiment_section,
    _data_section,
    _stability_section,
    _failures_section,
    _recommendations,
)

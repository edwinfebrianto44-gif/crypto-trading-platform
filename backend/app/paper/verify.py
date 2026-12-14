"""Verification (replay) checks of a paper trading run (docs/paper-trading/BLUEPRINT.md §10 H1 to H4 and the
evidence gates, §12, §13; IMPLEMENTATION_PLAN.md §3). Virtual money only. Read only: nothing here writes.

Every check returns a CheckResult: ``ok``, ``problems`` (short codes, the code first and then the detail, such
as "decision_mismatch:BTC:2026-12-19T04:00:00+00:00:hold!=exit") and JSON-safe ``metrics``.

- check_accounting (H1): every sleeve of every account replays from its fills (accounts.replay); each fill's
  cash_before and cash_after chain from the starting cash in ``paper_accounts.sleeves``; each fill equals the
  cost model applied to the sleeve before it at the fill's own mid price, and that mid price is
  price_usdt x usdt_idr. Every hourly mark equals a recomputation from the fills before its time and the
  prices in its ``positions`` (cash, value and liquidation value per sleeve, and the totals, to the cent),
  with a price minute the engine may use for that hour. The 1m candles behind every fill (opens) and every
  mark price (closes) are read again: "data_revised" when the stored price no longer matches them.
- check_decisions (H2): every strategy-account decision is rebuilt from the stored candles with the sleeve
  state of the fills made before it was processed; the inputs hash, the action and the reasons must match.
  "superseded" and "fill_pending" skips decided nothing and are only counted; a "data_missing" skip must
  still miss that data ("data_arrived_late" otherwise). build_features only loads candles that had closed at
  the decision time, so this is also the data truncation test of §13. The frozen code and configuration
  hashes are compared too, because a replay with other code proves nothing.
- check_look_ahead (H3): no data_cutoff after its decision time, every fill at the first minute after its
  decision was processed (never at or before it) on the decision's own sleeve and side, no fill before T0.
- check_data (H4): 1m candle completeness of every run asset's Binance USDT market and of USDTIDR, with the
  longest gap, against criteria.min_candle_completeness_pct; and strategy decisions whose newest 4h or 1d
  candle was not the last one closed at the decision time (decided from stale data).
- check_coverage (§10 evidence gate): the decision schedule after T0 against the strategy decisions on
  time, late, skipped (by reason) and missing, against criteria.min_decision_coverage_pct.
- daily_check: all of them; decisions and data over the last 24 hours, the rest over the whole run.
"""

from __future__ import annotations

import bisect
import math
import uuid
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.market.timeframes import Timeframe, last_closed_open_time
from app.models import PaperAccount, PaperDecision, PaperEquity, PaperFill, PaperRun
from app.models.market import candles
from app.paper import store
from app.paper.accounts import (
    BUY,
    SELL,
    Costs,
    Fill,
    Sleeve,
    apply,
    buy_with_cash,
    liquidation_value,
    market_value,
    replay,
    sell_all,
)
from app.paper.config import UTAMA, RunConfig, code_hash, config_hash
from app.paper.engine import INITIAL, decision_times, next_minute, sleeve_state, state_json
from app.paper.features import FEATURE_TIMEFRAMES, REQUIRED_TIMEFRAMES, Features, build_features
from app.paper.prices import MarketIds, market_ids, mid_price, to_decimal
from app.paper.strategy import ENTER, EXIT, SKIP, decide
from app.repositories.market import FX_SYMBOL, dt_to_ms, fx_market

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
# The newest 1m candles are stored a few seconds after they close; the engine waits as long before a mark.
DATA_DELAY = timedelta(minutes=2)
SUPERSEDED = "superseded"
FILL_PENDING = "fill_pending"
DATA_MISSING = "data_missing"
NOT_REPLAYED = (SUPERSEDED, FILL_PENDING)  # skips that decided nothing and stored no features
ON_TIME = "on_time"
LATE = "late"
MISSING = "missing"
PENDING = "pending"  # no decision yet, but the engine may still be waiting for the data of that time
SIDES = {ENTER: BUY, EXIT: SELL}
FILL_FIELDS = (
    "quantity",
    "mid_price_idr",
    "fill_price_idr",
    "gross_idr",
    "fee_idr",
    "tax_idr",
    "slippage_idr",
    "cash_idr",
)
_BATCH = 500
_TEXT_LIMIT = 300


# --- results --------------------------------------------------------------------------------------------


@dataclass(slots=True)
class CheckResult:
    ok: bool
    problems: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {"ok": self.ok, "problems": list(self.problems), "metrics": _jsonable(self.metrics)}


def _result(problems: Iterable[str], metrics: dict[str, Any]) -> CheckResult:
    unique = list(dict.fromkeys(problems))  # one problem per incident, in the order found
    return CheckResult(ok=not unique, problems=unique, metrics=metrics)


def merge_results(results: Mapping[str, CheckResult]) -> CheckResult:
    """One result from several: ok when all are, every problem, and each check's metrics under its name
    together with its own ``ok`` and number of ``problems``."""
    problems = [problem for result in results.values() for problem in result.problems]
    metrics = {
        name: {**result.metrics, "ok": result.ok, "problems": len(result.problems)}
        for name, result in results.items()
    }
    return CheckResult(
        ok=all(result.ok for result in results.values()),
        problems=list(dict.fromkeys(problems)),
        metrics=metrics,
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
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


def _cut(text: str) -> str:
    return text[:_TEXT_LIMIT]


def _short(digest: str | None) -> str:
    return digest[:12] if digest else "none"


def _decimal(value: Any) -> Decimal | None:
    """A finite Decimal from a JSON value or a column, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _moment(value: Any) -> datetime | None:
    """A timezone-aware datetime from an ISO string, or None."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return moment if moment.tzinfo is not None else None


async def _load(session: AsyncSession, run_id: uuid.UUID) -> tuple[PaperRun, RunConfig] | CheckResult:
    run = await session.get(PaperRun, run_id)
    if run is None:
        return _result([f"run_missing:{run_id}"], {})
    try:
        config = RunConfig.from_dict(run.config)
    except (TypeError, ValueError, KeyError) as error:
        return _result([_cut(f"config_invalid:{run.code}:{error}")], {})
    return run, config


def _decision_step(config: RunConfig) -> timedelta:
    return timedelta(milliseconds=Timeframe(config.decision_timeframe).duration_ms)


# --- minutes, gaps and the schedule (pure) ----------------------------------------------------------------


def minute_floor(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0)


def minute_ceil(moment: datetime) -> datetime:
    floor = minute_floor(moment)
    return floor if floor == moment else floor + MINUTE


def expected_minutes(since: datetime, until: datetime) -> int:
    """1m candles that open at or after ``since`` and have closed by ``until``."""
    return max(0, (minute_floor(until) - minute_ceil(since)) // MINUTE)


@dataclass(frozen=True, slots=True)
class Completeness:
    expected: int
    stored: int
    gaps: int  # runs of consecutive missing minutes
    longest_gap_minutes: int
    longest_gap_start: datetime | None  # the first missing minute of the longest run

    @property
    def pct(self) -> float | None:
        """Stored minutes as a percentage of the expected ones; None when none was expected."""
        return None if self.expected == 0 else self.stored / self.expected * 100

    def as_json(self) -> dict[str, Any]:
        return {
            "expected": self.expected,
            "stored": self.stored,
            "pct": self.pct,
            "gaps": self.gaps,
            "longest_gap_minutes": self.longest_gap_minutes,
            "longest_gap_start": None
            if self.longest_gap_start is None
            else self.longest_gap_start.isoformat(),
        }


def minute_completeness(since: datetime, until: datetime, minutes: Iterable[datetime]) -> Completeness:
    """Completeness of the 1m candles with these open times over the minutes counted by expected_minutes.
    Open times outside that window or not on a whole minute are ignored."""
    first, end = minute_ceil(since), minute_floor(until)
    expected = max(0, (end - first) // MINUTE)
    stored = gaps = longest = 0
    longest_start: datetime | None = None
    cursor = first  # the next minute that should follow
    present = sorted({m for m in minutes if first <= m < end and m == minute_floor(m)})
    for minute in [*present, end]:
        if minute > cursor:
            missing = (minute - cursor) // MINUTE
            gaps += 1
            if missing > longest:
                longest, longest_start = missing, cursor
        if minute == end:
            break
        stored += 1
        cursor = minute + MINUTE
    return Completeness(expected, stored, gaps, longest, longest_start)


def schedule(t0: datetime, t_end: datetime, now: datetime, step: timedelta) -> list[datetime]:
    """Strategy decision times after T0 up to ``now``, before ``t_end``: the times the engine decides at.
    T0 itself is the initial allocation and t_end is not decided (the run closes)."""
    return decision_times(t0, now, t_end, step)


def on_schedule(moment: datetime, t0: datetime, t_end: datetime, step: timedelta) -> bool:
    return t0 < moment < t_end and (moment - t0) % step == timedelta(0)


# --- H1 accounting ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PricePoint:
    """A price stored with a fill (the 1m opens) or a mark (the 1m closes), to compare with the candles."""

    asset: str
    minute: datetime
    kind: str  # "open" or "close"
    price_usdt: Decimal
    usdt_idr: Decimal
    # A mark may take USDT/IDR from an older minute, down to this one, when its own minute had none.
    fx_oldest: datetime


@dataclass(frozen=True, slots=True)
class SleeveWalk:
    """One sleeve replayed fill by fill."""

    asset: str
    fill_times: tuple[datetime, ...]  # every stored fill of the sleeve, in replay order
    states: tuple[Sleeve, ...]  # states[0] is the start, states[i + 1] the sleeve after fill i
    problems: tuple[str, ...]
    prices: tuple[PricePoint, ...]

    @property
    def complete(self) -> bool:
        return len(self.states) == len(self.fill_times) + 1

    def at(self, moment: datetime) -> Sleeve | None:
        """The sleeve from the fills before ``moment``; None when one of them could not be replayed."""
        count = bisect.bisect_left(self.fill_times, moment)
        return self.states[count] if count < len(self.states) else None


@dataclass(frozen=True, slots=True)
class MarkCheck:
    problems: tuple[str, ...]
    prices: tuple[PricePoint, ...]
    verified: bool  # False when the mark depends on a fill that could not be replayed


def _fill_problems(when: str, row: PaperFill, before: Sleeve, costs: Costs) -> list[str]:
    """The stored amounts against the cost model applied to the sleeve before the fill at its mid price."""
    problems: list[str] = []
    if row.mid_price_idr != mid_price(row.price_usdt, row.usdt_idr):
        problems.append(f"fill_price_mismatch:{when}")
    try:
        if row.side == BUY:
            expected = buy_with_cash(before.cash_idr, row.mid_price_idr, costs)
        else:
            expected = sell_all(before.quantity, row.mid_price_idr, costs)
    except ValueError as error:
        return [*problems, _cut(f"fill_mismatch:{when}:{error}")]
    fields = [name for name in FILL_FIELDS if getattr(row, name) != getattr(expected, name)]
    if fields:
        problems.append(f"fill_mismatch:{when}:{','.join(fields)}")
    return problems


def walk_sleeve(
    label: str, asset: str, start_cash: Any, rows: Sequence[PaperFill], costs: Costs
) -> SleeveWalk:
    """Replay one sleeve from its starting cash and its fills in order, checking every fill on the way."""
    times = tuple(row.fill_time for row in rows)
    cash = _decimal(start_cash)
    if cash is None:
        return SleeveWalk(asset, times, (), (_cut(f"sleeve_invalid:{label}:{start_cash!r}"),), ())
    try:
        sleeve = Sleeve(asset, cash)
    except ValueError as error:
        return SleeveWalk(asset, times, (), (_cut(f"sleeve_invalid:{label}:{error}"),), ())
    problems: list[str] = []
    fills: list[Fill] = []
    for row in rows:
        try:
            fills.append(store.as_fill(row))
        except (TypeError, ValueError) as error:
            problems.append(_cut(f"replay_failed:{label}:{row.fill_time.isoformat()}:{error}"))
            break
    else:
        try:
            replay(asset, sleeve.cash_idr, fills)
        except ValueError as error:
            problems.append(_cut(f"replay_failed:{label}:{error}"))
    states = [sleeve]
    prices: list[PricePoint] = []
    for row, fill in zip(rows, fills, strict=False):
        try:
            after = apply(sleeve, fill)
        except ValueError:
            break  # reported as replay_failed; the fills after it cannot be checked
        when = f"{label}:{row.fill_time.isoformat()}"
        if row.cash_before_idr != sleeve.cash_idr:
            problems.append(f"cash_before_mismatch:{when}:{row.cash_before_idr}!={sleeve.cash_idr}")
        if row.cash_after_idr != after.cash_idr:
            problems.append(f"cash_after_mismatch:{when}:{row.cash_after_idr}!={after.cash_idr}")
        problems += _fill_problems(when, row, sleeve, costs)
        prices.append(PricePoint(asset, row.fill_time, "open", row.price_usdt, row.usdt_idr, row.fill_time))
        states.append(after)
        sleeve = after
    return SleeveWalk(asset, times, tuple(states), tuple(problems), tuple(prices))


def _mark_price(entry: Mapping[str, Any]) -> tuple[datetime, Decimal, Decimal, Decimal] | None:
    minute = _moment(entry.get("minute"))
    price_usdt = _decimal(entry.get("price_usdt"))
    usdt_idr = _decimal(entry.get("usdt_idr"))
    mid = _decimal(entry.get("mid_idr"))
    if minute is None or price_usdt is None or usdt_idr is None or mid is None:
        return None
    return minute, price_usdt, usdt_idr, mid


def check_mark(
    account: str,
    walks: Mapping[str, SleeveWalk],
    initial_cash_idr: Decimal,
    mark: PaperEquity,
    costs: Costs,
    max_age: timedelta,
) -> MarkCheck:
    """Recompute one hourly mark from the sleeves replayed up to its time and the prices in ``positions``.

    An account without sleeves (the cash benchmark) is worth its initial cash. A holding sleeve needs a price
    from a minute before the mark: the last minute, or an older one within ``max_age`` (prices.mark_quote).
    """
    label = f"{account}:{mark.ts.isoformat()}"
    positions: Mapping[str, Any] = mark.positions if isinstance(mark.positions, Mapping) else {}
    problems: list[str] = []
    prices: list[PricePoint] = []
    fields: list[str] = []
    cash = initial_cash_idr if not walks else Decimal(0)
    market = liquid = Decimal(0)
    values_known = True  # False when a sleeve value cannot be recomputed: only the cash total is compared
    unexpected = sorted(set(positions) ^ set(walks))
    if unexpected:
        problems.append(f"mark_positions_mismatch:{label}:{','.join(unexpected)}")
    last = mark.ts - MINUTE
    for asset in sorted(walks):
        sleeve = walks[asset].at(mark.ts)
        if sleeve is None:
            return MarkCheck((), (), verified=False)
        raw = positions.get(asset)
        entry: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        cash += sleeve.cash_idr
        if _decimal(entry.get("cash_idr")) != sleeve.cash_idr:
            fields.append(f"{asset}.cash_idr")
        if _decimal(entry.get("quantity")) != sleeve.quantity:
            fields.append(f"{asset}.quantity")
        if not sleeve.holding:
            continue
        price = _mark_price(entry)
        if price is None:
            problems.append(f"mark_price_missing:{label}:{asset}")
            values_known = False
            continue
        minute, price_usdt, usdt_idr, mid = price
        if mid != mid_price(price_usdt, usdt_idr):
            problems.append(f"mark_price_mismatch:{label}:{asset}")
        if not last - max_age <= minute <= last:
            problems.append(f"mark_minute_invalid:{label}:{asset}:{minute.isoformat()}")
        try:
            value = market_value(sleeve.quantity, mid)
            exit_value = liquidation_value(sleeve.quantity, mid, costs)
        except ValueError:
            problems.append(f"mark_price_invalid:{label}:{asset}")
            values_known = False
            continue
        if _decimal(entry.get("value_idr")) != value:
            fields.append(f"{asset}.value_idr")
        if _decimal(entry.get("liquidation_idr")) != exit_value:
            fields.append(f"{asset}.liquidation_idr")
        market += value
        liquid += exit_value
        prices.append(PricePoint(asset, minute, "close", price_usdt, usdt_idr, last - max_age))
    expected = [("cash_idr", cash)]
    if values_known:
        expected += [("market_value_idr", cash + market), ("liquidation_value_idr", cash + liquid)]
    fields = [name for name, value in expected if getattr(mark, name) != value] + fields
    if fields:
        problems.append(f"mark_mismatch:{label}:{','.join(fields)}")
    return MarkCheck(tuple(problems), tuple(prices), verified=True)


async def _candles_at(
    session: AsyncSession, market_id: int, minutes: Iterable[datetime]
) -> dict[datetime, tuple[float, float]]:
    """(open, close) of the 1m candles of one market that open at these minutes."""
    ordered = sorted(set(minutes))
    found: dict[datetime, tuple[float, float]] = {}
    for start in range(0, len(ordered), _BATCH):
        rows = (
            await session.execute(
                select(candles.c.open_time, candles.c.open, candles.c.close).where(
                    candles.c.market_id == market_id,
                    candles.c.timeframe == Timeframe.M1.value,
                    candles.c.open_time.in_(ordered[start : start + _BATCH]),
                )
            )
        ).all()
        found.update({row.open_time: (float(row.open), float(row.close)) for row in rows})
    return found


async def _fx_close_seen(
    session: AsyncSession, fx_market_id: int, oldest: datetime, before: datetime, rate: Decimal
) -> bool:
    """True when a USDT/IDR minute from ``oldest`` up to ``before`` closed at ``rate``: the older minute a
    mark falls back to when its own minute has no USDT/IDR candle (prices.mark_quote)."""
    row = (
        await session.execute(
            select(candles.c.open_time)
            .where(
                candles.c.market_id == fx_market_id,
                candles.c.timeframe == Timeframe.M1.value,
                candles.c.open_time >= oldest,
                candles.c.open_time < before,
                candles.c.close == float(rate),
            )
            .limit(1)
        )
    ).first()
    return row is not None


async def _revised_prices(session: AsyncSession, points: Iterable[PricePoint]) -> tuple[list[str], int]:
    """Compare stored fill and mark prices with the 1m candles in the database now."""
    unique = sorted(set(points), key=lambda p: (p.asset, p.minute, p.kind, p.fx_oldest))
    if not unique:
        return [], 0
    ids = await market_ids(session, sorted({p.asset for p in unique}))
    fx = await fx_market(session)
    by_asset: dict[str, set[datetime]] = defaultdict(set)
    for point in unique:
        by_asset[point.asset].add(point.minute)
    asset_candles = {
        asset: await _candles_at(session, ids[asset].usdt, minutes)
        for asset, minutes in sorted(by_asset.items())
        if asset in ids
    }
    fx_candles = (
        await _candles_at(session, fx.market_id, {p.minute for p in unique}) if fx is not None else {}
    )
    problems: list[str] = []
    for point in unique:
        when = point.minute.isoformat()
        column = 0 if point.kind == "open" else 1
        symbol = f"{point.asset}USDT"
        if point.asset not in ids:
            problems.append(f"market_missing:{symbol}")
        else:
            row = asset_candles[point.asset].get(point.minute)
            if row is None:
                problems.append(f"data_revised:{symbol}:{when}:{point.kind}:missing")
            elif to_decimal(row[column]) != point.price_usdt:
                stored = to_decimal(row[column])
                problems.append(f"data_revised:{symbol}:{when}:{point.kind}:{point.price_usdt}!={stored}")
        if fx is None:
            problems.append(f"market_missing:{FX_SYMBOL}")
            continue
        rate = fx_candles.get(point.minute)
        if rate is not None and to_decimal(rate[column]) == point.usdt_idr:
            continue
        if point.fx_oldest < point.minute and await _fx_close_seen(
            session, fx.market_id, point.fx_oldest, point.minute, point.usdt_idr
        ):
            continue
        detail = "missing" if rate is None else f"{point.usdt_idr}!={to_decimal(rate[column])}"
        problems.append(f"data_revised:{FX_SYMBOL}:{when}:{point.kind}:{detail}")
    return problems, len(unique)


def _account_summary(
    account: PaperAccount, walks: Mapping[str, SleeveWalk], marks: Sequence[PaperEquity], t0: datetime
) -> dict[str, Any]:
    complete = all(walk.complete for walk in walks.values())
    finals = {asset: walk.states[-1] for asset, walk in walks.items() if walk.states}
    cash = account.initial_cash_idr if not walks else sum((s.cash_idr for s in finals.values()), Decimal(0))
    hourly = [m.ts for m in marks if m.ts >= t0 and (m.ts - t0) % HOUR == timedelta(0)]
    return {
        "fills": sum(len(walk.fill_times) for walk in walks.values()),
        "marks": len(marks),
        "last_mark": marks[-1].ts.isoformat() if marks else None,
        # Hours between T0 and the last mark without one: the engine gave the hour up (no price for 6 hours).
        "missing_hours": (hourly[-1] - t0) // HOUR + 1 - len(hourly) if hourly else 0,
        "cash_idr": str(cash) if complete else None,
        "quantities": {a: str(s.quantity) for a, s in sorted(finals.items()) if s.holding}
        if complete
        else None,
    }


async def check_accounting(session: AsyncSession, run_id: uuid.UUID) -> CheckResult:
    """H1 over the whole run: fills, cash chains and hourly marks, and the candles behind their prices."""
    loaded = await _load(session, run_id)
    if isinstance(loaded, CheckResult):
        return loaded
    run, config = loaded
    costs = config.cost_model()
    max_age = timedelta(seconds=config.mark_max_age_s)
    accounts = await store.accounts(session, run.id)
    by_sleeve: dict[tuple[uuid.UUID, str], list[PaperFill]] = defaultdict(list)
    for row in await store.run_fills(session, run.id):
        by_sleeve[(row.account_id, row.asset)].append(row)
    problems: list[str] = []
    points: set[PricePoint] = set()
    summary: dict[str, Any] = {}
    fills = marks = unverified = 0
    for account in accounts:
        walks: dict[str, SleeveWalk] = {}
        for asset in sorted(account.sleeves):
            rows = by_sleeve.pop((account.id, asset), [])
            walk = walk_sleeve(f"{account.code}:{asset}", asset, account.sleeves[asset], rows, costs)
            walks[asset] = walk
            problems += walk.problems
            points.update(walk.prices)
            fills += len(rows)
        equity = await store.equity(session, account.id)
        for mark in equity:
            result = check_mark(account.code, walks, account.initial_cash_idr, mark, costs, max_age)
            problems += result.problems
            points.update(result.prices)
            marks += 1
            unverified += not result.verified
        summary[account.code] = _account_summary(account, walks, equity, run.t0)
    codes = {account.id: account.code for account in accounts}
    for (account_id, asset), rows in sorted(by_sleeve.items()):
        owner = codes.get(account_id, str(account_id))
        problems += [f"fill_unknown_sleeve:{owner}:{asset}:{row.fill_time.isoformat()}" for row in rows]
        fills += len(rows)
    revised, prices = await _revised_prices(session, points)
    problems += revised
    metrics = {
        "accounts": len(accounts),
        "fills": fills,
        "marks": marks,
        "marks_unverified": unverified,
        "prices_checked": prices,
        "by_account": summary,
    }
    return _result(problems, metrics)


# --- H2 decisions -----------------------------------------------------------------------------------------


def _changed_timeframes(stored: Mapping[str, Any], rebuilt: Features) -> str:
    """The feature timeframes whose newest-candle values differ: where the inputs changed."""
    before = stored.get("timeframes")
    before = before if isinstance(before, Mapping) else {}
    after = rebuilt.as_json()["timeframes"]
    changed = [tf.value for tf in FEATURE_TIMEFRAMES if before.get(tf.value) != after.get(tf.value)]
    return ",".join(changed) or "history"


def _hash_problems(run: PaperRun, config: RunConfig) -> tuple[list[str], dict[str, Any]]:
    problems: list[str] = []
    try:
        code: str | None = code_hash(config.frozen_modules)
    except (ImportError, OSError) as error:
        code = None
        problems.append(_cut(f"code_unreadable:{type(error).__name__}:{error}"))
    found = config_hash(config)
    if code is not None and code != run.code_sha256:
        problems.append(f"code_changed:{_short(run.code_sha256)}!={_short(code)}")
    if found != run.config_sha256:
        problems.append(f"config_changed:{_short(run.config_sha256)}!={_short(found)}")
    metrics = {
        "code_sha256": {"frozen": run.code_sha256, "current": code},
        "config_sha256": {"frozen": run.config_sha256, "current": found},
    }
    return problems, metrics


async def _replay_decision(
    session: AsyncSession,
    config: RunConfig,
    decision: PaperDecision,
    market: MarketIds,
    sleeve_fills: Sequence[PaperFill],
) -> list[str]:
    label = f"{decision.asset}:{decision.decision_time.isoformat()}"
    # The engine decided with the fills it had: all fills of the sleeve made before it processed the
    # decision. A fill is made at least a minute after its fill time, and a decision waits while a fill
    # of its sleeve is pending, so those are exactly the fills with fill_time < processed_at.
    before = [row for row in sleeve_fills if row.fill_time < decision.processed_at]
    state = sleeve_state(before, decision.decision_time, await store.decision_times_of(session, before))
    features = await build_features(
        session,
        market.usdt,
        decision.asset,
        decision.decision_time,
        config.strategy,
        entry_time=state.entry_fill_at,
    )
    reason = decision.reasons[0] if decision.reasons else ""
    if decision.action == SKIP:
        if reason != DATA_MISSING:
            return [f"skip_unknown:{label}:{reason}"]
        arrived = sorted(set(decision.reasons[1:]) - set(features.missing))
        return [f"data_arrived_late:{label}:{','.join(arrived)}"] if arrived else []
    problems: list[str] = []
    stored_state = decision.checks.get("state") if isinstance(decision.checks, Mapping) else None
    replayed_state = state_json(state)
    if stored_state is not None and stored_state != replayed_state:
        stored = stored_state if isinstance(stored_state, Mapping) else {}
        fields = sorted(k for k in {*stored, *replayed_state} if stored.get(k) != replayed_state.get(k))
        problems.append(f"state_mismatch:{label}:{','.join(fields)}")
    if features.inputs_sha256 != decision.inputs_sha256:
        problems.append(f"inputs_mismatch:{label}:{_changed_timeframes(decision.features, features)}")
    if not features.required_ok:
        problems.append(f"decision_mismatch:{label}:{decision.action}!={SKIP}")
        return problems
    replayed = decide(features.strategy, state, config.strategy, decision.decision_time)
    if replayed.action != decision.action:
        problems.append(f"decision_mismatch:{label}:{decision.action}!={replayed.action}")
    elif list(replayed.reasons) != list(decision.reasons):
        problems.append(f"reasons_mismatch:{label}")
    return problems


async def check_decisions(
    session: AsyncSession, run_id: uuid.UUID, *, since: datetime, until: datetime
) -> CheckResult:
    """H2 for the strategy-account decisions with a decision time in [since, until)."""
    loaded = await _load(session, run_id)
    if isinstance(loaded, CheckResult):
        return loaded
    run, config = loaded
    problems, hashes = _hash_problems(run, config)
    strategy_accounts = {a.id for a in await store.accounts(session, run.id) if a.kind == "strategy"}
    rows = [
        d
        for d in await store.decisions(session, run.id, since=since, until=until)
        if d.account_id in strategy_accounts
    ]
    ids = await market_ids(session, sorted({d.asset for d in rows}))
    sleeve_fills: dict[tuple[uuid.UUID, str], list[PaperFill]] = {}
    actions: Counter[str] = Counter()
    skips: Counter[str] = Counter()
    initial = not_replayed = checked = mismatches = 0
    for decision in rows:
        label = f"{decision.asset}:{decision.decision_time.isoformat()}"
        reason = decision.reasons[0] if decision.reasons else ""
        actions[decision.action] += 1
        if decision.action == SKIP:
            skips[reason] += 1
        if decision.code_sha256 != run.code_sha256:
            problems.append(f"decision_code_mismatch:{label}:{_short(decision.code_sha256)}")
        if decision.action == SKIP and reason in NOT_REPLAYED:
            not_replayed += 1
            continue
        if INITIAL in decision.reasons:
            initial += 1
            if decision.action != ENTER or decision.decision_time != run.t0:
                problems.append(f"initial_mismatch:{label}:{decision.action}")
            continue
        found: list[str]
        if decision.strategy != config.strategy.name:
            found = [f"strategy_mismatch:{label}:{decision.strategy}"]
        elif decision.asset not in ids:
            found = [f"market_missing:{decision.asset}USDT"]
        else:
            key = (decision.account_id, decision.asset)
            if key not in sleeve_fills:
                sleeve_fills[key] = await store.fills(session, decision.account_id, asset=decision.asset)
            found = await _replay_decision(session, config, decision, ids[decision.asset], sleeve_fills[key])
            checked += 1
        mismatches += bool(found)
        problems += found
    metrics = {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "decisions": len(rows),
        "actions": dict(sorted(actions.items())),
        "skips": dict(sorted(skips.items())),
        "initial": initial,
        "not_replayed": not_replayed,
        "checked": checked,
        "mismatches": mismatches,
        **hashes,
    }
    return _result(problems, metrics)


# --- H3 look-ahead ----------------------------------------------------------------------------------------


async def check_look_ahead(session: AsyncSession, run_id: uuid.UUID) -> CheckResult:
    """H3 over the whole run and every account."""
    loaded = await _load(session, run_id)
    if isinstance(loaded, CheckResult):
        return loaded
    run, _config = loaded
    codes = {a.id: a.code for a in await store.accounts(session, run.id)}
    decisions = (
        await session.execute(
            select(
                PaperDecision.id,
                PaperDecision.account_id,
                PaperDecision.asset,
                PaperDecision.decision_time,
                PaperDecision.processed_at,
                PaperDecision.data_cutoff,
                PaperDecision.action,
            )
            .where(PaperDecision.run_id == run.id)
            .order_by(PaperDecision.decision_time, PaperDecision.asset)
        )
    ).all()
    fills = await store.run_fills(session, run.id)
    problems: list[str] = []
    for d in decisions:
        label = f"{codes.get(d.account_id, d.account_id)}:{d.asset}:{d.decision_time.isoformat()}"
        if d.data_cutoff is not None and d.data_cutoff > d.decision_time:
            problems.append(f"data_after_decision:{label}:{d.data_cutoff.isoformat()}")
        if d.processed_at < d.decision_time:
            problems.append(f"processed_before_decision:{label}:{d.processed_at.isoformat()}")
    by_id = {d.id: d for d in decisions}
    for fill in fills:
        label = f"{codes.get(fill.account_id, fill.account_id)}:{fill.asset}:{fill.fill_time.isoformat()}"
        if fill.fill_time < run.t0:
            problems.append(f"fill_before_t0:{label}")
        decision = by_id.get(fill.decision_id)
        if decision is None:
            problems.append(f"fill_without_decision:{label}")
            continue
        if fill.fill_time <= decision.processed_at:
            problems.append(f"fill_not_after_decision:{label}:{decision.processed_at.isoformat()}")
        elif fill.fill_time != next_minute(decision.processed_at):
            problems.append(f"fill_minute_mismatch:{label}:{next_minute(decision.processed_at).isoformat()}")
        same_sleeve = (fill.account_id, fill.asset) == (decision.account_id, decision.asset)
        if not same_sleeve or fill.side != SIDES.get(decision.action):
            problems.append(f"fill_decision_mismatch:{label}:{decision.action}")
    metrics = {
        "decisions": len(decisions),
        "decisions_with_cutoff": sum(d.data_cutoff is not None for d in decisions),
        "fills": len(fills),
    }
    return _result(problems, metrics)


# --- H4 data ----------------------------------------------------------------------------------------------


def stale_timeframes(features: Mapping[str, Any], decision_time: datetime) -> list[str]:
    """Feature timeframes whose newest candle was not the last one closed at the decision time."""
    frames = features.get("timeframes")
    frames = frames if isinstance(frames, Mapping) else {}
    decision_ms = dt_to_ms(decision_time)
    stale: list[str] = []
    for timeframe in FEATURE_TIMEFRAMES:
        values = frames.get(timeframe.value)
        opened = _moment(values.get("open_time")) if isinstance(values, Mapping) else None
        if opened is None or dt_to_ms(opened) != last_closed_open_time(decision_ms, timeframe):
            stale.append(timeframe.value)
    return stale


async def _minute_open_times(
    session: AsyncSession, market_id: int, since: datetime, until: datetime
) -> list[datetime]:
    first, end = minute_ceil(since), minute_floor(until)
    if end <= first:
        return []
    rows = await session.execute(
        select(candles.c.open_time)
        .where(
            candles.c.market_id == market_id,
            candles.c.timeframe == Timeframe.M1.value,
            candles.c.open_time >= first,
            candles.c.open_time < end,
        )
        .order_by(candles.c.open_time)
    )
    return list(rows.scalars())


async def check_data(
    session: AsyncSession, run_id: uuid.UUID, *, since: datetime, until: datetime
) -> CheckResult:
    """H4 over [since, until), clipped to the run's [T0, t_end)."""
    loaded = await _load(session, run_id)
    if isinstance(loaded, CheckResult):
        return loaded
    run, config = loaded
    start, end = max(since, run.t0), min(until, run.t_end)
    threshold = config.criteria.min_candle_completeness_pct
    assets = list(run.assets or [])
    ids = await market_ids(session, assets)
    fx = await fx_market(session)
    series = [(f"{asset}USDT", ids[asset].usdt if asset in ids else None) for asset in assets]
    series.append((FX_SYMBOL, None if fx is None else fx.market_id))
    problems: list[str] = []
    markets: dict[str, Any] = {}
    for symbol, market_id in series:
        if market_id is None:
            problems.append(f"market_missing:{symbol}")
            continue
        found = minute_completeness(start, end, await _minute_open_times(session, market_id, start, end))
        markets[symbol] = found.as_json()
        pct = found.pct
        if pct is not None and pct < threshold:
            problems.append(f"candles_incomplete:{symbol}:{pct:.3f}<{threshold}")
    strategy_accounts = {a.id for a in await store.accounts(session, run.id) if a.kind == "strategy"}
    decided = [
        d
        for d in await store.decisions(session, run.id, since=start, until=end)
        if d.account_id in strategy_accounts and d.action != SKIP and INITIAL not in d.reasons
    ]
    stale: Counter[str] = Counter()
    required = {tf.value for tf in REQUIRED_TIMEFRAMES}
    for decision in decided:
        features = decision.features if isinstance(decision.features, Mapping) else {}
        for timeframe in stale_timeframes(features, decision.decision_time):
            stale[timeframe] += 1
            if timeframe in required:
                problems.append(
                    f"stale_data:{decision.asset}:{decision.decision_time.isoformat()}:{timeframe}"
                )
    metrics = {
        "since": start.isoformat(),
        "until": end.isoformat(),
        "threshold_pct": threshold,
        "markets": markets,
        "decisions": len(decided),
        # Decisions whose newest candle of a timeframe was not the last closed one. Only 4h and 1d decide
        # (a problem); the other timeframes are stored features and only counted.
        "stale_timeframes": {tf.value: stale[tf.value] for tf in FEATURE_TIMEFRAMES},
    }
    return _result(problems, metrics)


# --- coverage (evidence gate) -----------------------------------------------------------------------------


def decision_status(
    decision: Any, moment: datetime, now: datetime, *, grace: timedelta, late_after_s: float
) -> str:
    """on_time, late, skip:<reason>, missing, or pending (no decision yet within the data grace period).

    ``decision`` is None or has ``action``, ``reasons`` and ``late_s`` (a PaperDecision or a row)."""
    if decision is None:
        return PENDING if now - moment < grace else MISSING
    if decision.action == SKIP:
        return f"skip:{decision.reasons[0] if decision.reasons else 'unknown'}"
    return ON_TIME if decision.late_s <= late_after_s else LATE


def coverage_summary(statuses: Iterable[str]) -> dict[str, Any]:
    """Counts per status, and on-time decisions as a percentage of the scheduled ones that are due."""
    counts = Counter(statuses)
    scheduled = sum(counts.values())
    due = scheduled - counts[PENDING]
    return {
        "scheduled": scheduled,
        "due": due,
        "on_time": counts[ON_TIME],
        "late": counts[LATE],
        "skipped": {s.removeprefix("skip:"): n for s, n in sorted(counts.items()) if s.startswith("skip:")},
        "missing": counts[MISSING],
        "pending": counts[PENDING],
        "coverage_pct": counts[ON_TIME] / due * 100 if due else None,
    }


async def check_coverage(session: AsyncSession, run_id: uuid.UUID, *, now: datetime) -> CheckResult:
    """Decision coverage of the strategy account (utama, the account the engine decides for) from T0 to
    ``now``, with the last 24 hours and every asset apart."""
    loaded = await _load(session, run_id)
    if isinstance(loaded, CheckResult):
        return loaded
    run, config = loaded
    step = _decision_step(config)
    times = schedule(run.t0, run.t_end, now, step)
    account = next((a for a in await store.accounts(session, run.id) if a.code == UTAMA), None)
    rows: Sequence[Any] = []
    if account is not None:
        rows = (
            await session.execute(
                select(
                    PaperDecision.asset,
                    PaperDecision.decision_time,
                    PaperDecision.action,
                    PaperDecision.reasons,
                    PaperDecision.late_s,
                ).where(PaperDecision.run_id == run.id, PaperDecision.account_id == account.id)
            )
        ).all()
    found = {(row.asset, row.decision_time): row for row in rows}
    grace = timedelta(seconds=config.data_grace_s)
    statuses: list[str] = []
    recent: list[str] = []
    per_asset: dict[str, list[str]] = defaultdict(list)
    missing: list[str] = []
    for asset in sorted(run.assets or []):
        for moment in times:
            status = decision_status(
                found.get((asset, moment)), moment, now, grace=grace, late_after_s=config.late_after_s
            )
            statuses.append(status)
            per_asset[asset].append(status)
            if moment > now - DAY:
                recent.append(status)
            if status == MISSING:
                missing.append(f"{asset}@{moment.isoformat()}")
    problems: list[str] = []
    for row in rows:
        initial = row.decision_time == run.t0 and INITIAL in row.reasons
        if not initial and not on_schedule(row.decision_time, run.t0, run.t_end, step):
            problems.append(f"decision_unscheduled:{row.asset}:{row.decision_time.isoformat()}")
    summary = coverage_summary(statuses)
    threshold = config.criteria.min_decision_coverage_pct
    pct = summary["coverage_pct"]
    if pct is not None and pct < threshold:
        problems.append(f"coverage_low:{pct:.2f}<{threshold}")
    metrics = {
        **summary,
        "threshold_pct": threshold,
        "late_after_s": config.late_after_s,
        "last_24h": coverage_summary(recent),
        "by_asset": {asset: coverage_summary(found_statuses) for asset, found_statuses in per_asset.items()},
        "missing_times": missing[:20],
    }
    return _result(problems, metrics)


# --- daily ------------------------------------------------------------------------------------------------


async def daily_check(session: AsyncSession, run_id: uuid.UUID, *, now: datetime) -> CheckResult:
    """The daily checks of IMPLEMENTATION_PLAN.md §3: decisions and 1m data over the last 24 hours (the data
    window ends DATA_DELAY before ``now``, so the newest minutes have been stored), accounting, look-ahead
    and coverage over the whole run. A check that raises becomes a "check_error" problem; the others run."""
    data_until = now - DATA_DELAY
    checks: list[tuple[str, Callable[[], Awaitable[CheckResult]]]] = [
        ("accounting", lambda: check_accounting(session, run_id)),
        ("decisions", lambda: check_decisions(session, run_id, since=now - DAY, until=now)),
        ("look_ahead", lambda: check_look_ahead(session, run_id)),
        ("data", lambda: check_data(session, run_id, since=data_until - DAY, until=data_until)),
        ("coverage", lambda: check_coverage(session, run_id, now=now)),
    ]
    results: dict[str, CheckResult] = {}
    for name, run_check in checks:
        try:
            results[name] = await run_check()
        except Exception as exc:
            await session.rollback()
            results[name] = _result([_cut(f"check_error:{name}:{type(exc).__name__}: {exc}")], {})
    return merge_results(results)

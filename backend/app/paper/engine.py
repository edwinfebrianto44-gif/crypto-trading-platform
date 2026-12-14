"""The paper trading engine (docs/paper-trading/BLUEPRINT.md §3 to §6, §9, §12). Virtual money only.

``step()`` is called every few seconds and is safe to repeat: every write is idempotent and every part
(start, decisions, fills, hourly marks, closing) catches up after downtime in time order.

- Start at T0: create the strategy account and the benchmarks, and an initial ``enter`` decision for every
  sleeve. Fills happen at the open of the first minute after the decision was processed.
- Decisions every 4h close for the strategy account only. After downtime, the older missed decision
  times are recorded as ``skip`` (superseded) and only the newest is decided, with the data of that time;
  its fill uses the price when it was processed, so downtime has a cost as it would in reality.
- A decision waits up to ``data_grace_s`` for its 4h and 1d candles, then becomes ``skip`` (data_missing).
- A fill waits up to ``fill_timeout_s`` for both 1m candles of its minute, then is cancelled (an event).
- Hourly marks per account: cash plus holdings at the last minute's close, and the liquidation value
  after exit costs.
- Nothing runs when the frozen code or configuration hash differs (one incident event per hash).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import TYPE_CHECKING, Any

import structlog

from app.market.timeframes import Timeframe
from app.models import PaperAccount, PaperDecision, PaperFill, PaperRun
from app.paper import store
from app.paper.accounts import (
    CENT,
    Sleeve,
    apply,
    buy_with_cash,
    liquidation_value,
    market_value,
    replay,
    sell_all,
)
from app.paper.config import CASH, EQUAL_WEIGHT, UTAMA, RunConfig, code_hash, config_hash
from app.paper.features import build_features
from app.paper.prices import MarketIds, mark_quote, market_ids
from app.paper.prices import fill_quote as quote_for_fill
from app.paper.strategy import ENTER, EXIT, SKIP, SleeveState, decide
from app.repositories.market import fx_market

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock

log = structlog.get_logger(__name__)

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
MARK_DELAY = timedelta(minutes=2)  # the last minute's candles are stored a few seconds after it closes
MARK_EXACT_WAIT = timedelta(minutes=30)  # before falling back to an older minute
MARK_GIVE_UP = timedelta(hours=6)  # an hour without any price is left without a mark
CLOSE_GRACE = timedelta(hours=6)
INITIAL = "initial_allocation"
BUY_AND_HOLD = "buy_and_hold"


@dataclass(frozen=True, slots=True)
class Notice:
    """Something to tell the user; ``key`` makes the Telegram message idempotent."""

    kind: str  # started, trade, incident, closed
    key: str
    data: dict[str, Any] = field(default_factory=dict)


def next_minute(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0) + MINUTE


def decision_times(after: datetime, now: datetime, end: datetime, step: timedelta) -> list[datetime]:
    """Schedule points after ``after`` up to ``now``, before ``end``."""
    times: list[datetime] = []
    moment = after + step
    while moment <= now and moment < end:
        times.append(moment)
        moment += step
    return times


def sleeve_state(
    rows: list[PaperFill], at: datetime, decided_at: Mapping[uuid.UUID, datetime] | None = None
) -> SleeveState:
    """State of one sleeve before the decision at ``at``. ``decided_at`` maps a fill's decision ID to its
    decision time; without it (or for an unknown ID) the fill time is used."""
    times = decided_at or {}

    def decided(row: PaperFill) -> datetime:
        return times.get(row.decision_id, row.fill_time)

    holding = bool(rows) and rows[-1].side == "buy"
    buys = [r for r in rows if r.side == "buy"]
    sells = [r for r in rows if r.side == "sell"]
    return SleeveState(
        holding=holding,
        last_entry_at=decided(buys[-1]) if buys else None,
        last_exit_at=decided(sells[-1]) if sells else None,
        entries_last_24h=sum(1 for r in buys if decided(r) > at - timedelta(hours=24)),
        entry_fill_at=buys[-1].fill_time if buys else None,
    )


def account_plan(run: PaperRun, config: RunConfig) -> list[dict[str, Any]]:
    """The strategy account and the benchmarks with their starting cash per sleeve."""
    assets = list(run.assets or [])
    capital = config.capital
    per_asset = (capital / len(assets)).quantize(CENT, rounding=ROUND_DOWN)
    sleeves = {asset: str(per_asset) for asset in assets}
    if assets:
        sleeves[assets[-1]] = str(capital - per_asset * (len(assets) - 1))
    plan: list[dict[str, Any]] = [
        {"code": UTAMA, "kind": "strategy", "strategy": config.strategy.name, "sleeves": sleeves},
        {"code": EQUAL_WEIGHT, "kind": "benchmark", "strategy": BUY_AND_HOLD, "sleeves": dict(sleeves)},
    ]
    for asset in config.benchmark_assets:
        plan.append(
            {
                "code": f"bh_{asset.lower()}",
                "kind": "benchmark",
                "strategy": BUY_AND_HOLD,
                "sleeves": {asset: str(capital)},
            }
        )
    plan.append({"code": CASH, "kind": "benchmark", "strategy": "cash", "sleeves": {}})
    return plan


class PaperEngine:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        *,
        code_sha256: str | None = None,
        beat: Callable[[], None] = lambda: None,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._code = code_sha256 or code_hash()
        # Called during long catch-ups so the service watchdog sees progress.
        self._beat = beat

    @property
    def code_sha256(self) -> str:
        return self._code

    async def step(self) -> list[Notice]:
        now = self._clock.now()
        async with self._sessions() as session:
            run = await store.active_run(session)
        if run is None:
            return []
        config = RunConfig.from_dict(run.config)
        if run.code_sha256 != self._code or config_hash(config) != run.config_sha256:
            return await self._blocked(run, config, now)
        notices: list[Notice] = []
        if run.status == "frozen":
            if now < run.t0:
                return []
            notices += await self._start(run.id, config, now)
        # Fills first: after downtime a decision taken before the outage is filled before the next decision,
        # which needs the sleeve's real state.
        notices += await self._fill(run.id, config, now)
        notices += await self._decide(run.id, config, now)
        await self._mark(run.id, config, now)
        notices += await self._close(run.id, now)
        return notices

    # --- guard ----------------------------------------------------------------------------------------

    async def _blocked(self, run: PaperRun, config: RunConfig, now: datetime) -> list[Notice]:
        details = {
            "reason": "frozen_hash_mismatch",
            "code_expected": run.code_sha256,
            "code_found": self._code,
            "config_expected": run.config_sha256,
            "config_found": config_hash(config),
        }
        async with self._sessions() as session, session.begin():
            seen = [
                e
                for e in await store.events(session, run.id, kind="incident")
                if e.details.get("reason") == "frozen_hash_mismatch"
                and e.details.get("code_found") == self._code
            ]
            if seen:
                return []
            await store.add_event(session, run.id, "incident", at=now, details=details)
        log.error("paper trading blocked: frozen code or configuration changed", **details)
        return [Notice("incident", f"{run.id}:hash:{self._code}", details)]

    # --- start ----------------------------------------------------------------------------------------

    async def _start(self, run_id: uuid.UUID, config: RunConfig, now: datetime) -> list[Notice]:
        async with self._sessions() as session, session.begin():
            run = await session.get(PaperRun, run_id, with_for_update=True)
            if run is None or run.status != "frozen":
                return []
            needed = sorted({*(run.assets or []), *config.benchmark_assets})
            ids = await market_ids(session, needed)
            missing = [asset for asset in needed if asset not in ids]
            fx_missing = await fx_market(session) is None
            if missing or fx_missing:
                details = {"reason": "markets_missing", "assets": missing, "fx_missing": fx_missing}
                if not [
                    e for e in await store.events(session, run.id, kind="incident") if e.details == details
                ]:
                    await store.add_event(session, run.id, "incident", at=now, details=details)
                    return [Notice("incident", f"{run.id}:markets", details)]
                return []
            fill_due = next_minute(now)
            for plan in account_plan(run, config):
                account = PaperAccount(
                    run_id=run.id,
                    code=plan["code"],
                    kind=plan["kind"],
                    strategy=plan["strategy"],
                    initial_cash_idr=config.capital,
                    sleeves=plan["sleeves"],
                )
                session.add(account)
                await session.flush()
                for asset in plan["sleeves"]:
                    await store.insert_decision(
                        session,
                        run_id=run.id,
                        account_id=account.id,
                        asset=asset,
                        decision_time=run.t0,
                        processed_at=now,
                        late_s=(now - run.t0).total_seconds(),
                        action=ENTER,
                        reasons=[INITIAL],
                        checks={},
                        features={},
                        code_sha256=self._code,
                        strategy=plan["strategy"],
                        fill_due_at=fill_due,
                    )
            run.status = "running"
            run.started_at = now
            await store.add_event(
                session, run.id, "started", at=now, details={"fill_minute": fill_due.isoformat()}
            )
        log.info("paper trading started", run=str(run_id), fill_minute=fill_due.isoformat())
        return []

    # --- decisions ------------------------------------------------------------------------------------

    async def _decide(self, run_id: uuid.UUID, config: RunConfig, now: datetime) -> list[Notice]:
        async with self._sessions() as session:
            run = await session.get(PaperRun, run_id)
            if run is None or run.status != "running":
                return []
            account = next((a for a in await store.accounts(session, run.id) if a.code == UTAMA), None)
            ids = await market_ids(session, list(run.assets or []))
        if account is None:
            return []
        step = timedelta(milliseconds=Timeframe(config.decision_timeframe).duration_ms)
        for asset in run.assets or []:
            if asset not in ids:
                continue
            self._beat()
            async with self._sessions() as session, session.begin():
                await self._decide_asset(session, run, account, ids[asset], config, now, step)
        return []

    async def _decide_asset(
        self,
        session: AsyncSession,
        run: PaperRun,
        account: PaperAccount,
        ids: MarketIds,
        config: RunConfig,
        now: datetime,
        step: timedelta,
    ) -> None:
        asset = ids.asset
        last = await store.last_decision_time(session, account.id, asset) or run.t0
        times = decision_times(last, now, run.t_end, step)
        if not times:
            return
        latest = times[-1]
        common = {
            "run_id": run.id,
            "account_id": account.id,
            "asset": asset,
            "processed_at": now,
            "code_sha256": self._code,
            "strategy": config.strategy.name,
        }
        for moment in times[:-1]:
            await store.insert_decision(
                session,
                **common,
                decision_time=moment,
                late_s=(now - moment).total_seconds(),
                action=SKIP,
                reasons=["superseded"],
            )
        waited = now - latest
        grace = timedelta(seconds=config.data_grace_s)
        if await store.has_pending_fill(session, run.id, account.id, asset):
            # The sleeve's state is not known until that fill is made or cancelled (within fill_timeout_s);
            # the decision waits and is marked late, instead of being skipped.
            return
        rows = await store.fills(session, account.id, asset=asset)
        state = sleeve_state(rows, latest, await store.decision_times_of(session, rows))
        features = await build_features(
            session, ids.usdt, asset, latest, config.strategy, entry_time=state.entry_fill_at
        )
        if not features.required_ok:
            if waited < grace:
                return
            await store.insert_decision(
                session,
                **common,
                decision_time=latest,
                late_s=waited.total_seconds(),
                action=SKIP,
                reasons=["data_missing", *features.missing],
                features=features.as_json(),
                data_cutoff=features.data_cutoff,
                inputs_sha256=features.inputs_sha256,
            )
            return
        decision = decide(features.strategy, state, config.strategy, latest)
        trades = decision.action in (ENTER, EXIT)
        await store.insert_decision(
            session,
            **common,
            decision_time=latest,
            late_s=waited.total_seconds(),
            action=decision.action,
            reasons=list(decision.reasons),
            checks={**decision.checks, "risk_fraction": decision.risk_fraction, "state": state_json(state)},
            features=features.as_json(),
            data_cutoff=features.data_cutoff,
            inputs_sha256=features.inputs_sha256,
            fill_due_at=next_minute(now) if trades else None,
        )
        if trades:
            log.info("paper decision", asset=asset, action=decision.action, reasons=list(decision.reasons))

    # --- fills ----------------------------------------------------------------------------------------

    async def _fill(self, run_id: uuid.UUID, config: RunConfig, now: datetime) -> list[Notice]:
        async with self._sessions() as session:
            run = await session.get(PaperRun, run_id)
            if run is None or run.status != "running":
                return []
            pending = await store.pending_fills(session, run.id)
            if not pending:
                return []
            fx = await fx_market(session)
            account_rows = {a.id: a for a in await store.accounts(session, run.id)}
            ids = await market_ids(session, sorted({d.asset for d in pending}))
        if fx is None:
            return []
        notices: list[Notice] = []
        initial_done = False
        for decision in pending:
            account = account_rows[decision.account_id]
            async with self._sessions() as session, session.begin():
                notice = await self._fill_one(session, run, account, decision, ids, fx.market_id, config, now)
            if notice is None:
                continue
            if notice.kind == "trade" and notice.data.get("initial"):
                initial_done = True  # listed in the started message instead
            elif notice.kind != "filled":
                notices.append(notice)
        if initial_done:
            notices += await self._started_notice(run_id)
        return notices

    async def _fill_one(
        self,
        session: AsyncSession,
        run: PaperRun,
        account: PaperAccount,
        decision: PaperDecision,
        ids: dict[str, MarketIds],
        fx_market_id: int,
        config: RunConfig,
        now: datetime,
    ) -> Notice | None:
        minute = decision.fill_due_at
        if minute is None or now < minute + MINUTE:
            return None
        asset = decision.asset
        quote = await quote_for_fill(session, ids[asset], fx_market_id, minute) if asset in ids else None
        if quote is None:
            if now - minute < timedelta(seconds=config.fill_timeout_s):
                return None
            return await self._cancel(session, run, decision, now, "no_price")
        rows = await store.fills(session, account.id, asset=asset)
        sleeve = replay(asset, store.sleeve_cash(account, asset), [store.as_fill(r) for r in rows])
        costs = config.cost_model()
        if decision.action == ENTER:
            if sleeve.holding or sleeve.cash_idr <= 0:
                return await self._cancel(session, run, decision, now, "nothing_to_buy")
            fill = buy_with_cash(sleeve.cash_idr, quote.mid_idr, costs)
        else:
            if not sleeve.holding:
                return await self._cancel(session, run, decision, now, "nothing_to_sell")
            fill = sell_all(sleeve.quantity, quote.mid_idr, costs)
        after: Sleeve = apply(sleeve, fill)
        row = PaperFill(
            run_id=run.id,
            account_id=account.id,
            decision_id=decision.id,
            asset=asset,
            side=fill.side,
            fill_time=minute,
            price_usdt=quote.price_usdt,
            usdt_idr=quote.usdt_idr,
            mid_price_idr=fill.mid_price_idr,
            fill_price_idr=fill.fill_price_idr,
            quantity=fill.quantity,
            gross_idr=fill.gross_idr,
            fee_idr=fill.fee_idr,
            tax_idr=fill.tax_idr,
            slippage_idr=fill.slippage_idr,
            cash_idr=fill.cash_idr,
            cash_before_idr=sleeve.cash_idr,
            cash_after_idr=after.cash_idr,
            idx_price_idr=quote.idx_idr,
        )
        session.add(row)
        await session.flush()
        if account.code != UTAMA:
            return Notice("filled", str(decision.id))
        entry = next((r for r in reversed(rows) if r.side == "buy"), None)
        return Notice("trade", str(decision.id), trade_data(decision, row, entry))

    async def _cancel(
        self, session: AsyncSession, run: PaperRun, decision: PaperDecision, now: datetime, reason: str
    ) -> Notice:
        details = {
            "decision_id": str(decision.id),
            "asset": decision.asset,
            "action": decision.action,
            "fill_minute": None if decision.fill_due_at is None else decision.fill_due_at.isoformat(),
            "reason": reason,
        }
        await store.add_event(session, run.id, "fill_cancelled", at=now, details=details)
        log.warning("paper fill cancelled", **details)
        return Notice(
            "incident", f"cancel:{decision.id}", {**details, "reason": "fill_cancelled", "cause": reason}
        )

    async def _started_notice(self, run_id: uuid.UUID) -> list[Notice]:
        async with self._sessions() as session:
            run = await session.get(PaperRun, run_id)
            if run is None:
                return []
            account = next((a for a in await store.accounts(session, run_id) if a.code == UTAMA), None)
            if account is None:
                return []
            rows = await store.fills(session, account.id)
            if len({r.asset for r in rows if r.side == "buy"}) < len(account.sleeves):
                return []
        first = {r.asset: r for r in reversed(rows) if r.side == "buy"}
        return [
            Notice(
                "started",
                f"{run_id}:started",
                {
                    "code": run.code,
                    "t0": run.t0.isoformat(),
                    "t_end": run.t_end.isoformat(),
                    "capital_idr": str(run.capital_idr),
                    "config_sha256": run.config_sha256,
                    "code_sha256": run.code_sha256,
                    "fills": [
                        {
                            "asset": asset,
                            "fill_time": row.fill_time.isoformat(),
                            "mid_price_idr": str(row.mid_price_idr),
                            "quantity": str(row.quantity),
                            "cash_idr": str(row.cash_idr),
                        }
                        for asset, row in sorted(first.items())
                    ],
                },
            )
        ]

    # --- hourly marks ---------------------------------------------------------------------------------

    async def _mark(self, run_id: uuid.UUID, config: RunConfig, now: datetime) -> None:
        async with self._sessions() as session:
            run = await session.get(PaperRun, run_id)
            if run is None or run.status != "running":
                return
            account_rows = await store.accounts(session, run.id)
            fx = await fx_market(session)
            ids = await market_ids(session, sorted({a for acc in account_rows for a in acc.sleeves}))
        if fx is None:
            return
        for account in account_rows:
            async with self._sessions() as session:
                last = await store.last_equity_time(session, account.id)
            moment = run.t0 if last is None else last + HOUR
            while moment <= run.t_end and now >= moment + MARK_DELAY:
                self._beat()
                async with self._sessions() as session, session.begin():
                    done = await self._mark_one(session, run, account, ids, fx.market_id, config, moment, now)
                if done is None:
                    break  # wait for the prices of this hour
                moment += HOUR

    async def _mark_one(
        self,
        session: AsyncSession,
        run: PaperRun,
        account: PaperAccount,
        ids: dict[str, MarketIds],
        fx_market_id: int,
        config: RunConfig,
        at: datetime,
        now: datetime,
    ) -> bool | None:
        """True: mark written; False: hour given up; None: wait."""
        waiting = [
            d
            for d in await store.pending_fills(session, run.id)
            if d.account_id == account.id and d.fill_due_at is not None and d.fill_due_at < at
        ]
        if waiting:
            return None  # the fill belongs before this mark
        cash = Decimal(0) if account.sleeves else account.initial_cash_idr
        market = liquid = Decimal(0)
        positions: dict[str, Any] = {}
        costs = config.cost_model()
        for asset in account.sleeves:
            rows = await store.fills(session, account.id, asset=asset, before=at)
            sleeve = replay(asset, store.sleeve_cash(account, asset), [store.as_fill(r) for r in rows])
            cash += sleeve.cash_idr
            entry: dict[str, Any] = {"cash_idr": str(sleeve.cash_idr), "quantity": str(sleeve.quantity)}
            if sleeve.holding:
                quote = await mark_quote(session, ids[asset], fx_market_id, at, max_age=timedelta(0))
                if quote is None and now - at >= MARK_EXACT_WAIT:
                    quote = await mark_quote(
                        session,
                        ids[asset],
                        fx_market_id,
                        at,
                        max_age=timedelta(seconds=config.mark_max_age_s),
                    )
                if quote is None:
                    if now - at < MARK_GIVE_UP:
                        return None
                    log.warning("paper mark given up", account=account.code, asset=asset, at=at.isoformat())
                    return False
                value = market_value(sleeve.quantity, quote.mid_idr)
                exit_value = liquidation_value(sleeve.quantity, quote.mid_idr, costs)
                market += value
                liquid += exit_value
                entry |= {
                    "minute": quote.minute.isoformat(),
                    "fx_minute": quote.fx_minute.isoformat(),
                    "price_usdt": str(quote.price_usdt),
                    "usdt_idr": str(quote.usdt_idr),
                    "mid_idr": str(quote.mid_idr),
                    "idx_idr": None if quote.idx_idr is None else str(quote.idx_idr),
                    "value_idr": str(value),
                    "liquidation_idr": str(exit_value),
                }
            positions[asset] = entry
        await store.insert_equity(
            session,
            account_id=account.id,
            ts=at,
            run_id=run.id,
            cash_idr=cash,
            market_value_idr=cash + market,
            liquidation_value_idr=cash + liquid,
            positions=positions,
        )
        return True

    # --- closing --------------------------------------------------------------------------------------

    async def _close(self, run_id: uuid.UUID, now: datetime) -> list[Notice]:
        if not await self._close_due(run_id, now):
            return []
        async with self._sessions() as session, session.begin():
            run = await session.get(PaperRun, run_id, with_for_update=True)
            if run is None or run.status != "running":
                return []
            final: dict[str, Any] = {}
            for account in await store.accounts(session, run.id):
                rows = await store.equity(session, account.id)
                last = rows[-1] if rows else None
                final[account.code] = (
                    None
                    if last is None
                    else {
                        "ts": last.ts.isoformat(),
                        "market_value_idr": str(last.market_value_idr),
                        "liquidation_value_idr": str(last.liquidation_value_idr),
                    }
                )
            run.status = "closed"
            run.closed_at = now
            await store.add_event(session, run.id, "closed", at=now, details={"final": final})
        log.info("paper trading closed", run=str(run_id))
        return [
            Notice(
                "closed",
                f"{run_id}:closed",
                {"code": run.code, "capital_idr": str(run.capital_idr), "final": final},
            )
        ]

    async def _close_due(self, run_id: uuid.UUID, now: datetime) -> bool:
        async with self._sessions() as session:
            run = await session.get(PaperRun, run_id)
            if run is None or run.status != "running" or now < run.t_end:
                return False
            if now >= run.t_end + CLOSE_GRACE:
                return True
            for account in await store.accounts(session, run.id):
                if await store.last_equity_time(session, account.id) != run.t_end:
                    return False
            return await store.pending_fills(session, run.id) == []


def trade_data(decision: PaperDecision, row: PaperFill, entry: PaperFill | None) -> dict[str, Any]:
    """What a trade message shows: the fill, its costs and, for a sale, the P/L of the round trip."""
    data: dict[str, Any] = {
        "asset": row.asset,
        "side": row.side,
        "initial": INITIAL in decision.reasons,
        "reasons": list(decision.reasons),
        "decision_time": decision.decision_time.isoformat(),
        "fill_time": row.fill_time.isoformat(),
        "late_s": decision.late_s,
        "price_usdt": str(row.price_usdt),
        "usdt_idr": str(row.usdt_idr),
        "mid_price_idr": str(row.mid_price_idr),
        "idx_price_idr": None if row.idx_price_idr is None else str(row.idx_price_idr),
        "quantity": str(row.quantity),
        "cash_idr": str(row.cash_idr),
        "fee_idr": str(row.fee_idr),
        "tax_idr": str(row.tax_idr),
        "slippage_idr": str(row.slippage_idr),
        "sleeve_cash_after_idr": str(row.cash_after_idr),
    }
    if row.side == "sell" and entry is not None:
        pnl = row.cash_idr - entry.cash_idr
        data |= {
            "entry_cash_idr": str(entry.cash_idr),
            "pnl_idr": str(pnl),
            "pnl_pct": float(pnl / entry.cash_idr * 100),
        }
    return data


def state_json(state: SleeveState) -> dict[str, Any]:
    """The sleeve state as stored in ``checks["state"]`` (the replay check compares it)."""
    return {
        "holding": state.holding,
        "last_entry_at": None if state.last_entry_at is None else state.last_entry_at.isoformat(),
        "last_exit_at": None if state.last_exit_at is None else state.last_exit_at.isoformat(),
        "entries_last_24h": state.entries_last_24h,
        "entry_fill_at": None if state.entry_fill_at is None else state.entry_fill_at.isoformat(),
    }

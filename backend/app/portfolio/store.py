"""Ledger persistence (docs/PORTFOLIO.md).

Every change (record, void, complete) rebuilds the asset's cached position from the ledger in the same
database transaction. ``LedgerError`` from the rebuild aborts the transaction, so an impossible ledger (for
example a sale larger than the holding) is never stored.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models import (
    Asset,
    PendingAction,
    Portfolio,
    PortfolioNote,
    PortfolioPosition,
    PortfolioPrice,
    PortfolioSnapshot,
    PortfolioTransaction,
    WatchlistItem,
)
from app.portfolio.ledger import QUANTUM_QTY, Entry, LedgerError, Position, rebuild
from app.portfolio.valuation import assumptions

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.portfolio.parser import Trade
    from app.portfolio.prices import Rate
    from app.portfolio.valuation import Valuation

CENT = Decimal("0.01")
QUANTUM_PRICE = Decimal("1e-10")
QUANTUM_FRACTION = Decimal("1e-8")
# Integer digits the columns hold: NUMERIC(24,2) money, NUMERIC(38,18) quantity, NUMERIC(30,10) price.
MONEY_LIMIT = Decimal("1e22")
QUANTITY_LIMIT = Decimal("1e20")
PRICE_LIMIT = Decimal("1e20")
# ``portfolio_snapshots.kind`` values (CHECK ``kind_valid``).
SNAPSHOT_KINDS = ("hourly", "daily", "transaction", "on_demand")
_WIDE = Context(prec=60, rounding=ROUND_HALF_EVEN)


def _fit_value(value: Decimal, quantum: Decimal, limit: Decimal) -> Decimal:
    """Round to the column's scale, so the rebuild sees exactly what PostgreSQL stores; refuse numbers the
    column cannot hold or that round to zero."""
    if not value.is_finite() or abs(value) >= limit:
        raise LedgerError("amount_out_of_range", value=str(value)[:40])
    rounded = value.quantize(quantum, context=_WIDE)
    if value > 0 and rounded <= 0:
        raise LedgerError("amount_out_of_range", value=str(value)[:40])
    return rounded


def _fit(value: Decimal | None, quantum: Decimal, limit: Decimal) -> Decimal | None:
    return None if value is None else _fit_value(value, quantum, limit)


def _estimate(cash: Decimal, price: Decimal) -> Decimal:
    """Quantity from cash / price, for valuation only (a bit too high: unknown fees are in the cash)."""
    return _fit_value(_WIDE.divide(cash, price), QUANTUM_QTY, QUANTITY_LIMIT)


@dataclass(frozen=True, slots=True)
class Recorded:
    transaction: PortfolioTransaction
    position: Position
    created: bool  # False: the same message was recorded before (redelivery)


@dataclass(frozen=True, slots=True)
class Change:
    field: str
    old: str | None
    new: str


def _cash(value: Decimal | None) -> Decimal | None:
    return _fit(value, CENT, MONEY_LIMIT)


def _entry(tx: PortfolioTransaction) -> Entry:
    return Entry(
        seq=tx.seq,
        side=tx.side,
        executed_at=tx.executed_at,
        cash_idr=tx.cash_idr,
        quantity=tx.quantity,
        quantity_estimated=tx.quantity_source == "estimated_from_price",
        sell_fraction=tx.sell_fraction,
        fee_idr=tx.fee_idr,
        tax_idr=tx.tax_idr,
    )


def _status(tx: PortfolioTransaction) -> str:
    return "complete" if _entry(tx).complete else "incomplete"


async def portfolio_by_code(session: AsyncSession, code: str) -> Portfolio:
    return (await session.execute(select(Portfolio).where(Portfolio.code == code))).scalar_one()


async def known_assets(session: AsyncSession) -> frozenset[str]:
    """Watched assets: they have reference prices. Unwatched rows (USDT for the USDT/IDR feed) are not."""
    query = (
        select(Asset.symbol)
        .join(WatchlistItem, WatchlistItem.asset_id == Asset.id)
        .where(WatchlistItem.is_active.is_(True))
    )
    return frozenset((await session.execute(query)).scalars().all())


async def entries(
    session: AsyncSession, portfolio_id: uuid.UUID, asset: str, *, exclude_seq: int | None = None
) -> list[Entry]:
    rows = (
        await session.execute(
            select(PortfolioTransaction).where(
                PortfolioTransaction.portfolio_id == portfolio_id,
                PortfolioTransaction.asset_symbol == asset,
                PortfolioTransaction.status != "voided",
            )
        )
    ).scalars()
    return [_entry(tx) for tx in rows if tx.seq != exclude_seq]


async def rebuild_position(session: AsyncSession, portfolio_id: uuid.UUID, asset: str) -> Position:
    """Rebuild one asset's position from the ledger and store it. Raises ``LedgerError``."""
    position = rebuild(await entries(session, portfolio_id, asset))
    values: dict[str, Any] = {
        "quantity": position.quantity,
        "quantity_estimated": position.quantity_estimated,
        "cost_basis_idr": position.cost_basis_idr,
        "avg_cost_idr": position.avg_cost_idr,
        "realized_pnl_idr": position.realized_pnl_idr,
        "total_bought_idr": position.total_bought_idr,
        "total_sold_idr": position.total_sold_idr,
        "fees_known_idr": position.fees_known_idr,
        "taxes_known_idr": position.taxes_known_idr,
        "transactions": position.transactions,
        "incomplete_transactions": position.incomplete_transactions,
        "status": position.status,
        "is_complete": position.is_complete,
        "ledger_seq": position.ledger_seq,
        "opened_at": position.opened_at,
        "last_transaction_at": position.last_transaction_at,
    }
    stmt = insert(PortfolioPosition).values(portfolio_id=portfolio_id, asset_symbol=asset, **values)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["portfolio_id", "asset_symbol"],
            set_={**values, "updated_at": func.now()},
        )
    )
    return position


async def current_position(session: AsyncSession, portfolio_id: uuid.UUID, asset: str) -> Position:
    return rebuild(await entries(session, portfolio_id, asset))


async def transaction_by_seq(
    session: AsyncSession, seq: int, *, for_update: bool = False
) -> PortfolioTransaction | None:
    query = select(PortfolioTransaction).where(PortfolioTransaction.seq == seq)
    if for_update:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def transaction_portfolio(session: AsyncSession, tx: PortfolioTransaction) -> Portfolio:
    return (await session.execute(select(Portfolio).where(Portfolio.id == tx.portfolio_id))).scalar_one()


async def record_trade(
    session: AsyncSession,
    *,
    portfolio: Portfolio,
    trade: Trade,
    executed_at: datetime,
    idempotency_key: str,
    parse_method: str,
    source_update_id: int | None,
    source_text: str | None,
) -> Recorded:
    """Store one buy or sell; the same ``idempotency_key`` twice returns the first transaction."""
    existing = (
        await session.execute(
            select(PortfolioTransaction).where(PortfolioTransaction.idempotency_key == idempotency_key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        position = await current_position(session, existing.portfolio_id, existing.asset_symbol)
        return Recorded(existing, position, created=False)
    quantity = _fit(trade.quantity, QUANTUM_QTY, QUANTITY_LIMIT)
    quantity_source = "user" if quantity is not None else None
    cash = _cash(trade.cash_idr)
    price_idr = _fit(trade.price_idr, QUANTUM_PRICE, PRICE_LIMIT)
    sell_fraction = _fit(trade.sell_fraction, QUANTUM_FRACTION, Decimal(2))
    if quantity is None and trade.side == "buy" and cash and price_idr:
        quantity, quantity_source = _estimate(cash, price_idr), "estimated_from_price"
    tx = PortfolioTransaction(
        portfolio_id=portfolio.id,
        asset_symbol=trade.asset,
        side=trade.side,
        status="incomplete",
        cash_idr=cash,
        quantity=quantity,
        quantity_source=quantity_source,
        sell_fraction=sell_fraction,
        price_idr=price_idr,
        fee_idr=_cash(trade.fee_idr),
        executed_at=executed_at,
        source="telegram",
        parse_method=parse_method,
        source_update_id=source_update_id,
        source_text=source_text[:500] if source_text else None,
        idempotency_key=idempotency_key,
        notes=trade.note,
    )
    tx.status = _status(tx)
    session.add(tx)
    await session.flush()
    position = await rebuild_position(session, portfolio.id, trade.asset)
    return Recorded(tx, position, created=True)


async def void_transaction(
    session: AsyncSession, tx: PortfolioTransaction, *, reason: str, now: datetime
) -> Position:
    """Void ``tx`` (kept as a trace) and rebuild. Raises ``LedgerError`` when later sales depend on it."""
    if tx.status == "voided":
        raise LedgerError("already_voided", seq=tx.seq)
    tx.status = "voided"
    tx.voided_at = now
    tx.void_reason = reason
    await session.flush()
    return await rebuild_position(session, tx.portfolio_id, tx.asset_symbol)


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


async def complete_transaction(
    session: AsyncSession,
    tx: PortfolioTransaction,
    *,
    quantity: Decimal | None = None,
    price_idr: Decimal | None = None,
    fee_idr: Decimal | None = None,
    cash_idr: Decimal | None = None,
    source_update_id: int | None = None,
) -> tuple[list[Change], Position]:
    """Fill empty columns of ``tx`` (/lengkapi). A value the user gave before is never overwritten; an
    estimated quantity may be replaced by the real one. Every change is kept in ``portfolio_notes``."""
    if tx.status == "voided":
        raise LedgerError("already_voided", seq=tx.seq)
    changes: list[Change] = []
    if quantity is not None:
        quantity = _fit_value(quantity, QUANTUM_QTY, QUANTITY_LIMIT)
        if tx.side == "sell" and tx.sell_fraction is not None:
            raise LedgerError("not_applicable", seq=tx.seq, field="qty")
        if tx.quantity is not None and tx.quantity_source == "user":
            raise LedgerError("already_set", seq=tx.seq, field="qty")
        changes.append(Change("qty", _text(tx.quantity), str(quantity)))
        tx.quantity, tx.quantity_source = quantity, "user"
    if price_idr is not None:
        price_idr = _fit_value(price_idr, QUANTUM_PRICE, PRICE_LIMIT)
        if tx.price_idr is not None:
            raise LedgerError("already_set", seq=tx.seq, field="harga")
        changes.append(Change("harga", None, str(price_idr)))
        tx.price_idr = price_idr
        if tx.quantity is None and tx.side == "buy" and tx.cash_idr:
            tx.quantity = _estimate(tx.cash_idr, price_idr)
            tx.quantity_source = "estimated_from_price"
    if fee_idr is not None:
        if tx.fee_idr is not None:
            raise LedgerError("already_set", seq=tx.seq, field="fee")
        changes.append(Change("fee", None, str(_cash(fee_idr))))
        tx.fee_idr = _cash(fee_idr)
    if cash_idr is not None:
        if tx.cash_idr is not None:
            raise LedgerError("already_set", seq=tx.seq, field="terima")
        changes.append(Change("terima", None, str(_cash(cash_idr))))
        tx.cash_idr = _cash(cash_idr)
    tx.status = _status(tx)
    session.add(
        PortfolioNote(
            portfolio_id=tx.portfolio_id,
            asset_symbol=tx.asset_symbol,
            transaction_id=tx.id,
            kind="revision",
            text=f"#{tx.seq} dilengkapi: "
            + ", ".join(f"{c.field} {c.old or '-'} -> {c.new}" for c in changes),
            data={
                "seq": tx.seq,
                "changes": [{"field": c.field, "old": c.old, "new": c.new} for c in changes],
            },
            source_update_id=source_update_id,
        )
    )
    await session.flush()
    position = await rebuild_position(session, tx.portfolio_id, tx.asset_symbol)
    return changes, position


async def add_note(
    session: AsyncSession, *, portfolio: Portfolio, asset: str, text: str, source_update_id: int | None
) -> PortfolioNote:
    note = PortfolioNote(
        portfolio_id=portfolio.id,
        asset_symbol=asset,
        kind="user",
        text=text[:2000],
        source_update_id=source_update_id,
    )
    session.add(note)
    await session.flush()
    return note


async def history(
    session: AsyncSession, *, portfolio_id: uuid.UUID, asset: str | None, limit: int
) -> list[PortfolioTransaction]:
    query = select(PortfolioTransaction).where(PortfolioTransaction.portfolio_id == portfolio_id)
    if asset is not None:
        query = query.where(PortfolioTransaction.asset_symbol == asset)
    query = query.order_by(PortfolioTransaction.seq.desc()).limit(limit)
    return list((await session.execute(query)).scalars())


async def positions(session: AsyncSession, portfolio_id: uuid.UUID) -> list[PortfolioPosition]:
    query = (
        select(PortfolioPosition)
        .where(PortfolioPosition.portfolio_id == portfolio_id)
        .order_by(PortfolioPosition.status.desc(), PortfolioPosition.asset_symbol)
    )
    return list((await session.execute(query)).scalars())


async def last_note(session: AsyncSession, *, portfolio_id: uuid.UUID, asset: str) -> PortfolioNote | None:
    query = (
        select(PortfolioNote)
        .where(
            PortfolioNote.portfolio_id == portfolio_id,
            PortfolioNote.asset_symbol == asset,
            PortfolioNote.kind.in_(("user", "decision")),
        )
        .order_by(PortfolioNote.created_at.desc())
        .limit(1)
    )
    return (await session.execute(query)).scalar_one_or_none()


# --------------------------------------------------------------------------- valuation (M3)


async def record_valuation(
    session: AsyncSession,
    *,
    portfolio: Portfolio,
    rows: list[PortfolioPosition],
    valuations: dict[str, Valuation],
    rate: Rate | None,
    now: datetime,
    snapshot: bool = True,
    kind: str = "on_demand",
) -> None:
    """Keep every price a valuation used (``portfolio_price_history``) and, for a whole-portfolio view, one
    snapshot of ``kind`` (``on_demand`` for commands, ``daily`` for report C). Value totals are stored only
    when every open position could be valued, so a snapshot never sets a partial market value against the
    full cost."""
    if kind not in SNAPSHOT_KINDS:
        raise ValueError(f"unknown snapshot kind {kind!r}")
    for valuation in valuations.values():
        for price in valuation.prices.values():
            session.add(
                PortfolioPrice(
                    captured_at=now,
                    observed_at=price.observed_at,
                    asset_symbol=valuation.asset,
                    ref=price.ref,
                    price_idr=price.price_idr.quantize(Decimal("1e-10")),
                    native_price=None
                    if price.native_price is None
                    else price.native_price.quantize(Decimal("1e-10")),
                    native_quote=price.native_quote,
                    usdt_idr=None if price.usdt_idr is None else price.usdt_idr.quantize(Decimal("1e-6")),
                    age_s=price.age_s(now),
                    stale=price.stale(now),
                )
            )
    if not snapshot:
        await session.flush()
        return
    open_rows = [r for r in rows if r.status == "open"]
    costs = [r.cost_basis_idr for r in open_rows]
    realized = [r.realized_pnl_idr for r in rows]
    cost_total = (
        None if any(c is None for c in costs) else sum((c for c in costs if c is not None), Decimal(0))
    )
    valued = [valuations.get(r.asset_symbol) for r in open_rows]
    # Totals only when every open position has a value (and its cost is known); otherwise per asset only.
    all_valued = cost_total is not None and all(v is not None and v.value_idr is not None for v in valued)
    value_total = unrealized = pct = exit_total = None
    if all_valued and cost_total is not None:
        value_total = sum(
            (v.value_idr for v in valued if v is not None and v.value_idr is not None), Decimal(0)
        )
        unrealized = value_total - cost_total
        pct = (unrealized / cost_total * 100).quantize(Decimal("0.0001")) if cost_total else None
        exit_total = sum(
            (v.exit_value_idr for v in valued if v is not None and v.exit_value_idr is not None), Decimal(0)
        )
    primaries = sorted({v.primary.ref for v in valuations.values() if v.primary is not None})
    complete = all(r.is_complete for r in open_rows) and all_valued
    stmt = insert(PortfolioSnapshot).values(
        portfolio_id=portfolio.id,
        taken_at=now,
        kind=kind,
        primary_ref=",".join(primaries) or None,
        cost_basis_idr=cost_total,
        market_value_idr=value_total,
        unrealized_pnl_idr=unrealized,
        unrealized_pnl_pct=pct,
        realized_pnl_idr=None
        if any(r is None for r in realized)
        else sum((r for r in realized if r is not None), Decimal(0)),
        est_exit_value_idr=exit_total,
        is_complete=complete,
        usdt_idr=None if rate is None else rate.rate.quantize(Decimal("1e-6")),
        positions=[
            {
                "asset": a,
                "value_idr": None if v.value_idr is None else str(v.value_idr),
                "primary": v.primary.ref if v.primary else None,
            }
            for a, v in valuations.items()
        ],
        assumptions=assumptions(),
    )
    await session.execute(stmt.on_conflict_do_nothing())
    await session.flush()


# --------------------------------------------------------------------------- pending actions


async def create_pending(
    session: AsyncSession,
    *,
    kind: str,
    payload: dict[str, Any],
    expires_at: datetime,
    source_update_id: int | None,
) -> PendingAction:
    action = PendingAction(
        kind=kind, payload=payload, status="pending", expires_at=expires_at, source_update_id=source_update_id
    )
    session.add(action)
    await session.flush()
    return action


async def claim_pending(session: AsyncSession, pending_id: uuid.UUID) -> PendingAction | None:
    query = select(PendingAction).where(PendingAction.id == pending_id).with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


def resolve_pending(action: PendingAction, *, status: str, now: datetime, result: dict[str, Any]) -> None:
    action.status = status
    action.resolved_at = now
    action.result = result


async def open_question(session: AsyncSession, *, now: datetime) -> PendingAction | None:
    query = (
        select(PendingAction)
        .where(
            PendingAction.kind == "complete_transaction",
            PendingAction.status == "pending",
            PendingAction.expires_at > now,
        )
        .with_for_update()
    )
    return (await session.execute(query)).scalar_one_or_none()


async def close_questions(session: AsyncSession, *, now: datetime) -> list[PendingAction]:
    """End every open question: still valid ones are cancelled (returned), old ones expire."""
    rows = list(
        (
            await session.execute(
                select(PendingAction)
                .where(PendingAction.kind == "complete_transaction", PendingAction.status == "pending")
                .with_for_update()
            )
        ).scalars()
    )
    cancelled = []
    for action in rows:
        valid = action.expires_at > now
        resolve_pending(
            action, status="cancelled" if valid else "expired", now=now, result={"by": "new_command"}
        )
        if valid:
            cancelled.append(action)
    await session.flush()
    return cancelled


async def expire_pending(session: AsyncSession, *, now: datetime) -> int:
    result = await session.execute(
        update(PendingAction)
        .where(PendingAction.status == "pending", PendingAction.expires_at <= now)
        .values(status="expired", resolved_at=now)
    )
    return int(getattr(result, "rowcount", 0) or 0)

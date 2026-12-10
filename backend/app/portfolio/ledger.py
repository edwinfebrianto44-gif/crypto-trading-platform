"""Weighted-average accounting for one asset in one portfolio (docs/upgrade/DATABASE_DESIGN.md §4).

Pure functions on ``Decimal``. The store rebuilds a position from the non-voided ledger rows inside the same
database transaction as every ledger change, so the cached position can never drift from the ledger.

Notation per asset: Q open quantity, C open cost (money put in, fees included), R realized P/L.

- Buy: Q += q, C += cash.
- Sell a quantity q_s: cost_out = C * q_s / Q, R += cash - cost_out, C -= cost_out, Q -= q_s.
- Sell a fraction f (50%, everything): cost_out = f * C, R += cash - cost_out, C *= 1 - f, Q *= 1 - f.
- The position closes when Q reaches zero or f = 1; then Q = C = 0.

Unknown values stay unknown (None) and spread to what depends on them; nothing is guessed. A sale whose
cash is not known yet leaves R unknown until /lengkapi fills it in.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any

DUST = Decimal("1e-12")
CENT = Decimal("0.01")
QUANTUM_QTY = Decimal("1e-18")
QUANTUM_PRICE = Decimal("1e-10")
_CONTEXT = Context(prec=60, rounding=ROUND_HALF_EVEN)
ZERO = Decimal(0)


class LedgerError(ValueError):
    """The transactions cannot happen in this order (for example selling more than is held)."""

    def __init__(self, reason: str, **details: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


@dataclass(frozen=True, slots=True)
class Entry:
    """One non-voided transaction as the accounting sees it."""

    seq: int
    side: str  # "buy" or "sell"
    executed_at: datetime
    cash_idr: Decimal | None = None
    quantity: Decimal | None = None
    quantity_estimated: bool = False
    sell_fraction: Decimal | None = None
    fee_idr: Decimal | None = None
    tax_idr: Decimal | None = None

    @property
    def complete(self) -> bool:
        if self.side == "buy":
            return self.cash_idr is not None and self.quantity is not None and not self.quantity_estimated
        return self.cash_idr is not None and (self.quantity is not None or self.sell_fraction is not None)


@dataclass(frozen=True, slots=True)
class Sale:
    seq: int
    cost_out_idr: Decimal | None
    realized_idr: Decimal | None

    @property
    def realized_pct(self) -> Decimal | None:
        if self.realized_idr is None or not self.cost_out_idr:
            return None
        return self.realized_idr / self.cost_out_idr * 100


@dataclass(frozen=True, slots=True)
class Position:
    quantity: Decimal | None
    quantity_estimated: bool
    cost_basis_idr: Decimal | None
    realized_pnl_idr: Decimal | None
    total_bought_idr: Decimal
    total_sold_idr: Decimal
    fees_known_idr: Decimal
    taxes_known_idr: Decimal
    transactions: int
    incomplete_transactions: int
    holding: bool
    ledger_seq: int
    opened_at: datetime | None
    last_transaction_at: datetime | None
    sales: tuple[Sale, ...] = ()

    @property
    def status(self) -> str:
        return "open" if self.holding else "closed"

    @property
    def is_complete(self) -> bool:
        return self.incomplete_transactions == 0

    @property
    def avg_cost_idr(self) -> Decimal | None:
        if self.quantity is None or self.cost_basis_idr is None or self.quantity <= 0:
            return None
        return (self.cost_basis_idr / self.quantity).quantize(QUANTUM_PRICE, context=_CONTEXT)

    def sale(self, seq: int) -> Sale | None:
        return next((sale for sale in self.sales if sale.seq == seq), None)


EMPTY = Position(
    quantity=ZERO,
    quantity_estimated=False,
    cost_basis_idr=ZERO,
    realized_pnl_idr=ZERO,
    total_bought_idr=ZERO,
    total_sold_idr=ZERO,
    fees_known_idr=ZERO,
    taxes_known_idr=ZERO,
    transactions=0,
    incomplete_transactions=0,
    holding=False,
    ledger_seq=0,
    opened_at=None,
    last_transaction_at=None,
)


def _add(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a + b


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(CENT, context=_CONTEXT)


def rebuild(entries: Iterable[Entry]) -> Position:
    """Position after ``entries`` in (executed_at, seq) order. Raises ``LedgerError`` for an impossible
    sequence: a sale with nothing held, more than held, or by quantity while the quantity is unknown."""
    ordered = sorted(entries, key=lambda e: (e.executed_at, e.seq))
    with localcontext(_CONTEXT):
        q: Decimal | None = ZERO
        c: Decimal | None = ZERO
        r: Decimal | None = ZERO
        estimated = False
        holding = False
        opened_at: datetime | None = None
        bought = sold = fees = taxes = ZERO
        incomplete = 0
        sales: list[Sale] = []
        for entry in ordered:
            incomplete += not entry.complete
            fees += entry.fee_idr or ZERO
            taxes += entry.tax_idr or ZERO
            if entry.side == "buy":
                if not holding:
                    opened_at = entry.executed_at
                holding = True
                q = _add(q, entry.quantity)
                estimated = estimated or entry.quantity_estimated
                c = _add(c, entry.cash_idr)
                bought += entry.cash_idr or ZERO
                continue
            if not holding:
                raise LedgerError("no_position", seq=entry.seq)
            sold += entry.cash_idr or ZERO
            if entry.sell_fraction is not None:
                fraction = entry.sell_fraction
                closes = fraction >= 1
                cost_out = c if closes or c is None else c * fraction
                if not closes:
                    q = None if q is None else q * (1 - fraction)
            elif entry.quantity is not None:
                if q is None:
                    raise LedgerError("quantity_unknown", seq=entry.seq)
                if estimated:
                    # cash / price is not the real fill; checking a sale against it would invent the balance
                    # and the P/L. A percentage sale stays exact (it only needs the cost).
                    raise LedgerError("quantity_estimated", seq=entry.seq)
                if entry.quantity > q + DUST:
                    raise LedgerError("exceeds_balance", seq=entry.seq, balance=q, requested=entry.quantity)
                closes = q - entry.quantity < DUST
                cost_out = c if closes or c is None else c * entry.quantity / q
                if not closes:
                    q = q - entry.quantity
            else:
                raise LedgerError("sell_amount_missing", seq=entry.seq)
            realized = None if entry.cash_idr is None or cost_out is None else entry.cash_idr - cost_out
            r = _add(r, realized)
            sales.append(Sale(entry.seq, _money(cost_out), _money(realized)))
            if closes:
                q, c, estimated, holding = ZERO, ZERO, False, False
            elif c is not None and cost_out is not None:
                c = c - cost_out
        return Position(
            quantity=None if q is None else q.quantize(QUANTUM_QTY),
            quantity_estimated=estimated,
            cost_basis_idr=_money(c),
            realized_pnl_idr=_money(r),
            total_bought_idr=_money(bought) or ZERO,
            total_sold_idr=_money(sold) or ZERO,
            fees_known_idr=_money(fees) or ZERO,
            taxes_known_idr=_money(taxes) or ZERO,
            transactions=len(ordered),
            incomplete_transactions=incomplete,
            holding=holding,
            ledger_seq=max((e.seq for e in ordered), default=0),
            opened_at=opened_at if holding else None,
            last_transaction_at=ordered[-1].executed_at if ordered else None,
            sales=tuple(sales),
        )

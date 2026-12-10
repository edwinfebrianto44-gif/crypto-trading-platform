"""Market value of a position in IDR (docs/upgrade/DATABASE_DESIGN.md §4, docs/PORTFOLIO.md).

- Value = quantity x price of the primary reference; unrealized P/L = value - open cost.
- "If sold now" applies the assumed Ajaib costs (labelled as assumptions): value x (1 - slippage) x
  (1 - fee - PPh). Break-even price = open cost / (quantity x the same factor).
- Primary reference: a fresh IDX price, else a fresh BUSD price, else the newest stale one (shown with its
  age). Without a price or without a known quantity the value is not computed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Any

from app.portfolio.prices import Price
from app.ta.paper import AJAIB_ASSUMED, CostModel

CENT = Decimal("0.01")
_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)
REFERENCES = ("IDX", "BUSD")


@dataclass(frozen=True, slots=True)
class Valuation:
    asset: str
    primary: Price | None
    prices: dict[str, Price]
    value_idr: Decimal | None
    unrealized_idr: Decimal | None
    unrealized_pct: Decimal | None
    exit_value_idr: Decimal | None
    exit_pnl_idr: Decimal | None
    break_even_idr: Decimal | None
    idx_vs_busd_pct: Decimal | None
    estimated: bool


def exit_factor(costs: CostModel = AJAIB_ASSUMED) -> Decimal:
    slippage, fee, tax = (Decimal(str(v)) for v in (costs.slippage, costs.fee, costs.sell_tax))
    return (1 - slippage) * (1 - fee - tax)


def assumptions(costs: CostModel = AJAIB_ASSUMED) -> dict[str, Any]:
    return {**costs.as_dict(), "label": "asumsi"}


def choose_primary(prices: dict[str, Price], now: datetime) -> Price | None:
    for ref in REFERENCES:
        price = prices.get(ref)
        if price is not None and not price.stale(now):
            return price
    available = [p for p in (prices.get(ref) for ref in REFERENCES) if p is not None]
    return max(available, key=lambda p: p.observed_at) if available else None


def value_position(
    asset: str,
    *,
    quantity: Decimal | None,
    cost_basis_idr: Decimal | None,
    prices: dict[str, Price],
    now: datetime,
    estimated: bool = False,
    costs: CostModel = AJAIB_ASSUMED,
) -> Valuation:
    with localcontext(_CONTEXT):
        primary = choose_primary(prices, now)
        idx, busd = prices.get("IDX"), prices.get("BUSD")
        difference = None
        # Only two fresh prices are compared: with an old one the gap is mostly market movement.
        if (
            idx is not None
            and busd is not None
            and busd.price_idr > 0
            and not idx.stale(now)
            and not busd.stale(now)
        ):
            difference = ((idx.price_idr - busd.price_idr) / busd.price_idr * 100).quantize(Decimal("0.0001"))
        if primary is None or quantity is None:
            return Valuation(
                asset, primary, prices, None, None, None, None, None, None, difference, estimated
            )
        value = quantity * primary.price_idr
        factor = exit_factor(costs)
        exit_value = value * factor
        unrealized = exit_pnl = break_even = pct = None
        if cost_basis_idr is not None:
            unrealized = value - cost_basis_idr
            exit_pnl = exit_value - cost_basis_idr
            if cost_basis_idr > 0:
                pct = (unrealized / cost_basis_idr * 100).quantize(Decimal("0.0001"))
            if quantity > 0:
                break_even = (cost_basis_idr / (quantity * factor)).quantize(Decimal("1e-10"))
        return Valuation(
            asset=asset,
            primary=primary,
            prices=prices,
            value_idr=value.quantize(CENT),
            unrealized_idr=None if unrealized is None else unrealized.quantize(CENT),
            unrealized_pct=pct,
            exit_value_idr=exit_value.quantize(CENT),
            exit_pnl_idr=None if exit_pnl is None else exit_pnl.quantize(CENT),
            break_even_idr=break_even,
            idx_vs_busd_pct=difference,
            estimated=estimated,
        )


def plain(value: Decimal) -> str:
    """``1535727600`` instead of ``1535727600.0`` or ``1.5357276E+9``."""
    return format(value.normalize(), "f")


def _s(value: Decimal | None) -> str | None:
    return None if value is None else plain(value)


def price_view(price: Price, now: datetime) -> dict[str, Any]:
    return {
        "ref": price.ref,
        "price_idr": plain(price.price_idr),
        "observed_at": price.observed_at.isoformat(),
        "age_s": round(price.age_s(now)),
        "stale": price.stale(now),
        "native_price": _s(price.native_price),
        "native_quote": price.native_quote,
        "usdt_idr": _s(price.usdt_idr),
    }


def valuation_view(valuation: Valuation, now: datetime) -> dict[str, Any]:
    return {
        "primary": valuation.primary.ref if valuation.primary else None,
        "prices": {ref: price_view(p, now) for ref, p in valuation.prices.items()},
        "value_idr": _s(valuation.value_idr),
        "unrealized_idr": _s(valuation.unrealized_idr),
        "unrealized_pct": _s(valuation.unrealized_pct),
        "exit_value_idr": _s(valuation.exit_value_idr),
        "exit_pnl_idr": _s(valuation.exit_pnl_idr),
        "break_even_idr": _s(valuation.break_even_idr),
        "idx_vs_busd_pct": _s(valuation.idx_vs_busd_pct),
        "estimated": valuation.estimated,
    }

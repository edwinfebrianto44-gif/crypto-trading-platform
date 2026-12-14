"""Rupiah fills, costs and sleeves for paper trading (docs/paper-trading/BLUEPRINT.md §5, §6 and §9).

Virtual money only: nothing here talks to an exchange. Pure functions on ``Decimal`` without I/O. P is the
mid price per unit in rupiah (the simulation price of §5); s, f and t are the slippage, fee and sell tax
(PPh) of the frozen cost model, by default ajaib_assumed_v1 (``AJAIB_ASSUMED`` in app/ta/paper.py,
converted with ``Decimal(str(x))``).

- Buy with the whole cash C of a sleeve: quantity q = C / (P * (1 + s) * (1 + f)) rounded down to 1e-18,
  gross = q * P * (1 + s) to the cent, fee = C - gross, no tax. The cash is spent exactly, and the fee is
  within a cent of gross * f.
- Sell the whole quantity q: gross = q * P * (1 - s) to the cent, fee = gross * f and tax = gross * t, each
  to the cent, received = gross - fee - tax.
- slippage_idr = q * P * s to the cent. It is already inside gross; fills record it for the reports (§9).

Rupiah are rounded half-even to the cent and prices per unit half-even to 1e-10. Quantities are rounded down
to 1e-18, so a buy never costs more than the cash. The mid price is rounded to 1e-10 first and every amount
is computed from that value, so a stored fill can be recomputed from its own fields. Between those roundings
the arithmetic is exact: Decimal's Inexact signal is trapped in a 60-digit context, which holds every amount
below about 10^25 rupiah for rates with a few digits. Anything larger raises instead of being rounded.

The §5 example, buying for Rp100,000 and selling again at an unchanged price, returns Rp98,994.23: gross
99,501.69, fee 298.51 and tax 208.95, a loss of 1.0058%. Below Rp10^10 per unit the price does not change
this, because the 1e-18 floor moves the amounts by less than 1e-8 rupiah. CostModel.net_return gives
Rp98,994.2361, which the Blueprint rounds once to Rp98,994.24; rounding gross, fee and tax separately costs
this example one more cent.

Sleeves (§6): every asset has its own cash, and the proceeds of a sale only buy that asset again. An entry
spends all of the sleeve's cash and an exit sells all of its quantity, so apply() rejects any other fill (a
buy while holding, a partial sale). replay() rebuilds a sleeve from its stored fills (§10 H1, §12).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)

from app.ta.paper import AJAIB_ASSUMED, CostModel

BUY = "buy"
SELL = "sell"
CENT = Decimal("0.01")
QUANTUM_QTY = Decimal("1e-18")
QUANTUM_PRICE = Decimal("1e-10")
ZERO = Decimal(0)
_ZERO_IDR = Decimal("0.00")
# Every rounding is an explicit quantize() in _ROUND. All other arithmetic runs in _EXACT, where an inexact
# result raises, so the same inputs always give the same amounts to the last digit.
_EXACT = Context(
    prec=60, rounding=ROUND_HALF_EVEN, traps=[InvalidOperation, DivisionByZero, Overflow, Inexact]
)
_ROUND = Context(prec=60, rounding=ROUND_HALF_EVEN)


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN, context=_ROUND)


def _unit_price(value: Decimal) -> Decimal:
    return value.quantize(QUANTUM_PRICE, rounding=ROUND_HALF_EVEN, context=_ROUND)


def _require(name: str, value: Decimal, quantum: Decimal, *, positive: bool = False) -> None:
    """Raise unless ``value`` is a finite Decimal, a multiple of ``quantum``, not negative (or positive)."""
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, not {type(value).__name__}")
    if not value.is_finite() or value < 0 or (positive and value == 0):
        raise ValueError(f"{name} must be {'positive' if positive else 'zero or positive'}, not {value}")
    if value.quantize(quantum, context=_ROUND) != value:
        raise ValueError(f"{name} must be a multiple of {quantum}, not {value}")


def _mid_price(mid_price_idr: Decimal) -> Decimal:
    """The mid price rounded half-even to 1e-10. Raises unless it is positive after rounding."""
    if not isinstance(mid_price_idr, Decimal):
        raise TypeError(f"mid_price_idr must be a Decimal, not {type(mid_price_idr).__name__}")
    if not mid_price_idr.is_finite() or mid_price_idr <= 0:
        raise ValueError(f"mid_price_idr must be positive, not {mid_price_idr}")
    price = _unit_price(mid_price_idr)
    if price == 0:
        raise ValueError(f"mid_price_idr {mid_price_idr} rounds to 0 at {QUANTUM_PRICE}")
    return price


@dataclass(frozen=True, slots=True)
class Costs:
    """Cost rates as exact fractions (0.003 is 0.3%), frozen with the run configuration (§3)."""

    fee: Decimal  # on the gross of a buy and of a sell
    slippage: Decimal  # a buy fills at P * (1 + slippage), a sell at P * (1 - slippage)
    sell_tax: Decimal  # on the gross of a sell (PPh 22 final)
    name: str

    def __post_init__(self) -> None:
        for label, rate in (("fee", self.fee), ("slippage", self.slippage), ("sell_tax", self.sell_tax)):
            if not isinstance(rate, Decimal):
                raise TypeError(f"{label} must be a Decimal, not {type(rate).__name__}")
            if not (rate.is_finite() and 0 <= rate < 1):
                raise ValueError(f"{label} must be at least 0 and below 1, not {rate}")
        with localcontext(_EXACT):
            if self.fee + self.sell_tax >= 1:
                raise ValueError(f"fee + sell_tax must be below 1, not {self.fee + self.sell_tax}")
        if not self.name:
            raise ValueError("costs need a name")

    @classmethod
    def from_model(cls, model: CostModel) -> Costs:
        """The float rates of ``model`` as the decimals they were written as: Decimal(str(0.003)) is 0.003."""
        return cls(
            fee=Decimal(str(model.fee)),
            slippage=Decimal(str(model.slippage)),
            sell_tax=Decimal(str(model.sell_tax)),
            name=model.name,
        )


AJAIB_COSTS = Costs.from_model(AJAIB_ASSUMED)


@dataclass(frozen=True, slots=True)
class Fill:
    """One simulated fill with every cost in rupiah (§5; the amounts of a ``paper_fills`` row, §12).

    ``side``, ``quantity`` and ``cash_idr`` mean what app.paper.metrics.FillRecord expects. FillRecord needs
    cash_idr > 0, so only a sale of a position worth less than half a cent (cash_idr 0) cannot become one.
    Construction checks the arithmetic between the amounts, so a fill read back from storage is checked too.
    """

    side: str  # "buy" or "sell"
    quantity: Decimal  # units bought or sold, a positive multiple of 1e-18
    mid_price_idr: Decimal  # market (simulation) price per unit, a multiple of 1e-10
    fill_price_idr: Decimal  # per unit after slippage, before the fee: P * (1 + s) or P * (1 - s), to 1e-10
    # quantity * P * (1 + s) or quantity * P * (1 - s) to the cent. It uses the unrounded price per unit, so
    # it can differ from quantity * fill_price_idr by up to quantity * 5e-11 before the cent rounding.
    gross_idr: Decimal
    fee_idr: Decimal
    tax_idr: Decimal  # sell tax; 0 on a buy
    slippage_idr: Decimal  # quantity * P * s to the cent; already inside gross_idr
    cash_idr: Decimal  # paid for a buy (gross + fee) or received for a sell (gross - fee - tax)

    def __post_init__(self) -> None:
        if self.side not in (BUY, SELL):
            raise ValueError(f"side must be 'buy' or 'sell', not {self.side!r}")
        with localcontext(_EXACT):
            _require("quantity", self.quantity, QUANTUM_QTY, positive=True)
            _require("mid_price_idr", self.mid_price_idr, QUANTUM_PRICE, positive=True)
            _require("fill_price_idr", self.fill_price_idr, QUANTUM_PRICE)
            for name, amount in (
                ("gross_idr", self.gross_idr),
                ("fee_idr", self.fee_idr),
                ("tax_idr", self.tax_idr),
                ("slippage_idr", self.slippage_idr),
                ("cash_idr", self.cash_idr),
            ):
                _require(name, amount, CENT)
            if self.side == BUY:
                if self.tax_idr != 0:
                    raise ValueError(f"a buy pays no sell tax, not {self.tax_idr}")
                if self.cash_idr == 0:
                    raise ValueError("a buy pays a positive amount")
                if self.cash_idr != self.gross_idr + self.fee_idr:
                    paid = self.gross_idr + self.fee_idr
                    raise ValueError(f"a buy pays gross + fee = {paid}, not {self.cash_idr}")
            elif self.cash_idr != self.gross_idr - self.fee_idr - self.tax_idr:
                net = self.gross_idr - self.fee_idr - self.tax_idr
                raise ValueError(f"a sell receives gross - fee - tax = {net}, not {self.cash_idr}")


def buy_with_cash(cash_idr: Decimal, mid_price_idr: Decimal, costs: Costs) -> Fill:
    """Spend all of ``cash_idr`` on the asset at the mid price P, costs included (§5; an entry, §6).

    - quantity = cash / (P * (1 + s) * (1 + f)), rounded down to 1e-18: the most the cash pays for.
    - gross = quantity * P * (1 + s) to the cent; fee = cash - gross; tax 0; cash_idr = cash.
    - The fee differs from gross * f by at most (1 + f) half cents plus the cost of 1e-18 units, so it is
      within a cent.

    P is rounded half-even to 1e-10 first. Raises ValueError unless the cash is a positive whole number of
    cents and P is positive, or when the cash buys less than 1e-18 units.
    """
    with localcontext(_EXACT):
        _require("cash_idr", cash_idr, CENT, positive=True)
        price = _mid_price(mid_price_idr)
        unit_price = price * (1 + costs.slippage)
        # // gives the integer part of the exact quotient, so the quantity is never rounded up.
        units = cash_idr.scaleb(18) // (unit_price * (1 + costs.fee))
        if units == 0:
            raise ValueError(f"cash_idr {cash_idr} buys less than {QUANTUM_QTY} units at {price}")
        quantity = units.scaleb(-18)
        cash = _cents(cash_idr)
        gross = _cents(quantity * unit_price)
        return Fill(
            side=BUY,
            quantity=quantity,
            mid_price_idr=price,
            fill_price_idr=_unit_price(unit_price),
            gross_idr=gross,
            fee_idr=cash - gross,
            tax_idr=_ZERO_IDR,
            slippage_idr=_cents(quantity * price * costs.slippage),
            cash_idr=cash,
        )


def sell_all(quantity: Decimal, mid_price_idr: Decimal, costs: Costs) -> Fill:
    """Sell all of ``quantity`` at the mid price P (§5; an exit sells the whole sleeve, §6).

    - gross = quantity * P * (1 - s) to the cent.
    - fee = gross * f and tax = gross * t, each to the cent; cash_idr = gross - fee - tax, never negative.
      A position worth less than half a cent sells for 0.

    With the ajaib_assumed_v1 rates cash_idr never falls when P rises, because the fee and the tax never
    round up at the same cent of gross. With other rates they can: with fee = tax = 0.5%, a gross of Rp1.01
    returns Rp0.99 and a gross of Rp1.00 returns Rp1.00.

    P is rounded half-even to 1e-10 first. Raises ValueError unless the quantity is a positive multiple of
    1e-18 and P is positive.
    """
    with localcontext(_EXACT):
        _require("quantity", quantity, QUANTUM_QTY, positive=True)
        price = _mid_price(mid_price_idr)
        unit_price = price * (1 - costs.slippage)
        gross = _cents(quantity * unit_price)
        fee = _cents(gross * costs.fee)
        tax = _cents(gross * costs.sell_tax)
        return Fill(
            side=SELL,
            quantity=quantity.quantize(QUANTUM_QTY, context=_ROUND),  # 18 decimals, as a buy stores it
            mid_price_idr=price,
            fill_price_idr=_unit_price(unit_price),
            gross_idr=gross,
            fee_idr=fee,
            tax_idr=tax,
            slippage_idr=_cents(quantity * price * costs.slippage),
            cash_idr=gross - fee - tax,
        )


def market_value(quantity: Decimal, mid_price_idr: Decimal) -> Decimal:
    """quantity * P to the cent, with P rounded to 1e-10 (the market value of a position, §9)."""
    with localcontext(_EXACT):
        _require("quantity", quantity, QUANTUM_QTY)
        return _cents(quantity * _mid_price(mid_price_idr))


def liquidation_value(quantity: Decimal, mid_price_idr: Decimal, costs: Costs) -> Decimal:
    """What selling all of ``quantity`` at P would return after costs (§9): sell_all().cash_idr, 0 for 0."""
    with localcontext(_EXACT):
        _require("quantity", quantity, QUANTUM_QTY)
        price = _mid_price(mid_price_idr)
        if quantity == 0:
            return _ZERO_IDR
        return sell_all(quantity, price, costs).cash_idr


@dataclass(frozen=True, slots=True)
class Sleeve:
    """One asset's pocket in an account (§6): its own cash in whole cents and its quantity."""

    asset: str
    cash_idr: Decimal
    quantity: Decimal = ZERO

    def __post_init__(self) -> None:
        if not self.asset:
            raise ValueError("a sleeve needs an asset")
        with localcontext(_EXACT):
            _require("cash_idr", self.cash_idr, CENT)
            _require("quantity", self.quantity, QUANTUM_QTY)

    @property
    def holding(self) -> bool:
        """True while the sleeve holds units of its asset."""
        return self.quantity > 0

    def market_value_idr(self, mid_price_idr: Decimal) -> Decimal:
        """Cash plus the position at the mid price, to the cent (§9 market value)."""
        with localcontext(_EXACT):
            return self.cash_idr + market_value(self.quantity, mid_price_idr)

    def liquidation_value_idr(self, mid_price_idr: Decimal, costs: Costs) -> Decimal:
        """Cash plus what selling the whole position at the mid price would return (§9 liquidation value)."""
        with localcontext(_EXACT):
            return self.cash_idr + liquidation_value(self.quantity, mid_price_idr, costs)


def apply(sleeve: Sleeve, fill: Fill) -> Sleeve:
    """The sleeve after ``fill``. A buy needs a sleeve without a position and spends all of its cash; a sell
    sells all of its quantity and adds the proceeds to its cash. Raises ValueError for any other fill (§6:
    no buying while holding, no partial sales)."""
    with localcontext(_EXACT):
        if fill.side == BUY:
            if sleeve.holding:
                raise ValueError(f"{sleeve.asset}: buy while holding {sleeve.quantity}")
            if fill.cash_idr != sleeve.cash_idr:
                raise ValueError(
                    f"{sleeve.asset}: a buy spends all of the cash {sleeve.cash_idr}, not {fill.cash_idr}"
                )
            return Sleeve(sleeve.asset, _ZERO_IDR, fill.quantity)
        if not sleeve.holding:
            raise ValueError(f"{sleeve.asset}: sell of {fill.quantity} without a position")
        if fill.quantity != sleeve.quantity:
            raise ValueError(
                f"{sleeve.asset}: sell of {fill.quantity} does not close the position of {sleeve.quantity}"
            )
        return Sleeve(sleeve.asset, sleeve.cash_idr + fill.cash_idr, ZERO)


def replay(asset: str, initial_cash_idr: Decimal, fills: Iterable[Fill]) -> Sleeve:
    """The sleeve after applying ``fills`` in the order they happened to one starting with only cash.

    Raises ValueError naming the first fill (0-based) that cannot follow the ones before it.
    """
    sleeve = Sleeve(asset, initial_cash_idr)
    for index, fill in enumerate(fills):
        try:
            sleeve = apply(sleeve, fill)
        except ValueError as error:
            raise ValueError(f"fill {index}: {error}") from error
    return sleeve

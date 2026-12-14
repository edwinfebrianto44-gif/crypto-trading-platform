"""Paper-trading accounts (app/paper/accounts.py): rupiah fills, costs and sleeves (BLUEPRINT.md §5, §6, §9).

Hand calculations pin single fills. Seeded random sequences check the bookkeeping that §10 H1 and §13 ask
for: cash and quantity never negative, final cash = initial cash - buys + sells, exact replay from stored
fills, and fills that match the cost model.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, Inexact, localcontext
from typing import Any

import pytest

from app.paper.accounts import (
    AJAIB_COSTS,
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
from app.paper.metrics import FillRecord, round_trips
from app.ta.paper import AJAIB_ASSUMED, CostModel

CENT = Decimal("0.01")
UNIT = Decimal("1e-18")  # the smallest quantity
TICK = Decimal("1e-10")  # the smallest price step
FEE, SLIPPAGE, TAX = Decimal("0.003"), Decimal("0.001"), Decimal("0.0021")
with localcontext(prec=60):
    # Share of the cash a round trip at an unchanged price gives back: (1 - s)(1 - f - t) / ((1 + s)(1 + f)).
    KEEP = (1 - SLIPPAGE) * (1 - FEE - TAX) / ((1 + SLIPPAGE) * (1 + FEE))
ROUND_TRIP_TOLERANCE = Decimal("0.02")  # rupiah, plus the value of one 1e-18 unit
ASSET = "TEST"
SEQUENCES = 10_000
SEED = 20261219
MIN_PRICE = Decimal("0.000001")
MAX_PRICE = Decimal(2_000_000_000)
T0 = datetime(2026, 12, 19, tzinfo=UTC)


def cents(value: Decimal) -> Decimal:
    with localcontext(prec=100):
        return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def stored(fill: Fill) -> Fill:
    """The fill as read back from text or NUMERIC columns: every Decimal rebuilt from its string."""
    values: dict[str, Any] = {
        name: Decimal(str(value)) if isinstance(value, Decimal) else value
        for name, value in asdict(fill).items()
    }
    return Fill(**values)


# Costs --------------------------------------------------------------------------------------------------


def test_costs_are_the_cost_model_rates_as_written() -> None:
    expected = Costs(Decimal("0.003"), Decimal("0.001"), Decimal("0.0021"), "ajaib_assumed_v1")
    assert Costs.from_model(AJAIB_ASSUMED) == expected
    assert expected == AJAIB_COSTS
    model = CostModel(name="sensitivity", fee=0.0015, slippage=0.0005, sell_tax=0.0011)
    sensitivity = Costs(Decimal("0.0015"), Decimal("0.0005"), Decimal("0.0011"), "sensitivity")
    assert Costs.from_model(model) == sensitivity


@pytest.mark.parametrize(
    ("fee", "slippage", "tax", "message"),
    [
        ("-0.001", "0", "0", "fee must be at least 0 and below 1"),
        ("1", "0", "0", "fee must be at least 0 and below 1"),
        ("0", "1", "0", "slippage must be at least 0 and below 1"),
        ("0", "0", "NaN", "sell_tax must be at least 0 and below 1"),
        ("0.6", "0", "0.4", r"fee \+ sell_tax must be below 1"),
    ],
)
def test_costs_reject_impossible_rates(fee: str, slippage: str, tax: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Costs(Decimal(fee), Decimal(slippage), Decimal(tax), "bad")


def test_costs_need_decimal_rates_and_a_name() -> None:
    with pytest.raises(TypeError, match="fee must be a Decimal"):
        Costs(0.003, Decimal(0), Decimal(0), "float")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="need a name"):
        Costs(Decimal(0), Decimal(0), Decimal(0), "")


# Single fills by hand -------------------------------------------------------------------------------------


def test_buy_by_hand() -> None:
    # Rp100,000 at Rp1,000,000 per unit. Cost per unit 1,000,000 x 1.001 x 1.003 = 1,004,003, and
    # 100,000 / 1,004,003 = 0.099601296012063708 97..., rounded down to 18 decimals.
    fill = buy_with_cash(Decimal(100_000), Decimal(1_000_000), AJAIB_COSTS)
    assert fill == Fill(
        side="buy",
        quantity=Decimal("0.099601296012063708"),
        mid_price_idr=Decimal(1_000_000),
        fill_price_idr=Decimal(1_001_000),
        gross_idr=Decimal("99700.90"),  # 0.099601296012063708 x 1,001,000 = 99,700.8973...
        fee_idr=Decimal("299.10"),  # 100,000 - 99,700.90; 0.3% of the gross is 299.1027
        tax_idr=Decimal(0),
        slippage_idr=Decimal("99.60"),  # 0.099601296012063708 x 1,000 = 99.6013
        cash_idr=Decimal(100_000),
    )
    # The scale each value is stored with (§5: rupiah 2 decimals, quantity 18, price 10).
    assert [str(value) for value in asdict(fill).values()][1:] == [
        "0.099601296012063708",
        "1000000.0000000000",
        "1001000.0000000000",
        "99700.90",
        "299.10",
        "0.00",
        "99.60",
        "100000.00",
    ]
    # The quantity is the most the cash pays for: 0.099601296012063708 x 1,004,003 = 99,999.99999999999902...
    # and one more 1e-18 unit would cost 100,000.000000000000027.
    with localcontext(prec=60):
        assert fill.quantity * 1_004_003 <= 100_000 < (fill.quantity + UNIT) * 1_004_003


def test_sell_by_hand() -> None:
    # 0.5 units at Rp1,000,000: gross 0.5 x 1,000,000 x 0.999 = 499,500; fee 0.3% = 1,498.50; PPh 0.21% =
    # 1,048.95; received 499,500 - 1,498.50 - 1,048.95 = 496,952.55. Slippage 0.5 x 1,000,000 x 0.1% = 500.
    fill = sell_all(Decimal("0.5"), Decimal(1_000_000), AJAIB_COSTS)
    assert fill == Fill(
        side="sell",
        quantity=Decimal("0.5"),
        mid_price_idr=Decimal(1_000_000),
        fill_price_idr=Decimal(999_000),
        gross_idr=Decimal("499500.00"),
        fee_idr=Decimal("1498.50"),
        tax_idr=Decimal("1048.95"),
        slippage_idr=Decimal("500.00"),
        cash_idr=Decimal("496952.55"),
    )


@pytest.mark.parametrize(
    ("price", "fee", "tax", "received"),
    [
        ("5", "0.02", "0.01", "4.97"),  # fee 0.015 is a tie and rounds up to the even 2 cents
        ("15", "0.04", "0.03", "14.93"),  # fee 0.045 is a tie and rounds down to the even 4 cents
        ("50", "0.15", "0.10", "49.75"),  # tax 0.105 is a tie and rounds down to 10 cents (half-up: 11)
    ],
)
def test_sell_rounds_each_amount_half_even(price: str, fee: str, tax: str, received: str) -> None:
    no_slippage = Costs(Decimal("0.003"), Decimal(0), Decimal("0.0021"), "no_slippage")
    fill = sell_all(Decimal(1), Decimal(price), no_slippage)
    assert (fill.gross_idr, fill.fee_idr, fill.tax_idr, fill.cash_idr) == (
        Decimal(price),
        Decimal(fee),
        Decimal(tax),
        Decimal(received),
    )


@pytest.mark.parametrize("price", ["0.000001", "0.15", "35000", "1500000000", "2000000000"])
def test_blueprint_example_round_trip_at_an_unchanged_price(price: str) -> None:
    """§5: buy for Rp100,000 and sell again at the same price.

    The Blueprint's Rp98,994.24 is the closed form 100,000 x KEEP = 98,994.2361 rounded once. Rounding the
    gross (99,501.6947 down to 99,501.69), the fee (298.5051 up to 298.51) and the tax (208.9535 down to
    208.95) separately gives Rp98,994.23 at every price, still within a cent of CostModel.net_return.
    """
    mid = Decimal(price)
    buy = buy_with_cash(Decimal(100_000), mid, AJAIB_COSTS)
    sell = sell_all(buy.quantity, mid, AJAIB_COSTS)
    assert (buy.gross_idr, buy.fee_idr, buy.cash_idr) == (Decimal("99700.90"), Decimal("299.10"), 100_000)
    assert (sell.gross_idr, sell.fee_idr, sell.tax_idr, sell.cash_idr) == (
        Decimal("99501.69"),
        Decimal("298.51"),
        Decimal("208.95"),
        Decimal("98994.23"),
    )
    loss = (buy.cash_idr - sell.cash_idr) / buy.cash_idr
    assert round(loss * 100, 4) == Decimal("1.0058")  # percent
    expected = 100_000 * (1 + AJAIB_ASSUMED.net_return(float(mid), float(mid)))
    assert abs(float(sell.cash_idr) - expected) < 0.01
    assert (100_000 * KEEP).quantize(CENT) == Decimal("98994.24")  # the Blueprint's figure


def test_the_mid_price_is_rounded_to_1e10_first() -> None:
    fill = buy_with_cash(Decimal(100_000), Decimal("0.123456789012345"), AJAIB_COSTS)
    assert str(fill.mid_price_idr) == "0.1234567890"
    assert str(fill.fill_price_idr) == "0.1235802458"  # 0.1234567890 x 1.001 = 0.123580245789
    # Every amount comes from the rounded price, so the stored fill can be recomputed from its own fields.
    assert buy_with_cash(fill.cash_idr, fill.mid_price_idr, AJAIB_COSTS) == fill


def test_gross_uses_the_unrounded_price_per_unit() -> None:
    # Selling 1e13 units at Rp0.0000012345: the price after slippage, 0.0000012332655, is stored as
    # 0.0000012333. The gross uses the exact price; the stored one would be off by 1e13 x 3.45e-11 = Rp345.
    fill = sell_all(Decimal(10**13), Decimal("0.0000012345"), AJAIB_COSTS)
    assert fill.fill_price_idr == Decimal("0.0000012333")
    assert fill.gross_idr == Decimal("12332655.00")
    assert cents(fill.quantity * fill.fill_price_idr) == Decimal("12333000.00")


@pytest.mark.parametrize(
    ("cash", "price", "message"),
    [
        ("0", "1000", "cash_idr must be positive"),
        ("-1.00", "1000", "cash_idr must be positive"),
        ("100.005", "1000", "cash_idr must be a multiple of 0.01"),
        ("100.00", "0", "mid_price_idr must be positive"),
        ("100.00", "-5", "mid_price_idr must be positive"),
        ("100.00", "NaN", "mid_price_idr must be positive"),
        ("100.00", "Infinity", "mid_price_idr must be positive"),
        ("100.00", "4E-11", "rounds to 0"),
        ("0.01", "1E+17", "buys less than 1E-18 units"),
    ],
)
def test_buy_rejects_impossible_orders(cash: str, price: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        buy_with_cash(Decimal(cash), Decimal(price), AJAIB_COSTS)


@pytest.mark.parametrize(
    ("quantity", "price", "message"),
    [
        ("0", "1000", "quantity must be positive"),
        ("-0.5", "1000", "quantity must be positive"),
        ("1E-19", "1000", "quantity must be a multiple of 1E-18"),
        ("0.5", "0", "mid_price_idr must be positive"),
    ],
)
def test_sell_rejects_impossible_orders(quantity: str, price: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        sell_all(Decimal(quantity), Decimal(price), AJAIB_COSTS)


def test_money_must_be_decimal() -> None:
    with pytest.raises(TypeError, match="cash_idr must be a Decimal"):
        buy_with_cash(100_000.0, Decimal(1000), AJAIB_COSTS)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="mid_price_idr must be a Decimal"):
        sell_all(Decimal(1), 1000.0, AJAIB_COSTS)  # type: ignore[arg-type]


def test_amounts_too_large_for_exact_arithmetic_raise() -> None:
    # 48 digits of quantity times 23 digits of price after slippage need 71 digits, more than the context
    # holds; the product raises instead of being rounded silently.
    quantity = Decimal("123456789012345678901234567890.123456789012345678")
    with pytest.raises(Inexact):
        sell_all(quantity, Decimal("1234567890.1234567891"), AJAIB_COSTS)


def test_tiny_sales_return_nothing_but_never_less() -> None:
    fill = sell_all(Decimal("1E-18"), Decimal(1000), AJAIB_COSTS)
    assert (fill.gross_idr, fill.fee_idr, fill.tax_idr, fill.cash_idr) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    ("side", "changes", "message"),
    [
        ("buy", {"side": "BUY"}, "side must be 'buy' or 'sell'"),
        ("buy", {"fee_idr": Decimal("299.11")}, r"a buy pays gross \+ fee = 100000.01, not 100000.00"),
        ("buy", {"tax_idr": Decimal("0.01")}, "a buy pays no sell tax"),
        ("buy", {"quantity": Decimal(0)}, "quantity must be positive"),
        ("buy", {"gross_idr": Decimal("99700.905")}, "gross_idr must be a multiple of 0.01"),
        ("sell", {"cash_idr": Decimal("496952.56")}, "a sell receives gross - fee - tax = 496952.55"),
        ("sell", {"tax_idr": Decimal("-1048.95")}, "tax_idr must be zero or positive"),
        (
            "sell",
            {"mid_price_idr": Decimal("1000000.00000000001")},
            "mid_price_idr must be a multiple of 1E-10",
        ),
    ],
)
def test_a_fill_checks_its_own_amounts(side: str, changes: dict[str, Any], message: str) -> None:
    if side == "buy":
        fill = buy_with_cash(Decimal(100_000), Decimal(1_000_000), AJAIB_COSTS)
    else:
        fill = sell_all(Decimal("0.5"), Decimal(1_000_000), AJAIB_COSTS)
    with pytest.raises(ValueError, match=message):
        replace(fill, **changes)


def test_market_and_liquidation_values() -> None:
    assert market_value(Decimal("0.5"), Decimal(1_000_000)) == Decimal("500000.00")
    assert liquidation_value(Decimal("0.5"), Decimal(1_000_000), AJAIB_COSTS) == Decimal("496952.55")
    assert market_value(Decimal("0.25"), Decimal("0.1")) == Decimal("0.02")  # 0.025 rounds half-even
    assert market_value(Decimal(0), Decimal(1_000_000)) == 0
    assert liquidation_value(Decimal(0), Decimal(1_000_000), AJAIB_COSTS) == 0
    with pytest.raises(ValueError, match="quantity must be zero or positive"):
        market_value(Decimal(-1), Decimal(1_000_000))
    with pytest.raises(ValueError, match="mid_price_idr must be positive"):
        liquidation_value(Decimal(0), Decimal(0), AJAIB_COSTS)


# Sleeves --------------------------------------------------------------------------------------------------


def test_a_sleeve_spends_all_its_cash_on_entry_and_sells_everything_on_exit() -> None:
    start = Sleeve("BTC", Decimal(100_000))
    assert not start.holding
    buy = buy_with_cash(start.cash_idr, Decimal(1_500_000_000), AJAIB_COSTS)
    held = apply(start, buy)
    assert held == Sleeve("BTC", Decimal(0), Decimal("0.000066400864008042"))
    assert held.holding
    sell = sell_all(held.quantity, Decimal(1_650_000_000), AJAIB_COSTS)  # 10% higher
    # gross 0.000066400864008042 x 1,650,000,000 x 0.999 = 109,451.864...; fee 328.36; tax 229.85
    assert (sell.gross_idr, sell.fee_idr, sell.tax_idr, sell.cash_idr) == (
        Decimal("109451.86"),
        Decimal("328.36"),
        Decimal("229.85"),
        Decimal("108893.65"),
    )
    closed = apply(held, sell)
    assert closed == Sleeve("BTC", Decimal("108893.65"))
    assert not closed.holding
    assert replay("BTC", Decimal(100_000), [buy, sell]) == closed


def test_sleeve_values() -> None:
    sleeve = Sleeve("BTC", Decimal("10.00"), Decimal("0.5"))
    assert sleeve.market_value_idr(Decimal(1_000_000)) == Decimal("500010.00")
    assert sleeve.liquidation_value_idr(Decimal(1_000_000), AJAIB_COSTS) == Decimal("496962.55")
    cash_only = Sleeve("BTC", Decimal("10.00"))
    assert cash_only.market_value_idr(Decimal(1_000_000)) == Decimal("10.00")
    assert cash_only.liquidation_value_idr(Decimal(1_000_000), AJAIB_COSTS) == Decimal("10.00")


def test_apply_rejects_fills_the_sleeve_cannot_take() -> None:
    start = Sleeve("BTC", Decimal(100_000))
    buy = buy_with_cash(start.cash_idr, Decimal(1_500_000_000), AJAIB_COSTS)
    held = apply(start, buy)
    with pytest.raises(ValueError, match="BTC: buy while holding"):
        apply(held, buy)
    with pytest.raises(ValueError, match=r"a buy spends all of the cash 90000\.00, not 100000\.00"):
        apply(Sleeve("BTC", Decimal("90000.00")), buy)
    with pytest.raises(ValueError, match="without a position"):
        apply(start, sell_all(buy.quantity, Decimal(1_500_000_000), AJAIB_COSTS))
    with pytest.raises(ValueError, match="does not close the position"):
        apply(held, sell_all(buy.quantity - UNIT, Decimal(1_500_000_000), AJAIB_COSTS))


def test_replay_names_the_fill_that_cannot_follow() -> None:
    buy = buy_with_cash(Decimal(100_000), Decimal(1_500_000_000), AJAIB_COSTS)
    with pytest.raises(ValueError, match=r"^fill 1: BTC: buy while holding"):
        replay("BTC", Decimal(100_000), [buy, buy])


@pytest.mark.parametrize(
    ("asset", "cash", "quantity", "message"),
    [
        ("", "0", "0", "needs an asset"),
        ("BTC", "-0.01", "0", "cash_idr must be zero or positive"),
        ("BTC", "0.001", "0", "cash_idr must be a multiple of 0.01"),
        ("BTC", "0", "-1E-18", "quantity must be zero or positive"),
        ("BTC", "0", "1E-19", "quantity must be a multiple of 1E-18"),
    ],
)
def test_sleeve_rejects_impossible_balances(asset: str, cash: str, quantity: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Sleeve(asset, Decimal(cash), Decimal(quantity))


def test_fills_fit_the_metrics_records() -> None:
    """A Fill gives a FillRecord directly; the round trip's P/L is the sleeve's change in cash."""
    buy = buy_with_cash(Decimal(100_000), Decimal(1_500_000_000), AJAIB_COSTS)
    sell = sell_all(buy.quantity, Decimal(1_400_000_000), AJAIB_COSTS)
    records = [
        FillRecord(
            asset="BTC",
            side=fill.side,
            time=T0 + timedelta(hours=4 * index),
            quantity=fill.quantity,
            cash_idr=fill.cash_idr,
        )
        for index, fill in enumerate((buy, sell))
    ]
    closed, open_legs = round_trips(records)
    assert open_legs == []
    assert [trip.pnl_idr for trip in closed] == [
        replay("BTC", Decimal(100_000), [buy, sell]).cash_idr - 100_000
    ]


# Monotonic proceeds ---------------------------------------------------------------------------------------


def test_proceeds_never_fall_as_the_gross_rises_over_a_full_rounding_period() -> None:
    """A higher sell price never returns less with the ajaib_assumed_v1 rates.

    Every extra Rp200 (20,000 cents) of gross adds exactly 60 cents of fee and 42 cents of tax. Both are
    even, so half-even ties fall the same way and the one-cent steps of the proceeds repeat every 20,000
    cents of gross. Sweeping one full period covers every gross, so every price.
    """
    previous = Decimal(0)
    with localcontext(prec=60):
        for step in range(1, 20_002):
            gross = Decimal(step) * CENT
            fill = sell_all(Decimal(1), (gross / (1 - SLIPPAGE)).quantize(TICK), AJAIB_COSTS)
            assert fill.gross_idr == gross
            assert fill.cash_idr >= previous, gross
            previous = fill.cash_idr


def test_other_rates_can_return_a_cent_less_for_a_higher_price() -> None:
    """Rounding fee and tax separately is only monotone for some rates (see the sell_all docstring)."""
    equal_rates = Costs(Decimal("0.005"), Decimal(0), Decimal("0.005"), "fee_equals_tax")
    assert sell_all(Decimal(1), Decimal("1.00"), equal_rates).cash_idr == Decimal("1.00")
    assert sell_all(Decimal(1), Decimal("1.01"), equal_rates).cash_idr == Decimal("0.99")


# Random sequences -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Run:
    """One random sequence: the starting cash, its fills in order and the sleeve after each fill."""

    initial_cash: Decimal
    fills: tuple[Fill, ...]
    sleeves: tuple[Sleeve, ...]


def random_price(rng: random.Random) -> Decimal:
    """Rp0.000001 to Rp2,000,000,000: 10 significant digits rounded to the 1e-10 grid. The decades from
    10^-6 to 10^9 are equally likely; Rp10^9 to Rp2 x 10^9 gets a ninth of a decade's weight."""
    while True:
        price = Decimal(rng.randint(10**9, 10**10 - 1)).scaleb(rng.randint(-15, 0)).quantize(TICK)
        if price <= MAX_PRICE:
            return price


def random_cash(rng: random.Random) -> Decimal:
    """Rp1,000 to Rp10,000,000 in whole cents, each decade equally likely."""
    decade = rng.randint(3, 6)
    return Decimal(rng.randint(10 ** (decade + 2), 10 ** (decade + 3))).scaleb(-2)


def next_price(rng: random.Random, price: Decimal) -> Decimal:
    """``price`` times a factor from 0.5 to 2 in steps of 0.001, kept within the price range."""
    with localcontext(prec=60):
        moved = (price * rng.randint(500, 2000) / 1000).quantize(TICK)
    return min(max(moved, MIN_PRICE), MAX_PRICE)


def next_fill(sleeve: Sleeve, price: Decimal) -> Fill:
    if sleeve.holding:
        return sell_all(sleeve.quantity, price, AJAIB_COSTS)
    return buy_with_cash(sleeve.cash_idr, price, AJAIB_COSTS)


def generate_runs(count: int = SEQUENCES, seed: int = SEED) -> list[Run]:
    """``count`` sequences of alternating fills, starting with a buy of Rp1,000 to Rp10,000,000.

    One in ten is a single round trip between two independent prices, so any rise or fall within the range
    occurs, down to sales worth less than half a cent. The others have 1 to 8 fills along a random walk.
    """
    rng = random.Random(seed)
    runs: list[Run] = []
    for _ in range(count):
        initial = random_cash(rng)
        if rng.random() < 0.1:
            prices = [random_price(rng), random_price(rng)]
        else:
            prices = [random_price(rng)]
            for _ in range(rng.randint(0, 7)):
                prices.append(next_price(rng, prices[-1]))
        sleeve = Sleeve(ASSET, initial)
        fills: list[Fill] = []
        sleeves: list[Sleeve] = []
        for price in prices:
            fill = next_fill(sleeve, price)
            sleeve = apply(sleeve, fill)
            fills.append(fill)
            sleeves.append(sleeve)
        runs.append(Run(initial, tuple(fills), tuple(sleeves)))
    return runs


@pytest.fixture(scope="module")
def runs() -> list[Run]:
    return generate_runs()


def test_random_sequences_reach_the_interesting_cases(runs: list[Run]) -> None:
    fills = [fill for run in runs for fill in run.fills]
    assert len(runs) >= 10_000
    assert sum(fill.side == "buy" for fill in fills) > 20_000
    assert sum(fill.side == "sell" for fill in fills) > 15_000
    assert min(fill.mid_price_idr for fill in fills) < Decimal("0.000002")
    assert max(fill.mid_price_idr for fill in fills) > Decimal(1_900_000_000)
    assert min(run.initial_cash for run in runs) < 1_100
    assert max(run.initial_cash for run in runs) > 9_900_000
    assert any(fill.side == "sell" and fill.cash_idr == 0 for fill in fills)  # worth less than half a cent


def test_cash_and_quantity_are_never_negative(runs: list[Run]) -> None:
    for number, run in enumerate(runs):
        for fill, sleeve in zip(run.fills, run.sleeves, strict=True):
            assert sleeve.cash_idr >= 0, (number, sleeve)
            assert sleeve.quantity >= 0, (number, sleeve)
            assert sleeve.holding == (fill.side == "buy"), (number, sleeve)


def test_final_cash_is_initial_cash_minus_buys_plus_sells(runs: list[Run]) -> None:
    with localcontext(prec=100):
        for number, run in enumerate(runs):
            bought = sum((fill.cash_idr for fill in run.fills if fill.side == "buy"), Decimal(0))
            sold = sum((fill.cash_idr for fill in run.fills if fill.side == "sell"), Decimal(0))
            final, last = run.sleeves[-1], run.fills[-1]
            assert final.cash_idr == run.initial_cash - bought + sold, number
            assert final.quantity == (last.quantity if last.side == "buy" else 0), number


def test_replay_rebuilds_every_sequence_exactly(runs: list[Run]) -> None:
    for number, run in enumerate(runs):
        final = run.sleeves[-1]
        assert replay(ASSET, run.initial_cash, run.fills) == final, number
        assert replay(ASSET, run.initial_cash, [stored(fill) for fill in run.fills]) == final, number
        for fill, before in zip(run.fills, (Sleeve(ASSET, run.initial_cash), *run.sleeves), strict=False):
            assert next_fill(before, fill.mid_price_idr) == fill, number  # same inputs, same fill


def test_buys_spend_exactly_the_cash(runs: list[Run]) -> None:
    with localcontext(prec=100):
        for number, run in enumerate(runs):
            for fill in run.fills:
                if fill.side != "buy":
                    continue
                price = fill.mid_price_idr
                unit_cost = price * (1 + SLIPPAGE) * (1 + FEE)
                assert fill.quantity * unit_cost <= fill.cash_idr < (fill.quantity + UNIT) * unit_cost, number
                assert fill.gross_idr == cents(fill.quantity * price * (1 + SLIPPAGE)), number
                assert fill.gross_idr + fill.fee_idr == fill.cash_idr, number
                assert abs(fill.fee_idr - fill.gross_idr * FEE) <= CENT, number
                assert fill.slippage_idr == cents(fill.quantity * price * SLIPPAGE), number
                assert fill.tax_idr == 0, number


def test_sells_follow_the_cost_formula(runs: list[Run]) -> None:
    with localcontext(prec=100):
        for number, run in enumerate(runs):
            for fill in run.fills:
                if fill.side != "sell":
                    continue
                price = fill.mid_price_idr
                assert fill.gross_idr == cents(fill.quantity * price * (1 - SLIPPAGE)), number
                assert fill.fee_idr == cents(fill.gross_idr * FEE), number
                assert fill.tax_idr == cents(fill.gross_idr * TAX), number
                assert fill.cash_idr == fill.gross_idr - fill.fee_idr - fill.tax_idr >= 0, number
                assert fill.slippage_idr == cents(fill.quantity * price * SLIPPAGE), number


def test_a_higher_sell_price_never_returns_less(runs: list[Run]) -> None:
    rng = random.Random(SEED + 1)
    with localcontext(prec=60):
        for number, run in enumerate(runs):
            for fill in run.fills:
                if fill.side != "sell":
                    continue
                price = fill.mid_price_idr
                higher = (price * (1 + Decimal(rng.randint(1, 10_000)) / 1_000_000)).quantize(TICK)
                for better in (price + TICK, higher):
                    assert sell_all(fill.quantity, better, AJAIB_COSTS).cash_idr >= fill.cash_idr, number


def test_a_round_trip_at_an_unchanged_price_costs_what_the_cost_model_says(runs: list[Run]) -> None:
    with localcontext(prec=100):
        for number, run in enumerate(runs):
            for fill in run.fills:
                if fill.side != "buy":
                    continue
                back = sell_all(fill.quantity, fill.mid_price_idr, AJAIB_COSTS).cash_idr
                tolerance = ROUND_TRIP_TOLERANCE + UNIT * fill.mid_price_idr
                assert abs(back - fill.cash_idr * KEEP) <= tolerance, number
                price = float(fill.mid_price_idr)
                model = float(fill.cash_idr) * (1 + AJAIB_ASSUMED.net_return(price, price))
                assert abs(float(back) - model) <= float(tolerance) + 1e-6, number


def test_value_is_cash_plus_quantity_times_price(runs: list[Run]) -> None:
    """§13: value = cash + quantity x price; the liquidation value takes the costs of selling off that."""
    rng = random.Random(SEED + 2)
    with localcontext(prec=100):
        for number, run in enumerate(runs):
            final = run.sleeves[-1]
            for price in (run.fills[-1].mid_price_idr, random_price(rng)):
                value = final.market_value_idr(price)
                assert value == final.cash_idr + cents(final.quantity * price), number
                liquidation = final.liquidation_value_idr(price, AJAIB_COSTS)
                assert liquidation <= value, number
                if not final.holding:
                    assert liquidation == value == final.cash_idr, number

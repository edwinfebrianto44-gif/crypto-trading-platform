"""Weighted-average accounting: worked examples and property tests (DATABASE_DESIGN §4 invariants)."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.portfolio.ledger import DUST, Entry, LedgerError, Position, rebuild

T0 = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)
D = Decimal


def buy(
    seq: int, cash: str | None, qty: str | None = None, *, minutes: int = 0, estimated: bool = False
) -> Entry:
    return Entry(
        seq=seq,
        side="buy",
        executed_at=T0 + timedelta(minutes=minutes or seq),
        cash_idr=None if cash is None else D(cash),
        quantity=None if qty is None else D(qty),
        quantity_estimated=estimated,
    )


def sell(
    seq: int, cash: str | None, *, qty: str | None = None, fraction: str | None = None, minutes: int = 0
) -> Entry:
    return Entry(
        seq=seq,
        side="sell",
        executed_at=T0 + timedelta(minutes=minutes or seq),
        cash_idr=None if cash is None else D(cash),
        quantity=None if qty is None else D(qty),
        sell_fraction=None if fraction is None else D(fraction),
    )


def test_the_example_from_the_command_design() -> None:
    """/beli BTC 10000 qty=0,00000667, then /jual BTC 50% terima=6000 (TELEGRAM_COMMAND_DESIGN §6)."""
    position = rebuild([buy(12, "10000", "0.00000667"), sell(13, "6000", fraction="0.5")])
    sale = position.sale(13)
    assert sale is not None
    assert (sale.cost_out_idr, sale.realized_idr) == (D("5000.00"), D("1000.00"))
    assert sale.realized_pct == D(20)
    assert position.cost_basis_idr == D("5000.00")
    assert position.quantity == D("0.000003335")
    assert position.avg_cost_idr is not None
    assert position.avg_cost_idr.quantize(D(1)) == D("1499250375")
    assert (position.status, position.is_complete) == ("open", True)


def test_buy_without_quantity_is_incomplete_but_percent_sales_still_give_exact_pnl() -> None:
    position = rebuild([buy(1, "10000"), buy(2, "25000"), sell(3, "21000", fraction="0.5")])
    assert position.quantity is None
    assert position.cost_basis_idr == D("17500.00")
    assert position.realized_pnl_idr == D("3500.00")
    assert position.incomplete_transactions == 2
    closed = rebuild([buy(1, "10000"), sell(2, "12500", fraction="1")])
    assert (closed.status, closed.quantity, closed.cost_basis_idr, closed.realized_pnl_idr) == (
        "closed",
        D(0),
        D("0.00"),
        D("2500.00"),
    )


def test_unknown_values_are_not_guessed() -> None:
    no_cash = rebuild([buy(1, "10000", "0.001"), sell(2, None, qty="0.0005")])
    assert no_cash.realized_pnl_idr is None
    assert no_cash.cost_basis_idr == D("5000.00")
    assert no_cash.incomplete_transactions == 1
    estimated = rebuild([buy(1, "10000", "0.0000066", estimated=True)])
    assert estimated.quantity_estimated
    assert not estimated.is_complete


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ([buy(1, "10000", "0.0001"), sell(2, "5000", qty="0.5")], "exceeds_balance"),
        ([sell(1, "5000", fraction="0.5")], "no_position"),
        ([buy(1, "10000"), sell(2, "5000", qty="0.0001")], "quantity_unknown"),
        ([buy(1, "10000", "0.0001"), sell(2, "5000")], "sell_amount_missing"),
        # A sale dated before the purchase.
        ([buy(2, "10000", "0.0001", minutes=30), sell(3, "5000", fraction="1", minutes=10)], "no_position"),
    ],
)
def test_impossible_ledgers_are_rejected(entries: list[Entry], reason: str) -> None:
    with pytest.raises(LedgerError) as excinfo:
        rebuild(entries)
    assert excinfo.value.reason == reason


def test_back_dated_transactions_are_ordered_by_execution_time() -> None:
    late_buy_first = [sell(3, "6000", fraction="0.5", minutes=20), buy(4, "10000", "0.001", minutes=10)]
    assert rebuild(late_buy_first).realized_pnl_idr == D("1000.00")


def test_a_closed_position_reopens_from_zero() -> None:
    position = rebuild([buy(1, "10000", "0.001"), sell(2, "9000", qty="0.001"), buy(3, "20000", "0.002")])
    assert (position.quantity, position.cost_basis_idr, position.realized_pnl_idr) == (
        D("0.002"),
        D("20000.00"),
        D("-1000.00"),
    )
    assert position.opened_at == T0 + timedelta(minutes=3)


# --------------------------------------------------------------------------- property tests

SEQUENCES = 10_000


def _random_history(rng: random.Random, *, close: bool) -> list[Entry]:
    entries: list[Entry] = []
    held = D(0)
    minutes = 0
    for seq in range(1, rng.randint(1, 7) + 1):
        minutes += rng.randint(1, 600)
        moment = T0 + timedelta(minutes=minutes)
        cash = D(rng.randint(100_000, 500_000_000)) / 100
        if held == 0 or rng.random() < 0.5:
            quantity = D(rng.randint(1, 10**9)) / D(10**10)
            entries.append(Entry(seq, "buy", moment, cash_idr=cash, quantity=quantity))
            held += quantity
        elif rng.random() < 0.4:
            fraction = rng.choice([D("0.1"), D("0.25"), D("0.5"), D("0.75"), D(1)])
            entries.append(Entry(seq, "sell", moment, cash_idr=cash, sell_fraction=fraction))
            held = D(0) if fraction == 1 else held * (1 - fraction)
        else:
            quantity = (held * D(rng.randint(1, 100)) / 100).quantize(D("1e-18"))
            if quantity <= 0:
                continue
            entries.append(Entry(seq, "sell", moment, cash_idr=cash, quantity=quantity))
            # Mirror the ledger: a remainder below DUST closes the position.
            held = D(0) if held - quantity < DUST else held - quantity
    if close and held > 0:
        moment = T0 + timedelta(minutes=minutes + 1)
        entries.append(Entry(len(entries) + 100, "sell", moment, cash_idr=D("1000.00"), sell_fraction=D(1)))
    return entries


def test_rebuild_is_deterministic_and_never_negative() -> None:
    rng = random.Random(20261210)
    for case in range(SEQUENCES):
        entries = _random_history(rng, close=case % 2 == 0)
        position = rebuild(entries)
        # 1. Deterministic: same result again and in any input order.
        shuffled = entries[:]
        rng.shuffle(shuffled)
        assert rebuild(shuffled) == position
        # 2. Quantity and open cost never negative, after every transaction.
        for end in range(1, len(entries) + 1):
            prefix = rebuild(entries[:end])
            assert prefix.quantity is not None
            assert prefix.quantity >= 0
            assert prefix.cost_basis_idr is not None
            assert prefix.cost_basis_idr >= 0


def test_a_closed_position_realizes_money_received_minus_money_spent() -> None:
    """3. Once closed: realized P/L = sum of sale proceeds - sum of purchase costs."""
    rng = random.Random(3)
    for _ in range(SEQUENCES):
        entries = _random_history(rng, close=True)
        position = rebuild(entries)
        assert not position.holding
        sold = sum((e.cash_idr or D(0) for e in entries if e.side == "sell"), D(0))
        bought = sum((e.cash_idr or D(0) for e in entries if e.side == "buy"), D(0))
        assert position.realized_pnl_idr == (sold - bought).quantize(D("0.01"))
        assert (position.quantity, position.cost_basis_idr) == (D(0), D("0.00"))


def _accounting(position: Position) -> tuple[object, ...]:
    """Every number of a position except the transaction IDs it refers to."""
    return (
        position.quantity,
        position.cost_basis_idr,
        position.realized_pnl_idr,
        position.total_bought_idr,
        position.total_sold_idr,
        position.transactions,
        position.incomplete_transactions,
        position.holding,
        position.opened_at,
        position.last_transaction_at,
        tuple((sale.cost_out_idr, sale.realized_idr) for sale in position.sales),
    )


def test_void_equals_a_ledger_without_the_transaction() -> None:
    """4. The store voids a row by rebuilding from the other rows, which leaves a gap in the IDs. The result
    must equal a ledger in which the transaction was never recorded (IDs without the gap). The same check
    against the database is in tests/integration/test_portfolio_store.py."""
    rng = random.Random(7)
    checked = 0
    for _ in range(3 * SEQUENCES):
        entries = _random_history(rng, close=False)
        if len(entries) < 2:
            continue
        victim = rng.randrange(len(entries))
        kept = [e for i, e in enumerate(entries) if i != victim]
        never_recorded = [replace(e, seq=n) for n, e in enumerate(kept, start=1)]
        try:
            after_void = rebuild(kept)
        except LedgerError:
            # The store refuses such a void (void_blocked); the shorter ledger is impossible as well.
            with pytest.raises(LedgerError):
                rebuild(never_recorded)
            continue
        assert _accounting(after_void) == _accounting(rebuild(never_recorded))
        checked += 1
        if checked == SEQUENCES:
            break
    assert checked == SEQUENCES


def test_selling_in_two_halves_equals_selling_everything_once() -> None:
    """5. Two sales of half the quantity, each with half the money, = one sale of everything."""
    rng = random.Random(11)
    for _ in range(SEQUENCES):
        buys = [
            Entry(
                i,
                "buy",
                T0 + timedelta(minutes=i),
                cash_idr=D(rng.randint(1000, 10**7)),
                quantity=D(rng.randint(1, 10**8)) / D(10**8),
            )
            for i in range(1, rng.randint(1, 4) + 1)
        ]
        held = sum((e.quantity or D(0) for e in buys), D(0))
        cash = D(rng.randint(1000, 2 * 10**7))
        late = T0 + timedelta(days=1)
        once = rebuild([*buys, Entry(50, "sell", late, cash_idr=cash, quantity=held)])
        halves = rebuild(
            [
                *buys,
                Entry(50, "sell", late, cash_idr=cash / 2, quantity=held / 2),
                Entry(51, "sell", late, cash_idr=cash / 2, quantity=held / 2),
            ]
        )
        by_fraction = rebuild(
            [
                *buys,
                Entry(50, "sell", late, cash_idr=cash / 2, sell_fraction=D("0.5")),
                Entry(51, "sell", late, cash_idr=cash / 2, sell_fraction=D(1)),
            ]
        )
        for other in (halves, by_fraction):
            assert other.realized_pnl_idr == once.realized_pnl_idr
            assert (other.quantity, other.cost_basis_idr, other.holding) == (D(0), D("0.00"), False)


def test_a_sale_by_quantity_is_refused_while_the_quantity_is_only_an_estimate() -> None:
    estimated = buy(1, "10000", "0.0000066667", estimated=True)
    with pytest.raises(LedgerError) as excinfo:
        rebuild([estimated, sell(2, "11000", qty="0.0000066")])
    assert excinfo.value.reason == "quantity_estimated"
    # A percentage sale needs only the cost, so it stays exact.
    assert rebuild([estimated, sell(2, "11000", fraction="1")]).realized_pnl_idr == D("1000.00")

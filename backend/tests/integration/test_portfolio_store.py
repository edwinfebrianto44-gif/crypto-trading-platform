"""Ledger store against the real database: a void leaves the position exactly as if the transaction had
never been recorded (DATABASE_DESIGN §4 invariant 4, checked where the void really happens).

Each random history is recorded twice: in full under one asset (then one transaction is voided), and without
that transaction under another asset. Both stored positions must be equal, and the void must be refused
exactly when the shorter history is impossible (a later sale depends on the voided purchase).
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import PortfolioPosition, PortfolioTransaction
from app.portfolio import store
from app.portfolio.ledger import DUST, LedgerError
from app.portfolio.parser import Trade

pytestmark = pytest.mark.integration
D = Decimal
T0 = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
HISTORIES = 60
# Everything the accounting decides; ledger_seq differs on purpose (the two copies have different IDs).
FIELDS = (
    "quantity",
    "quantity_estimated",
    "cost_basis_idr",
    "avg_cost_idr",
    "realized_pnl_idr",
    "total_bought_idr",
    "total_sold_idr",
    "fees_known_idr",
    "taxes_known_idr",
    "transactions",
    "incomplete_transactions",
    "status",
    "is_complete",
    "opened_at",
    "last_transaction_at",
)


def random_history(rng: random.Random) -> list[Trade]:
    trades: list[Trade] = []
    held = D(0)
    moment = T0
    for _ in range(rng.randint(2, 7)):
        moment += timedelta(minutes=rng.randint(1, 600))
        cash = D(rng.randint(100_000, 50_000_000)) / 100
        if held == 0 or rng.random() < 0.5:
            quantity = D(rng.randint(1, 10**9)) / D(10**10)
            trades.append(Trade("buy", "X", cash_idr=cash, quantity=quantity, executed_at=moment))
            held += quantity
        elif rng.random() < 0.4:
            fraction = rng.choice([D("0.25"), D("0.5"), D(1)])
            trades.append(Trade("sell", "X", cash_idr=cash, sell_fraction=fraction, executed_at=moment))
            held = D(0) if fraction == 1 else held * (1 - fraction)
        else:
            quantity = (held * D(rng.randint(1, 100)) / 100).quantize(D("1e-18"))
            if quantity <= 0:
                continue
            trades.append(Trade("sell", "X", cash_idr=cash, quantity=quantity, executed_at=moment))
            held = D(0) if held - quantity < DUST else held - quantity
    return trades


async def record(sessions: async_sessionmaker[AsyncSession], asset: str, trades: list[Trade]) -> bool:
    """Record ``trades`` in one database transaction; False (nothing kept) when the ledger refuses one."""
    try:
        async with sessions() as session, session.begin():
            portfolio = await store.portfolio_by_code(session, "utama")
            for n, trade in enumerate(trades):
                assert trade.executed_at is not None
                await store.record_trade(
                    session,
                    portfolio=portfolio,
                    trade=replace(trade, asset=asset),
                    executed_at=trade.executed_at,
                    idempotency_key=f"test:{asset}:{n}",
                    parse_method="command",
                    source_update_id=None,
                    source_text=None,
                )
    except LedgerError:
        return False
    return True


async def void(sessions: async_sessionmaker[AsyncSession], asset: str, n: int) -> bool:
    try:
        async with sessions() as session, session.begin():
            query = select(PortfolioTransaction).where(
                PortfolioTransaction.idempotency_key == f"test:{asset}:{n}"
            )
            tx = (await session.execute(query)).scalar_one()
            await store.void_transaction(session, tx, reason="test", now=T0 + timedelta(days=30))
    except LedgerError:
        return False
    return True


async def stored(sessions: async_sessionmaker[AsyncSession], asset: str) -> dict[str, Any] | None:
    async with sessions() as session:
        query = select(PortfolioPosition).where(PortfolioPosition.asset_symbol == asset)
        row = (await session.execute(query)).scalar_one_or_none()
    return None if row is None else {name: getattr(row, name) for name in (*FIELDS, "ledger_seq")}


async def test_a_void_equals_never_recording_the_transaction(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    rng = random.Random(20261210)
    outcomes = {"voided": 0, "refused": 0}
    for case in range(HISTORIES):
        trades = random_history(rng)
        full, without = f"VA{case:03d}", f"VB{case:03d}"
        assert await record(sessions, full, trades)
        before = await stored(sessions, full)
        victim = rng.randrange(len(trades))
        possible = await record(sessions, without, trades[:victim] + trades[victim + 1 :])

        voided = await void(sessions, full, victim)

        assert voided == possible, (case, victim)
        after = await stored(sessions, full)
        assert after is not None
        if voided:
            expected = await stored(sessions, without)
            if expected is None:  # the history had one transaction left out and nothing else
                assert (after["transactions"], after["status"]) == (0, "closed")
            else:
                assert {k: after[k] for k in FIELDS} == {k: expected[k] for k in FIELDS}, (case, victim)
            outcomes["voided"] += 1
        else:
            assert after == before
            outcomes["refused"] += 1
    # Both branches must really be exercised.
    assert outcomes["voided"] >= HISTORIES // 2
    assert outcomes["refused"] >= 3

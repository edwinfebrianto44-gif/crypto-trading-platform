"""Durable record of every order, in one SQLite file.

The order is written before it is sent, so a crash can never hide one. Limits and positions are computed
from these rows. Simulated and real orders share the table but are never mixed: every query names a mode.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from app.connectors.indodax.trade import Fills, Side
from app.core.timefmt import WIB

ZERO = Decimal(0)
SENDING = "SENDING"  # written, outcome not confirmed
OPEN = "OPEN"  # accepted, not finished or not settled
DONE = "DONE"  # finished; fills (possibly none) are final
REJECTED = "REJECTED"  # the exchange refused it
UNRESOLVED = (SENDING, OPEN)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    client_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('dry_run', 'live')),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    price TEXT NOT NULL,
    quantity TEXT NOT NULL,
    state TEXT NOT NULL,
    filled TEXT NOT NULL DEFAULT '0',
    quote_idr TEXT NOT NULL DEFAULT '0',
    fee_idr TEXT NOT NULL DEFAULT '0',
    created_at TEXT NOT NULL,
    settled_at TEXT,
    note TEXT NOT NULL DEFAULT ''
)
"""


@dataclass(frozen=True, slots=True)
class OrderRow:
    client_id: str
    mode: str
    symbol: str
    side: Side
    price: Decimal
    quantity: Decimal
    state: str
    filled: Decimal
    quote_idr: Decimal
    fee_idr: Decimal
    created_at: datetime
    settled_at: datetime | None
    note: str


@dataclass(frozen=True, slots=True)
class Position:
    quantity: Decimal = ZERO
    cost_idr: Decimal = ZERO  # including fees


@dataclass(frozen=True, slots=True)
class Book:
    """What the journal says about one mode at one moment."""

    positions: dict[str, Position]
    realized_today_idr: Decimal
    buys_today: int
    unresolved: tuple[str, ...]


def build_book(rows: list[OrderRow], today: date) -> Book:
    positions: dict[str, Position] = {}
    realized = ZERO
    buys = 0
    for row in rows:
        if row.side == "BUY" and row.state != REJECTED and row.created_at.astimezone(WIB).date() == today:
            buys += 1
    finished = [r for r in rows if r.state == DONE and r.filled > 0]
    for row in sorted(finished, key=lambda r: r.settled_at or r.created_at):
        held = positions.get(row.symbol, Position())
        if row.side == "BUY":
            positions[row.symbol] = Position(
                held.quantity + row.filled, held.cost_idr + row.quote_idr + row.fee_idr
            )
            continue
        share = min(row.filled / held.quantity, Decimal(1)) if held.quantity else ZERO
        cost = held.cost_idr * share
        positions[row.symbol] = Position(max(held.quantity - row.filled, ZERO), held.cost_idr - cost)
        if (row.settled_at or row.created_at).astimezone(WIB).date() == today:
            realized += row.quote_idr - row.fee_idr - cost
    return Book(
        positions={symbol: p for symbol, p in positions.items() if p.quantity > 0},
        realized_today_idr=realized,
        buys_today=buys,
        unresolved=tuple(r.client_id for r in rows if r.state in UNRESOLVED),
    )


class Journal:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Other processes cannot write between the limit check and the insert."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def rows(self, mode: str) -> list[OrderRow]:
        found = self._db.execute("SELECT * FROM orders WHERE mode = ? ORDER BY created_at, rowid", (mode,))
        return [_row(r) for r in found]

    def book(self, mode: str, now: datetime) -> Book:
        return build_book(self.rows(mode), now.astimezone(WIB).date())

    def add(
        self,
        *,
        client_id: str,
        mode: str,
        symbol: str,
        side: Side,
        price: Decimal,
        quantity: Decimal,
        now: datetime,
    ) -> None:
        self._db.execute(
            "INSERT INTO orders (client_id, mode, symbol, side, price, quantity, state, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (client_id, mode, symbol, side, str(price), str(quantity), SENDING, now.isoformat()),
        )

    def set_state(self, client_id: str, state: str, note: str = "") -> None:
        self._db.execute(
            "UPDATE orders SET state = ?, note = ? WHERE client_id = ?", (state, note[:300], client_id)
        )

    def settle(self, client_id: str, fills: Fills, now: datetime, note: str = "") -> None:
        self._db.execute(
            "UPDATE orders SET state = ?, filled = ?, quote_idr = ?, fee_idr = ?, settled_at = ?, note = ?"
            " WHERE client_id = ?",
            (
                DONE,
                str(fills.quantity),
                str(fills.quote_idr),
                str(fills.fee_idr),
                now.isoformat(),
                note[:300],
                client_id,
            ),
        )


def _row(r: sqlite3.Row) -> OrderRow:
    return OrderRow(
        client_id=r["client_id"],
        mode=r["mode"],
        symbol=r["symbol"],
        side=r["side"],
        price=Decimal(r["price"]),
        quantity=Decimal(r["quantity"]),
        state=r["state"],
        filled=Decimal(r["filled"]),
        quote_idr=Decimal(r["quote_idr"]),
        fee_idr=Decimal(r["fee_idr"]),
        created_at=datetime.fromisoformat(r["created_at"]),
        settled_at=datetime.fromisoformat(r["settled_at"]) if r["settled_at"] else None,
        note=r["note"],
    )

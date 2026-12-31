"""Virtual account with the Donchian 20/10 rule, next to the frozen paper run and independent of it.

Run on the host every hour: ``python -m app.virtual.donchian tick``; ``status`` prints the account.
Public Binance prices only: no exchange key, no order endpoint, no access to the paper run's database.

Rule, per asset with its own Rp100,000 sleeve, decided once per closed UTC day (07:00 WIB):
- buy with the whole sleeve when the daily close is above the highest high of the 20 days before it;
- sell everything when the daily close is below the lowest low of the 10 days before it.
A fill uses the open of the first 1m candle after the decision, with the paper run's cost model.

``--realtime`` is a separate account with the same channels, but it compares every closed 1m candle with them
instead of waiting for the daily close. ``run`` keeps it going (one check per minute).
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx

from app.core.timefmt import format_wib
from app.paper.accounts import AJAIB_COSTS, Fill, buy_with_cash, sell_all

ASSETS = ("BTC", "ETH", "BNB", "XRP", "SOL")
SLEEVE_IDR = Decimal("100000.00")
ENTRY_DAYS, EXIT_DAYS = 20, 10
DAY_MS, MINUTE_MS = 86_400_000, 60_000
BASE = "https://data-api.binance.vision/api/v3/klines"
STATE_DIR = Path.home() / ".local/state/crypto-intel"
VALUE_EVERY_MS = 15 * MINUTE_MS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sleeves (asset TEXT PRIMARY KEY, cash TEXT NOT NULL, quantity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
    asset TEXT NOT NULL, day_ms INTEGER NOT NULL, processed_ms INTEGER NOT NULL, action TEXT NOT NULL,
    close TEXT NOT NULL, high20 TEXT NOT NULL, low10 TEXT NOT NULL, PRIMARY KEY (asset, day_ms));
CREATE TABLE IF NOT EXISTS fills (
    asset TEXT NOT NULL, day_ms INTEGER NOT NULL, fill_ms INTEGER NOT NULL, side TEXT NOT NULL,
    quantity TEXT NOT NULL, mid_idr TEXT NOT NULL, gross TEXT NOT NULL, fee TEXT NOT NULL, tax TEXT NOT NULL,
    slippage TEXT NOT NULL, cash TEXT NOT NULL, PRIMARY KEY (asset, day_ms));
CREATE TABLE IF NOT EXISTS equity (ts_ms INTEGER PRIMARY KEY, liquidation TEXT NOT NULL);
"""


class DataError(Exception):
    """Prices are missing or inconsistent; nothing is decided from them."""


@dataclass(frozen=True, slots=True)
class Bar:
    open_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True, slots=True)
class Signal:
    action: str  # buy, sell or hold
    close: Decimal
    high20: Decimal
    low10: Decimal


Fetch = Callable[[str, str, int], list[Bar]]


def decide(days: Sequence[Bar], holding: bool) -> Signal:
    """Decision after the last bar of ``days`` closed. Needs the ``ENTRY_DAYS`` bars before it, no gaps."""
    window = days[-(ENTRY_DAYS + 1) :]
    if len(window) < ENTRY_DAYS + 1:
        raise DataError("not enough daily candles")
    if any(b.open_ms - a.open_ms != DAY_MS for a, b in pairwise(window)):
        raise DataError("gap in the daily candles")
    last, before = window[-1], window[:-1]
    high = max(b.high for b in before)
    low = min(b.low for b in before[-EXIT_DAYS:])
    action = "hold"
    if holding and last.close < low:
        action = "sell"
    elif not holding and last.close > high:
        action = "buy"
    return Signal(action, last.close, high, low)


def binance(client: httpx.Client) -> Fetch:
    def fetch(symbol: str, interval: str, limit: int) -> list[Bar]:
        response = client.get(BASE, params={"symbol": symbol, "interval": interval, "limit": limit})
        response.raise_for_status()
        rows: list[list[Any]] = response.json()
        return [Bar(int(r[0]), Decimal(r[1]), Decimal(r[2]), Decimal(r[3]), Decimal(r[4])) for r in rows]

    return fetch


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=30)
    db.executescript(_SCHEMA)
    db.executemany(
        "INSERT OR IGNORE INTO sleeves VALUES (?, ?, '0')", [(asset, str(SLEEVE_IDR)) for asset in ASSETS]
    )
    return db


def _minute_open(fetch: Fetch, symbol: str, minute: int) -> Decimal:
    for bar in fetch(symbol, "1m", 3):
        if bar.open_ms == minute:
            return bar.open
    raise DataError(f"{symbol}: no 1m candle for the fill minute")


def tick(
    db: sqlite3.Connection,
    fetch: Fetch,
    *,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Decide the last closed day once per asset, then value the account. Safe to repeat."""
    started = int(now() * 1000)
    day = started // DAY_MS * DAY_MS - DAY_MS
    signals: dict[str, Signal] = {}
    for asset in ASSETS:
        if db.execute("SELECT 1 FROM decisions WHERE asset = ? AND day_ms = ?", (asset, day)).fetchone():
            continue
        days = [b for b in fetch(f"{asset}USDT", "1d", ENTRY_DAYS + 3) if b.open_ms <= day]
        if not days or days[-1].open_ms != day:
            raise DataError(f"{asset}: the last closed day is not available yet")
        quantity = Decimal(_sleeve(db, asset)[1])
        signals[asset] = decide(days, quantity > 0)
    if any(s.action != "hold" for s in signals.values()):
        # The fill minute starts after the decision, so its price could not have been known.
        fill_minute = (int(now() * 1000) // MINUTE_MS + 1) * MINUTE_MS
        sleep(max(0.0, fill_minute / 1000 - now()) + 3)
    else:
        fill_minute = int(now() * 1000) // MINUTE_MS * MINUTE_MS
    usdt_idr = _minute_open(fetch, "USDTIDR", fill_minute)
    prices = {a: _minute_open(fetch, f"{a}USDT", fill_minute) * usdt_idr for a in ASSETS}

    messages = []
    db.execute("BEGIN IMMEDIATE")
    try:
        for asset, signal in signals.items():
            inserted = db.execute(
                "INSERT OR IGNORE INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (asset, day, int(now() * 1000), signal.action, *map(str, _levels(signal))),
            )
            if inserted.rowcount == 0 or signal.action == "hold":
                continue
            fill = _fill(db, asset, signal.action, prices[asset])
            _store_fill(db, asset, day, fill_minute, fill)
            messages.append(f"{fill.side} {asset} Rp{fill.cash_idr:,.0f}")
        total = sum((_liquidation(db, a, prices[a]) for a in ASSETS), Decimal(0))
        db.execute("INSERT OR REPLACE INTO equity VALUES (?, ?)", (fill_minute, str(total)))
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
    return messages


class Realtime:
    """Checks the last closed 1m candle of every asset against the channels of the completed days."""

    def __init__(
        self,
        db: sqlite3.Connection,
        fetch: Fetch,
        *,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._db, self._fetch, self._now, self._sleep = db, fetch, now, sleep
        self._day = -1
        self._days: dict[str, list[Bar]] = {}
        self._valued = 0

    def _minute(self) -> int:
        return int(self._now() * 1000) // MINUTE_MS * MINUTE_MS

    def _load_days(self, today: int) -> None:
        if self._day == today:
            return
        loaded = {}
        for asset in ASSETS:
            days = [b for b in self._fetch(f"{asset}USDT", "1d", ENTRY_DAYS + 3) if b.open_ms < today]
            if not days or days[-1].open_ms != today - DAY_MS:
                raise DataError(f"{asset}: the last closed day is not available yet")
            loaded[asset] = days
        self._days, self._day = loaded, today

    def step(self) -> list[str]:
        minute = self._minute()
        today = minute // DAY_MS * DAY_MS
        self._load_days(today)
        signals = {}
        for asset in ASSETS:
            closed = [b for b in self._fetch(f"{asset}USDT", "1m", 3) if b.open_ms == minute - MINUTE_MS]
            if not closed:
                raise DataError(f"{asset}: the last 1m candle is missing")
            price = closed[0].close
            holding = Decimal(_sleeve(self._db, asset)[1]) > 0
            signals[asset] = decide([*self._days[asset], Bar(today, price, price, price, price)], holding)
        trades = {a: s for a, s in signals.items() if s.action != "hold"}
        if not trades and minute - self._valued < VALUE_EVERY_MS:
            return []
        if trades:
            fill_minute = self._minute() + MINUTE_MS  # starts after the decision
            self._sleep(max(0.0, fill_minute / 1000 - self._now()) + 3)
        else:
            fill_minute = self._minute()
        usdt_idr = _minute_open(self._fetch, "USDTIDR", fill_minute)
        prices = {a: _minute_open(self._fetch, f"{a}USDT", fill_minute) * usdt_idr for a in ASSETS}
        messages = []
        self._db.execute("BEGIN IMMEDIATE")
        try:
            for asset, signal in signals.items():
                # One row per day with the newest price and levels; every trade is in fills.
                self._db.execute(
                    "INSERT OR REPLACE INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (asset, today, minute, signal.action, *map(str, _levels(signal))),
                )
                if signal.action != "hold":
                    fill = _fill(self._db, asset, signal.action, prices[asset])
                    _store_fill(self._db, asset, fill_minute, fill_minute, fill)
                    messages.append(f"{fill.side} {asset} Rp{fill.cash_idr:,.0f}")
            total = sum((_liquidation(self._db, a, prices[a]) for a in ASSETS), Decimal(0))
            self._db.execute("INSERT OR REPLACE INTO equity VALUES (?, ?)", (fill_minute, str(total)))
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
        self._valued = minute
        return messages

    def run(self) -> None:
        while True:
            try:
                for message in self.step():
                    print(message, flush=True)
            except (DataError, httpx.HTTPError) as exc:
                print(f"dilewati, dicoba lagi menit berikutnya: {exc}", file=sys.stderr, flush=True)
            self._sleep(MINUTE_MS / 1000 - self._now() % 60 + 5)


def _store_fill(db: sqlite3.Connection, asset: str, key_ms: int, fill_ms: int, fill: Fill) -> None:
    amounts = (fill.quantity, fill.mid_price_idr, fill.gross_idr, fill.fee_idr, fill.tax_idr)
    db.execute(
        "INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (asset, key_ms, fill_ms, fill.side, *map(str, (*amounts, fill.slippage_idr, fill.cash_idr))),
    )


def _levels(signal: Signal) -> tuple[Decimal, Decimal, Decimal]:
    return signal.close, signal.high20, signal.low10


def _sleeve(db: sqlite3.Connection, asset: str) -> tuple[str, str]:
    row = db.execute("SELECT cash, quantity FROM sleeves WHERE asset = ?", (asset,)).fetchone()
    return row[0], row[1]


def _fill(db: sqlite3.Connection, asset: str, action: str, price: Decimal) -> Fill:
    cash, quantity = map(Decimal, _sleeve(db, asset))
    if action == "buy":
        fill = buy_with_cash(cash, price, AJAIB_COSTS)
        after = (Decimal("0.00"), fill.quantity)
    else:
        fill = sell_all(quantity, price, AJAIB_COSTS)
        after = (cash + fill.cash_idr, Decimal(0))
    db.execute(
        "UPDATE sleeves SET cash = ?, quantity = ? WHERE asset = ?", (str(after[0]), str(after[1]), asset)
    )
    return fill


def _liquidation(db: sqlite3.Connection, asset: str, price: Decimal) -> Decimal:
    cash, quantity = map(Decimal, _sleeve(db, asset))
    return cash + (sell_all(quantity, price, AJAIB_COSTS).cash_idr if quantity else Decimal(0))


def status(db: sqlite3.Connection, *, realtime: bool = False) -> str:
    initial = SLEEVE_IDR * len(ASSETS)
    kind = "realtime" if realtime else "harian"
    lines = [f"Akun virtual Donchian 20/10 {kind} (SIMULASI, bukan uang sungguhan)"]
    latest = db.execute("SELECT ts_ms, liquidation FROM equity ORDER BY ts_ms DESC LIMIT 1").fetchone()
    if latest is None:
        return "\n".join([*lines, "Belum ada data"])
    value = Decimal(latest[1])
    lines.append(f"Nilai Rp{value:,.0f} ({(value / initial - 1) * 100:+.2f}%) per {_wib(latest[0])}")
    for asset in ASSETS:
        cash, quantity = map(Decimal, _sleeve(db, asset))
        row = db.execute(
            "SELECT close, high20, low10 FROM decisions WHERE asset = ? ORDER BY day_ms DESC LIMIT 1",
            (asset,),
        ).fetchone()
        text = f"{asset}: {'memegang ' + format(quantity, '.8f') if quantity else f'kas Rp{cash:,.0f}'}"
        if row:
            level = f"jual bila < {Decimal(row[2]).normalize():f}"
            if not quantity:
                level = f"beli bila > {Decimal(row[1]).normalize():f}"
            text += f"; harga {Decimal(row[0]).normalize():f}, {level} (USDT)"
        lines.append(text)
    fills = db.execute("SELECT fill_ms, side, asset, cash FROM fills ORDER BY fill_ms DESC LIMIT 10")
    lines += [f"{_wib(ms)} {side} {asset} Rp{Decimal(cash):,.0f}" for ms, side, asset, cash in fills]
    return "\n".join(lines)


def _wib(ms: int) -> str:
    return format_wib(datetime.fromtimestamp(ms / 1000, UTC), with_utc=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.virtual.donchian", description=__doc__)
    parser.add_argument("command", choices=("tick", "run", "status"))
    parser.add_argument("--realtime", action="store_true", help="the realtime account")
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.command != "status" and args.realtime != (args.command == "run"):
        parser.error("the daily account uses tick, the realtime account uses run --realtime")
    name = "donchian-realtime.sqlite3" if args.realtime else "donchian.sqlite3"
    with closing(open_db(args.db or STATE_DIR / name)) as db:
        if args.command == "status":
            print(status(db, realtime=args.realtime))
            return 0
        try:
            with httpx.Client(timeout=15) as client:
                if args.realtime:
                    Realtime(db, binance(client)).run()
                messages = tick(db, binance(client))
        except (DataError, httpx.HTTPError) as exc:
            print(f"tidak diproses, dicoba lagi pada jadwal berikutnya: {exc}", file=sys.stderr)
            return 1
        print("; ".join(messages) or "tidak ada transaksi")
    return 0


if __name__ == "__main__":
    sys.exit(main())

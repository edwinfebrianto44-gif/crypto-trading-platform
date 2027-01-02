"""Virtual account 4: fast-moving coins at the real Indodax prices, with the money planned for a real account.

- It starts with Rp100,000 and gets Rp100,000 more at the start of every month (WIB). All money is one pool.
- Every hour it screens all rupiah markets and analyses every coin with enough volume and a small spread. The
  five large coins, stablecoins and gold are left out.
- It buys at the start of an hour when the last closed 1h candle broke the 48-hour high with extra volume, or
  dipped (RSI below 35) inside a rising trend. The amount follows the risk: a usual stop, costs included,
  loses about 2 % of the account, so a wilder or more expensive coin gets less money.
- Every minute it compares the best bid, the price a seller really gets, with the target, stop and time limit.
- A fill walks the public order book, so the spread and depth are the real ones, plus Indodax fee and tax.

Virtual money and public data only: no exchange key, no order endpoint. The rule is NOT proven to make money
(docs/paper-trading/KOIN_VOLATIL.md); the account shows how it behaves live.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx

from app.core.timefmt import WIB
from app.virtual.donchian import MINUTE_MS, STATE_DIR, VALUE_EVERY_MS, DataError

DB_NAME = "fast.sqlite3"  # movers.sqlite3 holds the first version, Rp500,000 in five equal places
BASE = "https://indodax.com/"
HOUR_MS = 3_600_000
MONTHLY_IDR = Decimal(100_000)
RISK = Decimal("0.02")  # of the account, lost at a usual stop
MIN_BUY_IDR = Decimal(20_000)  # the exchange refuses orders below Rp10,000, also when selling after a fall
MIN_VOLUME_IDR = Decimal(1_000_000_000)
MAX_SPREAD = Decimal("0.008")
TARGET, STOP, MAX_HOURS = Decimal("0.05"), Decimal("0.03"), 24
FEE, TAX = Decimal("0.002111"), Decimal("0.0021")  # taker 0.2 % + exchange 0.0111 %; tax on a sale
HISTORY, TREND, PAGE = 3000, 1200, 600  # hourly candles
# The public API allows 180 requests a minute and one coin takes five: with more coins, wait between them.
UNPACED_COINS, PAUSE_S = 30, 2.0
ENTRY_MINUTES = 10  # a signal older than this is not followed
EXCLUDED = {
    *("btc", "eth", "bnb", "xrp", "sol", "usdt", "usdc", "usde", "usds", "dai", "tusd", "busd", "fdusd"),
    *("pyusd", "usd1", "idrt", "idrx", "bidr", "eurc", "xaut", "paxg"),
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS deposits (month TEXT PRIMARY KEY, ts_ms INTEGER NOT NULL, amount TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS positions (
    asset TEXT PRIMARY KEY, quantity TEXT NOT NULL, entry_ms INTEGER NOT NULL, target TEXT NOT NULL,
    stop TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watch (asset TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS fills (
    asset TEXT NOT NULL, day_ms INTEGER NOT NULL, fill_ms INTEGER NOT NULL, side TEXT NOT NULL,
    quantity TEXT NOT NULL, mid_idr TEXT NOT NULL, gross TEXT NOT NULL, fee TEXT NOT NULL, tax TEXT NOT NULL,
    slippage TEXT NOT NULL, cash TEXT NOT NULL, PRIMARY KEY (asset, day_ms));
CREATE TABLE IF NOT EXISTS notes (asset TEXT NOT NULL, fill_ms INTEGER NOT NULL, note TEXT NOT NULL,
    PRIMARY KEY (asset, fill_ms));
CREATE TABLE IF NOT EXISTS equity (ts_ms INTEGER PRIMARY KEY, liquidation TEXT NOT NULL);
-- The notifier reads the same view of every account.
CREATE VIEW IF NOT EXISTS sleeves AS
    SELECT upper(asset) AS asset, '0' AS cash, quantity FROM positions
    UNION ALL SELECT upper(asset), '0', '0' FROM watch
    WHERE asset NOT IN (SELECT asset FROM positions);
"""
Levels = Sequence[tuple[Decimal, Decimal]]


@dataclass(frozen=True, slots=True)
class Ticker:
    bid: Decimal
    ask: Decimal
    high: Decimal
    low: Decimal
    volume_idr: Decimal

    @property
    def spread(self) -> Decimal:
        return self.ask / self.bid - 1


@dataclass(frozen=True, slots=True)
class Hour:
    open_ms: int
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class Signal:
    asset: str
    reason: str
    strength: float
    swing: float  # average range of an hour in the last 24 hours, as a fraction of the price


class Indodax:
    """The public market data this account needs."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def _get(self, path: str, **params: str | int) -> Any:
        response = self._client.get(BASE + path, params=params)
        response.raise_for_status()
        try:
            return response.json()
        except ValueError as exc:
            raise DataError(f"{path}: not JSON") from exc

    def closed_markets(self) -> set[str]:
        return {
            str(p["traded_currency"]).lower()
            for p in self._get("api/pairs")
            if p["base_currency"] == "idr" and (p["is_market_suspended"] or p["is_maintenance"])
        }

    def tickers(self) -> dict[str, Ticker]:
        found = {}
        for name, t in self._get("api/summaries")["tickers"].items():
            asset, _, base = name.partition("_")
            if base != "idr":
                continue
            values = [Decimal(str(t[k])) for k in ("buy", "sell", "high", "low", "vol_idr")]
            if min(values[:4]) > 0:
                found[asset] = Ticker(*values)
        return found

    def hours(self, asset: str, start_ms: int, end_ms: int) -> list[Hour]:
        found = []
        # The exchange answers with at most 649 candles.
        for start in range(start_ms, end_ms, PAGE * HOUR_MS):
            params: dict[str, str | int] = {
                "from": start // 1000,
                "to": min(end_ms, start + PAGE * HOUR_MS) // 1000,
                "tf": 60,
                "symbol": f"{asset.upper()}IDR",
            }
            found += [
                Hour(int(r["Time"]) * 1000, *(float(r[k]) for k in ("High", "Low", "Close", "Volume")))
                for r in self._get("tradingview/history_v2", **params) or []
            ]
        return found

    def book(self, asset: str) -> tuple[Levels, Levels]:
        """(bids, asks), best first."""
        data = self._get(f"api/depth/{asset}idr")
        bids, asks = ([(Decimal(str(p)), Decimal(str(q))) for p, q in data[k]] for k in ("buy", "sell"))
        if not bids or not asks:
            raise DataError(f"{asset}: empty order book")
        return bids, asks


@dataclass(frozen=True, slots=True)
class Fill:
    quantity: Decimal
    mid: Decimal
    gross: Decimal
    fee: Decimal
    tax: Decimal
    slippage: Decimal
    cash: Decimal


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


def buy(cash: Decimal, bids: Levels, asks: Levels) -> Fill:
    """Spend all the cash, fee included, on the cheapest offers."""
    gross = left = _cents(cash / (1 + FEE))
    quantity = Decimal(0)
    for price, size in asks:
        part = min(left, price * size)
        quantity += part / price
        left -= part
        if left <= 0:
            break
    else:
        raise DataError("not enough offers in the order book")
    quantity = quantity.quantize(Decimal("1e-8"), ROUND_DOWN)
    mid = (bids[0][0] + asks[0][0]) / 2
    return Fill(quantity, mid, gross, cash - gross, Decimal(0), _cents(gross - quantity * mid), cash)


def sell(quantity: Decimal, bids: Levels, asks: Levels) -> Fill:
    left, gross = quantity, Decimal(0)
    for price, size in bids:
        part = min(left, size)
        gross += part * price
        left -= part
        if left <= 0:
            break
    else:
        raise DataError("not enough bids in the order book")
    gross = _cents(gross)
    fee, tax = _cents(gross * FEE), _cents(gross * TAX)
    mid = (bids[0][0] + asks[0][0]) / 2
    return Fill(quantity, mid, gross, fee, tax, _cents(quantity * mid - gross), gross - fee - tax)


def choose(tickers: dict[str, Ticker], closed: set[str]) -> list[str]:
    """Every coin that can be traded at a fair price, the one that moved most in 24 hours first."""
    fit = [
        a
        for a, t in tickers.items()
        if a not in EXCLUDED and a not in closed and t.volume_idr >= MIN_VOLUME_IDR and t.spread <= MAX_SPREAD
    ]
    return sorted(fit, key=lambda a: tickers[a].high / tickers[a].low, reverse=True)


def stake(total: Decimal, cash: Decimal, swing: float, spread: Decimal) -> Decimal:
    """Rupiah for one purchase: the distance to a usual stop plus all costs decides how much is risked."""
    loss = max(STOP, Decimal(str(swing))) + 2 * FEE + TAX + spread
    return min(cash, total * RISK / loss).quantize(Decimal("0.01"), ROUND_DOWN)


def _average(values: Sequence[float], weight: float) -> list[float]:
    result, current = [], values[0]
    for value in values:
        current += weight * (value - current)
        result.append(current)
    return result


def _rsi(closes: Sequence[float]) -> list[float]:
    moves = [0.0, *(b - a for a, b in pairwise(closes))]
    up = _average([max(m, 0.0) for m in moves], 1 / 14)
    down = _average([max(-m, 0.0) for m in moves], 1 / 14)
    return [100 * u / (u + d) if u + d else 50.0 for u, d in zip(up, down, strict=True)]


def continuous(hours: Sequence[Hour], last_ms: int) -> list[Hour]:
    """Closed candles up to ``last_ms``; an hour without trades keeps the price and has no volume."""
    result: list[Hour] = []
    for hour in sorted(hours, key=lambda h: h.open_ms):
        if hour.open_ms > last_ms or (result and hour.open_ms <= result[-1].open_ms):
            continue
        while result and result[-1].open_ms + HOUR_MS < hour.open_ms:
            p = result[-1].close
            result.append(Hour(result[-1].open_ms + HOUR_MS, p, p, p, 0.0))
        result.append(hour)
    if not result or result[-1].open_ms != last_ms:
        return []  # nothing traded in the last hour
    return result


def signal(asset: str, hours: Sequence[Hour]) -> Signal | None:
    """Same rules as infrastructure/research/volatile_coins.py, for the last closed hour."""
    if len(hours) < 300:
        return None
    closes = [h.close for h in hours]
    close, before = closes[-1], closes[-2]
    change = (close / closes[-25] - 1) * 100
    usual = sum(h.volume for h in hours[-49:-1]) / 48
    ratio = hours[-1].volume / usual if usual else 0.0
    top, top_before = max(h.high for h in hours[-49:-1]), max(h.high for h in hours[-50:-2])
    swing = sum((h.high - h.low) / h.close for h in hours[-24:]) / 24
    day = f"24 jam {change:+.1f}%".replace(".", ",")
    if close > top and before <= top_before and ratio > 1.5 and close > _average(closes, 2 / 201)[-1]:
        times = f"{ratio:.1f}".replace(".", ",")
        return Signal(
            asset, f"menembus harga tertinggi 48 jam, volume {times}x biasanya ({day})", ratio, swing
        )
    rsi = _rsi(closes)
    if len(hours) >= TREND and rsi[-1] < 35 <= rsi[-2] and close > _average(closes, 2 / (TREND + 1))[-1]:
        return Signal(asset, f"turun sesaat dalam tren naik, RSI {rsi[-1]:.0f} ({day})", ratio, swing)
    return None


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=30)
    db.executescript(_SCHEMA)
    return db


class Movers:
    def __init__(
        self, db: sqlite3.Connection, market: Indodax, *, now: Callable[[], float] = time.time
    ) -> None:
        self._db, self._market, self._now = db, market, now
        self._hour = -1
        self._valued = 0

    def step(self) -> list[str]:
        now = int(self._now() * 1000)
        tickers = self._market.tickers()
        self._deposit(now)
        done, problems = self._exits(now, tickers)
        hour = now // HOUR_MS * HOUR_MS
        # The first minute is left to the exchange to finish the candle.
        if hour != self._hour and now - hour >= MINUTE_MS:
            bought, failed = self._entries(now, hour, tickers)
            done += bought
            problems += failed
            self._hour = hour
        if done or now - self._valued >= VALUE_EVERY_MS:
            self._value(now, tickers)
        for problem in problems:
            print(f"dilewati: {problem}", file=sys.stderr, flush=True)
        return done

    def _deposit(self, now: int) -> None:
        month = datetime.fromtimestamp(now / 1000, WIB).strftime("%Y-%m")
        added = self._db.execute(
            "INSERT OR IGNORE INTO deposits VALUES (?, ?, ?)", (month, now, str(MONTHLY_IDR))
        )
        if added.rowcount:
            self._valued = 0

    def cash(self) -> Decimal:
        deposits = self._db.execute("SELECT amount FROM deposits").fetchall()
        fills = self._db.execute("SELECT side, cash FROM fills").fetchall()
        return sum((Decimal(a) for (a,) in deposits), Decimal(0)) + sum(
            (Decimal(c) if side == "sell" else -Decimal(c) for side, c in fills), Decimal(0)
        )

    def total(self, tickers: dict[str, Ticker]) -> Decimal | None:
        """What the account would hold after selling everything at the best bids."""
        total = self.cash()
        for asset, quantity in self._db.execute("SELECT asset, quantity FROM positions").fetchall():
            if asset not in tickers:
                return None
            total += Decimal(quantity) * tickers[asset].bid * (1 - FEE - TAX)
        return total

    def _exits(self, now: int, tickers: dict[str, Ticker]) -> tuple[list[str], list[str]]:
        done, problems = [], []
        for asset, quantity, entry_ms, target, stop in self._db.execute(
            "SELECT asset, quantity, entry_ms, target, stop FROM positions"
        ).fetchall():
            ticker = tickers.get(asset)
            if ticker is None:
                problems.append(f"{asset}: tidak ada harga")
                continue
            if ticker.bid <= Decimal(stop):
                reason = f"stop-loss Rp{price(stop)} tersentuh, kerugian dibatasi"
            elif ticker.bid >= Decimal(target):
                reason = f"target profit Rp{price(target)} tercapai"
            elif now - entry_ms >= MAX_HOURS * HOUR_MS:
                reason = f"batas waktu {MAX_HOURS} jam habis"
            else:
                continue
            try:
                fill = sell(Decimal(quantity), *self._market.book(asset))
            except (DataError, httpx.HTTPError) as exc:
                problems.append(f"jual {asset}: {exc}")
                continue
            hours, minutes = divmod((now - entry_ms) // MINUTE_MS, 60)
            note = f"Alasan: {reason}\nDipegang: {hours} jam {minutes} menit · {_costs(fill)}"
            self._store(asset, now, "sell", fill, note)
            done.append(f"jual {asset}")
        return done, problems

    def _entries(self, now: int, hour: int, tickers: dict[str, Ticker]) -> tuple[list[str], list[str]]:
        coins = choose(tickers, self._market.closed_markets())
        self._db.execute("BEGIN IMMEDIATE")
        self._db.execute("DELETE FROM watch")
        self._db.executemany("INSERT INTO watch VALUES (?)", [(a,) for a in coins])
        self._db.execute("COMMIT")
        if now - hour > ENTRY_MINUTES * MINUTE_MS:
            return [], []
        total = self.total(tickers)
        if total is None or self.cash() < MIN_BUY_IDR:
            return [], []
        busy = {a for (a,) in self._db.execute("SELECT asset FROM positions")}
        busy |= {
            a.lower() for (a,) in self._db.execute("SELECT asset FROM fills WHERE fill_ms >= ?", (hour,))
        }
        signals, done, problems = [], [], []
        for asset in coins:
            if asset in busy:
                continue
            if len(coins) > UNPACED_COINS:
                time.sleep(PAUSE_S)
            try:
                hours = self._market.hours(asset, hour - HISTORY * HOUR_MS, now)
            except (DataError, httpx.HTTPError) as exc:
                problems.append(f"{asset}: {exc}")
                continue
            if found := signal(asset, continuous(hours, hour - HOUR_MS)):
                signals.append(found)
        for found in sorted(signals, key=lambda s: -s.strength):
            try:
                bids, asks = self._market.book(found.asset)
                spread = asks[0][0] / bids[0][0] - 1
                if spread > MAX_SPREAD:
                    raise DataError("selisih harga beli dan jual terlalu besar")
                amount = stake(total, self.cash(), found.swing, spread)
                if amount < MIN_BUY_IDR:
                    raise DataError(f"porsi Rp{price(amount)} terlalu kecil")
                fill = buy(amount, bids, asks)
            except (DataError, httpx.HTTPError) as exc:
                problems.append(f"beli {found.asset}: {exc}")
                continue
            paid = fill.gross / fill.quantity
            target, stop = paid * (1 + TARGET), paid * (1 - STOP)
            note = (
                f"Alasan: {found.reason}\nTarget: Rp{price(target)} (+{TARGET * 100:.0f}%) · "
                f"Stop-loss: Rp{price(stop)} (-{STOP * 100:.0f}%) · paling lama {MAX_HOURS} jam\n"
                f"Porsi: {amount / total * 100:.0f}% saldo, diatur menurut risiko koin\n{_costs(fill)}"
            )
            self._store(found.asset, now, "buy", fill, note, (target, stop))
            done.append(f"beli {found.asset}")
        return done, problems

    def _store(
        self,
        asset: str,
        now: int,
        side: str,
        fill: Fill,
        note: str,
        levels: tuple[Decimal, Decimal] | None = None,
    ) -> None:
        """Record the fill; with target and stop a position opens, without them it closes."""
        name = asset.upper()
        amounts = (fill.quantity, fill.mid, fill.gross, fill.fee, fill.tax, fill.slippage, fill.cash)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if levels:
                self._db.execute(
                    "INSERT INTO positions VALUES (?, ?, ?, ?, ?)",
                    (asset, str(fill.quantity), now, *map(str, levels)),
                )
            else:
                self._db.execute("DELETE FROM positions WHERE asset = ?", (asset,))
            self._db.execute(
                "INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, now, now, side, *map(str, amounts)),
            )
            self._db.execute("INSERT INTO notes VALUES (?, ?, ?)", (name, now, note))
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def _value(self, now: int, tickers: dict[str, Ticker]) -> None:
        total = self.total(tickers)
        if total is None:
            return
        self._db.execute("INSERT OR REPLACE INTO equity VALUES (?, ?)", (now, str(_cents(total))))
        self._valued = now

    def run(self) -> None:
        while True:
            try:
                for message in self.step():
                    print(message, flush=True)
            except (DataError, httpx.HTTPError) as exc:
                print(f"dilewati, dicoba lagi menit berikutnya: {exc}", file=sys.stderr, flush=True)
            time.sleep(MINUTE_MS / 1000 - time.time() % 60 + 5)


def _costs(fill: Fill) -> str:
    return f"Biaya: Rp{price(fill.fee + fill.tax)} + selisih harga Rp{price(fill.slippage)}"


def price(value: str | Decimal) -> str:
    """Indonesian notation that also suits coins of less than one rupiah: 51.364 or 0,07688."""
    number = float(value)
    text = f"{number:,.0f}" if abs(number) >= 1000 else f"{number:.4g}"
    if "e" in text:
        text = f"{number:.10f}".rstrip("0")
    return text.translate(str.maketrans(",.", ".,"))


def status(db: sqlite3.Connection) -> str:
    lines = ["Akun 4 · koin cepat, harga Indodax (SIMULASI, bukan uang sungguhan)"]
    if latest := db.execute("SELECT liquidation FROM equity ORDER BY ts_ms DESC LIMIT 1").fetchone():
        lines.append(f"Nilai Rp{price(latest[0])}")
    for asset, target, stop in db.execute("SELECT asset, target, stop FROM positions"):
        lines.append(f"{asset.upper()}: dipegang, target Rp{price(target)}, stop Rp{price(stop)}")
    watched = [a.upper() for (a,) in db.execute("SELECT asset FROM watch ORDER BY rowid")]
    lines.append(f"Dipantau: {', '.join(watched) or 'belum ada'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.virtual.movers", description=__doc__)
    parser.add_argument("command", choices=("run", "status"))
    parser.add_argument("--db", type=Path, default=STATE_DIR / DB_NAME)
    args = parser.parse_args(argv)
    with closing(open_db(args.db)) as db:
        if args.command == "status":
            print(status(db))
            return 0
        with httpx.Client(timeout=20, headers={"User-Agent": "Mozilla/5.0"}) as client:
            Movers(db, Indodax(client)).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

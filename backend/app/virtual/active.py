"""Active virtual account (account 4): probability-gated entries with a profit target, stop and time limit.

- Every hour, for each asset in cash, a logistic model gives the probability that the price reaches +5 %
  before -3 % within 96 hours. It buys only when the expected result after all costs is positive. The same
  check covers rising prices and dips; the message says which one it was.
- Every minute, each position is sold when the last 1m candle touched its target or stop, or its time is up.
- A fill uses the open of the first 1m candle after the decision, with the paper run's cost model.

Virtual money and public prices only. The backtest of this rule LOST money on 2024-2026
(docs/paper-trading/DONCHIAN.md); the account exists to measure it live, not because it is proven.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from app.paper.accounts import AJAIB_COSTS
from app.virtual.donchian import (
    ASSETS,
    BASE,
    MINUTE_MS,
    STATE_DIR,
    VALUE_EVERY_MS,
    DataError,
    Fetch,
    _fill,
    _liquidation,
    _minute_open,
    _sleeve,
    _store_fill,
    binance,
    open_db,
)

DB_NAME = "active.sqlite3"
MODEL_FILE = Path(__file__).with_name("active_model.json")
HOUR_MS = 3_600_000
HISTORY = 6000  # hourly bars; the 1200-hour average needs a long run-in
_SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
    asset TEXT PRIMARY KEY, entry_ms INTEGER NOT NULL, entry TEXT NOT NULL, target TEXT NOT NULL,
    stop TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signals (
    asset TEXT NOT NULL, hour_ms INTEGER NOT NULL, probability REAL NOT NULL, expected REAL NOT NULL,
    PRIMARY KEY (asset, hour_ms));
CREATE TABLE IF NOT EXISTS notes (asset TEXT NOT NULL, fill_ms INTEGER NOT NULL, note TEXT NOT NULL,
    PRIMARY KEY (asset, fill_ms));
"""


@dataclass(frozen=True, slots=True)
class Hour:
    open_ms: int
    high: float
    low: float
    close: float
    volume: float


FetchHours = Callable[[str, int], list[Hour]]


@dataclass(frozen=True, slots=True)
class Model:
    weights: tuple[float, ...]
    mean: tuple[float, ...]
    std: tuple[float, ...]
    gross_win: float
    gross_other: float
    target: Decimal
    stop: Decimal
    max_hours: int

    @classmethod
    def load(cls, path: Path = MODEL_FILE) -> Model:
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            tuple(d["weights"]),
            tuple(d["mean"]),
            tuple(d["std"]),
            d["gross_win"],
            d["gross_other"],
            Decimal(str(d["target"])),
            Decimal(str(d["stop"])),
            d["max_hours"],
        )

    def evaluate(self, features: Sequence[float]) -> tuple[float, float]:
        """(probability of the target, expected net return after costs)."""
        score = self.weights[0] + sum(
            w * (x - m) / s
            for w, x, m, s in zip(self.weights[1:], features, self.mean, self.std, strict=True)
        )
        p = 1 / (1 + math.exp(-score))
        c = AJAIB_COSTS
        kept = float((1 - c.slippage) * (1 - c.fee - c.sell_tax) / ((1 + c.slippage) * (1 + c.fee)))
        return p, (p * self.gross_win + (1 - p) * self.gross_other) * kept - 1


def _smooth(values: Sequence[float], weight: float) -> float:
    result = values[0]
    for value in values:
        result += weight * (value - result)
    return result


def day_change(hours: Sequence[Hour]) -> float:
    return math.log(hours[-1].close / hours[-25].close)


def features(hours: Sequence[Hour], btc_day_change: float) -> list[float]:
    """Same definitions as infrastructure/research/active_backtest.py, for the last closed hour."""
    if len(hours) < 1500:
        raise DataError("not enough hourly candles")
    if hours[-1].open_ms - hours[0].open_ms != (len(hours) - 1) * HOUR_MS:
        raise DataError("gap in the hourly candles")
    closes = [h.close for h in hours]
    before = [closes[0], *closes[:-1]]
    moves = [c - b for c, b in zip(closes, before, strict=True)]
    up = _smooth([max(m, 0.0) for m in moves], 1 / 14)
    down = _smooth([max(-m, 0.0) for m in moves], 1 / 14)
    ranges = [
        max(h.high - h.low, abs(h.high - b), abs(h.low - b)) for h, b in zip(hours, before, strict=True)
    ]
    close = closes[-1]
    atr = _smooth(ranges, 1 / 14) / close
    window = hours[-49:-1]
    volume_ratio = hours[-1].volume / (sum(h.volume for h in window) / 48 + 1e-9)
    result = [math.log(close / closes[-1 - n]) / (atr * math.sqrt(n)) for n in (1, 4, 24, 72, 168)]
    result.append((100 * up / (up + down + 1e-12) - 50) / 20)
    result += [
        (close / _smooth(closes, 2 / (n + 1)) - 1) / atr / scale
        for n, scale in ((50, 5), (200, 10), (1200, 20))
    ]
    result += [
        (close / max(h.high for h in window) - 1) / atr,
        (close / min(h.low for h in window) - 1) / atr / 5,
        math.log(atr * 100),
        math.log(volume_ratio + 0.01),
        btc_day_change * 20,
    ]
    return [min(5.0, max(-5.0, x)) for x in result]


def hourly(client: httpx.Client) -> FetchHours:
    def fetch(symbol: str, start_ms: int) -> list[Hour]:
        found: list[Hour] = []
        while True:
            response = client.get(
                BASE, params={"symbol": symbol, "interval": "1h", "startTime": start_ms, "limit": 1000}
            )
            response.raise_for_status()
            rows: list[list[Any]] = response.json()
            found += [Hour(int(r[0]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in rows]
            if len(rows) < 1000:
                return found
            start_ms = found[-1].open_ms + HOUR_MS

    return fetch


class Active:
    def __init__(
        self,
        db: sqlite3.Connection,
        fetch: Fetch,
        fetch_hours: FetchHours,
        model: Model,
        *,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        db.executescript(_SCHEMA)
        self._db, self._fetch, self._fetch_hours, self._model = db, fetch, fetch_hours, model
        self._now, self._sleep = now, sleep
        self._hours: dict[str, list[Hour]] = {a: [] for a in ASSETS}
        self._hour = -1
        self._valued = 0

    def _minute(self) -> int:
        return int(self._now() * 1000) // MINUTE_MS * MINUTE_MS

    def _exits(self, minute: int) -> dict[str, str]:
        found = {}
        for asset, entry_ms, target, stop in self._db.execute(
            "SELECT asset, entry_ms, target, stop FROM positions"
        ).fetchall():
            # After an outage, the candles since then are checked too (up to 1000 minutes back).
            last = self._valued or minute - 1000 * MINUTE_MS
            missed = min(1000, max(3, (minute - last) // MINUTE_MS + 2))
            bars = [b for b in self._fetch(f"{asset}USDT", "1m", missed) if entry_ms <= b.open_ms < minute]
            for bar in bars:
                if bar.low <= Decimal(stop):
                    found[asset] = f"Alasan: stop-loss {_usdt(stop)} tersentuh, kerugian dibatasi"
                    break
                if bar.high >= Decimal(target):
                    found[asset] = f"Alasan: target profit {_usdt(target)} tercapai"
                    break
            if asset not in found and minute - entry_ms >= self._model.max_hours * HOUR_MS:
                found[asset] = f"Alasan: batas waktu {self._model.max_hours} jam habis"
        return found

    def _entries(self, hour: int, leaving: Sequence[str]) -> tuple[dict[str, str], list[tuple[Any, ...]]]:
        """Notes of the assets to buy, and the evaluation of every asset, for the hour that just closed."""
        last = hour - HOUR_MS
        for asset in ASSETS:
            known = self._hours[asset]
            start = known[-1].open_ms + HOUR_MS if known else hour - HISTORY * HOUR_MS
            fresh = [h for h in self._fetch_hours(f"{asset}USDT", start) if start <= h.open_ms <= last]
            merged = [*known, *fresh][-HISTORY:]
            if not merged or merged[-1].open_ms != last:
                raise DataError(f"{asset}: the last closed hour is not available yet")
            self._hours[asset] = merged
        btc = day_change(self._hours["BTC"])
        entries, rows = {}, []
        for asset in ASSETS:
            p, expected = self._model.evaluate(features(self._hours[asset], btc))
            rows.append((asset, last, p, expected))
            if expected > 0 and asset not in leaving and Decimal(_sleeve(self._db, asset)[1]) == 0:
                change = day_change(self._hours[asset])
                kind = "beli saat turun" if change < 0 else "peluang naik"
                entries[asset] = (
                    f"Alasan: {kind} (24 jam {_percent(math.exp(change) - 1, 1)}), "
                    f"peluang target {p * 100:.0f}%, perkiraan hasil setelah biaya {_percent(expected, 2)}"
                )
        return entries, rows

    def step(self) -> list[str]:
        minute = self._minute()
        hour = minute // HOUR_MS * HOUR_MS
        exits = self._exits(minute)
        entries: dict[str, str] = {}
        rows: list[tuple[Any, ...]] = []
        problem: DataError | httpx.HTTPError | None = None
        if hour != self._hour:
            try:
                entries, rows = self._entries(hour, list(exits))
            except (DataError, httpx.HTTPError) as exc:
                problem = exc  # a missing signal must not delay a stop
        trading = bool(exits or entries)
        if trading or minute - self._valued >= VALUE_EVERY_MS:
            self._book(minute, exits, entries, rows)
        elif rows:
            self._db.executemany("INSERT OR IGNORE INTO signals VALUES (?, ?, ?, ?)", rows)
        if rows:
            self._hour = hour
        if problem is not None:
            raise problem
        return [f"jual {a}" for a in exits] + [f"beli {a}" for a in entries]

    def _book(
        self, minute: int, exits: dict[str, str], entries: dict[str, str], rows: list[tuple[Any, ...]]
    ) -> None:
        fill_minute = self._minute()
        if exits or entries:
            fill_minute += MINUTE_MS  # starts after the decision
            self._sleep(max(0.0, fill_minute / 1000 - self._now()) + 3)
        usdt_idr = _minute_open(self._fetch, "USDTIDR", fill_minute)
        usdt = {a: _minute_open(self._fetch, f"{a}USDT", fill_minute) for a in ASSETS}
        db = self._db
        db.execute("BEGIN IMMEDIATE")
        try:
            db.executemany("INSERT OR IGNORE INTO signals VALUES (?, ?, ?, ?)", rows)
            for asset, note in {**exits, **entries}.items():
                side = "sell" if asset in exits else "buy"
                fill = _fill(db, asset, side, usdt[asset] * usdt_idr)
                _store_fill(db, asset, fill_minute, fill_minute, fill)
                if side == "sell":
                    db.execute("DELETE FROM positions WHERE asset = ?", (asset,))
                else:
                    target = usdt[asset] * (1 + self._model.target)
                    stop = usdt[asset] * (1 - self._model.stop)
                    db.execute(
                        "INSERT INTO positions VALUES (?, ?, ?, ?, ?)",
                        (asset, fill_minute, *map(str, (usdt[asset], target, stop))),
                    )
                    note += (
                        f"\nTarget: {_usdt(target)} (+{self._model.target * 100:.0f}%) · "
                        f"Stop-loss: {_usdt(stop)} (-{self._model.stop * 100:.0f}%) · "
                        f"paling lama {self._model.max_hours} jam"
                    )
                db.execute("INSERT INTO notes VALUES (?, ?, ?)", (asset, fill_minute, note))
            total = sum((_liquidation(db, a, usdt[a] * usdt_idr) for a in ASSETS), Decimal(0))
            db.execute("INSERT OR REPLACE INTO equity VALUES (?, ?)", (fill_minute, str(total)))
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
        self._valued = minute

    def run(self) -> None:
        while True:
            try:
                for message in self.step():
                    print(message, flush=True)
            except (DataError, httpx.HTTPError) as exc:
                print(f"dilewati, dicoba lagi menit berikutnya: {exc}", file=sys.stderr, flush=True)
            self._sleep(MINUTE_MS / 1000 - self._now() % 60 + 5)


def _usdt(value: str | Decimal) -> str:
    """Indonesian notation: 51.364 USDT, 97,5 USDT, 0,7688 USDT."""
    number = float(value)
    text = f"{number:,.0f}" if number >= 1000 else f"{number:.6g}"
    return text.translate(str.maketrans(",.", ".,")) + " USDT"


def _percent(value: float, digits: int) -> str:
    return f"{value * 100:+.{digits}f}%".replace(".", ",")


def status(db: sqlite3.Connection) -> str:
    db.executescript(_SCHEMA)
    lines = ["Akun 4 · trading aktif (SIMULASI, bukan uang sungguhan)"]
    if latest := db.execute("SELECT liquidation FROM equity ORDER BY ts_ms DESC LIMIT 1").fetchone():
        lines.append(f"Nilai Rp{Decimal(latest[0]):,.0f}")
    for asset in ASSETS:
        position = db.execute("SELECT target, stop FROM positions WHERE asset = ?", (asset,)).fetchone()
        signal = db.execute(
            "SELECT probability, expected FROM signals WHERE asset = ? ORDER BY hour_ms DESC LIMIT 1",
            (asset,),
        ).fetchone()
        text = f"{asset}: " + (
            f"dipegang, target {_usdt(position[0])}, stop {_usdt(position[1])}" if position else "kas"
        )
        if signal:
            text += f"; peluang target {signal[0] * 100:.0f}%, hasil perkiraan {signal[1] * 100:+.2f}%"
        lines.append(text)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.virtual.active", description=__doc__)
    parser.add_argument("command", choices=("run", "status"))
    parser.add_argument("--db", type=Path, default=STATE_DIR / DB_NAME)
    args = parser.parse_args(argv)
    with closing(open_db(args.db)) as db:
        if args.command == "status":
            print(status(db))
            return 0
        with httpx.Client(timeout=15) as client:
            Active(db, binance(client), hourly(client), Model.load()).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

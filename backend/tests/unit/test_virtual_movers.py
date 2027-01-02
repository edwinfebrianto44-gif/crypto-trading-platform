"""Account 4 on fast-moving coins: choice of coins, signals, order book fills, exits."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.virtual.donchian import DataError
from app.virtual.movers import (
    HOUR_MS,
    MINUTE_MS,
    Hour,
    Movers,
    Ticker,
    buy,
    choose,
    continuous,
    open_db,
    price,
    sell,
    signal,
    stake,
)
from app.virtual.notify import ACCOUNTS, trades

START = 500_000 * HOUR_MS
D = Decimal


def candles(last: float, volume: float = 50.0, count: int = 400, end: int = START) -> list[Hour]:
    """Quiet market around 100, then one last closed candle."""
    flat = [Hour(end - i * HOUR_MS, 101, 99, 100 + i % 2 * 0.5, 10) for i in range(count, 1, -1)]
    return [*flat, Hour(end - HOUR_MS, max(last, 101), min(last, 99), last, volume)]


def ticker(bid: str, *, spread: str = "0.002", volume: int = 2_000_000_000, high: str = "120") -> Ticker:
    return Ticker(D(bid), D(bid) * (1 + D(spread)), D(high), D(100), D(volume))


class Market:
    def __init__(self) -> None:
        self.bid = D("102.9")
        self.last = 103.0
        self.end = START
        self.broken = False

    def closed_markets(self) -> set[str]:
        return set()

    def tickers(self) -> dict[str, Ticker]:
        return {"abc": ticker(str(self.bid)), "usdt": ticker("16000")}

    def hours(self, asset: str, start_ms: int, end_ms: int) -> list[Hour]:
        return candles(self.last, end=self.end)

    def book(self, asset: str) -> tuple[list[tuple[Decimal, Decimal]], list[tuple[Decimal, Decimal]]]:
        if self.broken:
            raise DataError("offline")
        return [(self.bid, D(10_000))], [(self.bid * D("1.002"), D(10_000))]


def start(folder: Path) -> tuple[Movers, Market, list[float]]:
    market, clock = Market(), [START / 1000 + 65]
    return Movers(open_db(folder / "m.sqlite3"), market, now=lambda: clock[0]), market, clock  # type: ignore[arg-type]


def test_chooses_every_coin_that_can_be_traded() -> None:
    tickers = {
        "calm": ticker("100", high="102"),
        "wild": ticker("100", high="180"),
        "thin": ticker("100", high="300", volume=1000),
        "wide": ticker("100", high="300", spread="0.05"),
        "halted": ticker("100", high="300"),
        "btc": ticker("100", high="110"),
        "usdt": ticker("100", high="300"),
    }
    assert choose(tickers, {"halted"}) == ["wild", "calm"]
    many = {f"c{i}": ticker("100") for i in range(25)}
    assert len(choose(many, set())) == 25


def test_fills_walk_the_book_and_include_every_cost() -> None:
    bids, asks = [(D(99), D(500)), (D(98), D(5000))], [(D(101), D(500)), (D(102), D(5000))]
    bought = buy(D(100_000), bids, asks)
    assert bought.gross + bought.fee == 100_000
    assert bought.quantity == pytest.approx(D(500) + (bought.gross - 50_500) / 102, abs=D("1e-7"))
    sold = sell(bought.quantity, bids, asks)
    assert sold.gross == pytest.approx(D(49_500) + (bought.quantity - 500) * 98, abs=D("0.01"))
    assert sold.cash == sold.gross - sold.fee - sold.tax
    with pytest.raises(DataError):
        buy(D(10_000_000), bids, asks)
    with pytest.raises(DataError):
        sell(D(6000), bids, asks)


def test_signals() -> None:
    assert "menembus" in signal("abc", candles(103)).reason  # type: ignore[union-attr]
    assert signal("abc", candles(103, volume=10)) is None  # no extra volume
    assert signal("abc", candles(100.5)) is None
    assert signal("abc", candles(103, count=200)) is None  # listed too recently
    rising = [Hour(i * HOUR_MS, 101 + i * 0.1, 99 + i * 0.1, 100 + i * 0.1 + i % 2, 10) for i in range(1500)]
    last = rising[-1].close - 12
    dip = [*rising, Hour(1500 * HOUR_MS, last + 12, last, last, 10)]
    assert "turun sesaat" in signal("abc", dip).reason  # type: ignore[union-attr]


def test_hours_without_trades_are_filled_and_the_open_hour_is_ignored() -> None:
    hours = candles(103)
    open_hour = Hour(START, 500, 500, 500, 500)
    filled = continuous([*hours[:50], *hours[53:], open_hour], START - HOUR_MS)
    assert len(filled) == len(hours)
    assert filled[51].volume == 0
    assert continuous(hours[:-1], START - HOUR_MS) == []


@pytest.mark.parametrize(
    ("bid", "minutes", "reason"),
    [("108.3", 30, "target profit"), ("99", 30, "stop-loss"), ("103", 24 * 60, "batas waktu")],
)
def test_buy_and_sell_with_telegram_text(tmp_path: Path, bid: str, minutes: int, reason: str) -> None:
    engine, market, clock = start(tmp_path)
    assert engine.step() == ["beli abc"]
    clock[0] += 60
    assert engine.step() == []
    market.last, market.end = 103.0, START - 5 * HOUR_MS  # no further signal
    market.bid = D(bid)
    clock[0] += 60 * (minutes - 1)
    market.broken = True
    assert engine.step() == []  # no book: the position stays and the sale is tried again
    market.broken = False
    assert engine.step() == ["jual abc"]
    account = next(a for a in ACCOUNTS if a.key == "fast")
    first, second = [m.text for m in trades(account, engine._db)]
    assert "AKUN 4" in first
    assert "BELI ABC" in first
    assert "Harga: Rp103 ·" in first
    assert reason in second
    assert ("Untung" if bid == "108.3" else "Rugi") in second
    assert f"Dipegang: {minutes // 60} jam {minutes % 60} menit" in second
    spent, got = (D(c) for (c,) in engine._db.execute("SELECT cash FROM fills ORDER BY fill_ms"))
    value = D(engine._db.execute("SELECT liquidation FROM equity ORDER BY ts_ms DESC").fetchone()[0])
    assert value == 100_000 - spent + got
    assert 50_000 < spent < 56_000  # a 3 % stop and the costs lose 2 % of the account
    assert "Porsi: 5" in first
    assert "dari modal Rp100.000" in second


def test_old_signals_and_an_empty_pool_are_skipped(tmp_path: Path) -> None:
    engine, _, clock = start(tmp_path)
    clock[0] = START / 1000 + 15 * 60
    assert engine.step() == []
    assert [a for (a,) in engine._db.execute("SELECT asset FROM sleeves")] == ["ABC"]
    engine._hour, clock[0] = -1, START / 1000 + MINUTE_MS / 1000
    engine._db.execute("UPDATE deposits SET amount = '19999'")
    assert engine.step() == []


def test_the_amount_follows_the_risk() -> None:
    usual = stake(D(100_000), D(100_000), 0.01, D("0.002"))
    assert usual * (D("0.03") + D("0.006322") + D("0.002")) == pytest.approx(D(2000), abs=D("0.01"))
    assert stake(D(100_000), D(100_000), 0.06, D("0.002")) < usual  # wilder
    assert stake(D(100_000), D(100_000), 0.01, D("0.008")) < usual  # more expensive to trade
    assert stake(D(100_000), D(30_000), 0.01, D("0.002")) == 30_000


def test_money_arrives_once_a_month(tmp_path: Path) -> None:
    engine, market, clock = start(tmp_path)
    market.last = 100.5  # no signal
    engine.step()
    clock[0] += 60
    engine.step()
    assert engine.cash() == 100_000
    clock[0] += 31 * 86_400
    engine.step()
    assert engine.cash() == 200_000
    assert D(engine._db.execute("SELECT max(liquidation) FROM equity").fetchone()[0]) == 200_000


def test_prices_below_one_rupiah_stay_readable() -> None:
    assert price("51364.2") == "51.364"
    assert price("0.0768812") == "0,07688"
    assert price("0.00000123") == "0,00000123"
    assert datetime.fromtimestamp(START / 1000, UTC).year == 2027

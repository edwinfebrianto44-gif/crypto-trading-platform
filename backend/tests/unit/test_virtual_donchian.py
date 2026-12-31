"""Donchian virtual account: the rule, fills after the decision, repeat runs and missing data."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.paper.accounts import AJAIB_COSTS, buy_with_cash, sell_all
from app.virtual.donchian import (
    ASSETS,
    DAY_MS,
    MINUTE_MS,
    Bar,
    DataError,
    Realtime,
    decide,
    open_db,
    status,
    tick,
)

DAY0 = 20_000 * DAY_MS


def bars(closes: list[int], *, start: int = DAY0) -> list[Bar]:
    return [
        Bar(start + i * DAY_MS, Decimal(c), Decimal(c + 1), Decimal(c - 1), Decimal(c))
        for i, c in enumerate(closes)
    ]


class World:
    def __init__(self) -> None:
        self.closes = [100] * 21
        self.now = (DAY0 + 21 * DAY_MS) / 1000 + 130.5
        self.price = 100
        self.minutes: list[int] = []

    def fetch(self, symbol: str, interval: str, limit: int) -> list[Bar]:
        if interval == "1d":
            today = Bar(DAY0 + len(self.closes) * DAY_MS, *[Decimal(9999)] * 4)  # still open: must be ignored
            return [*bars(self.closes), today][-limit:]
        minute = int(self.now * 1000) // MINUTE_MS * MINUTE_MS
        self.minutes.append(minute)
        price = Decimal(16000 if symbol == "USDTIDR" else self.price)
        return [Bar(minute, price, price, price, price)]

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def tick(self, db: object) -> list[str]:
        return tick(db, self.fetch, now=lambda: self.now, sleep=self.sleep)  # type: ignore[arg-type]

    def next_day(self, close: int) -> None:
        self.closes.append(close)
        self.price = close
        self.now += 86400


@pytest.mark.parametrize(
    ("last", "holding", "action"),
    [(101, False, "hold"), (102, False, "buy"), (102, True, "hold"), (99, True, "hold"), (98, True, "sell"),
     (98, False, "hold")],
)  # fmt: skip
def test_rule_uses_the_range_before_the_decided_day(last: int, holding: bool, action: str) -> None:
    assert decide(bars([100] * 20 + [last]), holding).action == action


def test_exit_uses_ten_days_and_entry_twenty() -> None:
    signal = decide(bars([150] + [50] * 9 + [100] * 10 + [98]), True)
    assert (signal.high20, signal.low10, signal.action) == (151, 99, "sell")


def test_gap_or_short_history_is_refused() -> None:
    days = bars([100] * 22)
    with pytest.raises(DataError, match="gap"):
        decide(days[:10] + days[11:], False)
    with pytest.raises(DataError, match="not enough"):
        decide(days[:20], False)


def test_buy_and_sell_after_the_decision_and_only_once(tmp_path: Path) -> None:
    world, db = World(), open_db(tmp_path / "v.sqlite3")
    assert world.tick(db) == []
    world.next_day(120)
    decided = int(world.now * 1000)
    assert len(world.tick(db)) == len(ASSETS)
    assert db.execute("SELECT min(fill_ms) FROM fills").fetchone()[0] > decided
    assert world.tick(db) == []  # same day again
    world.next_day(90)
    assert len(world.tick(db)) == len(ASSETS)
    bought = buy_with_cash(Decimal("100000.00"), Decimal(120 * 16000), AJAIB_COSTS)
    expected = sell_all(bought.quantity, Decimal(90 * 16000), AJAIB_COSTS).cash_idr
    assert {Decimal(r[0]) for r in db.execute("SELECT cash FROM sleeves")} == {expected}
    last = db.execute("SELECT liquidation FROM equity ORDER BY ts_ms DESC").fetchone()[0]
    assert Decimal(last) == expected * len(ASSETS)
    assert "SIMULASI" in status(db)


def test_missing_day_changes_nothing(tmp_path: Path) -> None:
    world, db = World(), open_db(tmp_path / "v.sqlite3")
    world.now += 86400  # the exchange has not published yesterday
    world.closes[-1:] = [100]
    world.fetch = lambda s, i, n: bars([100] * 21)  # type: ignore[method-assign]
    with pytest.raises(DataError, match="not available"):
        world.tick(db)
    assert db.execute("SELECT count(*) FROM decisions").fetchone()[0] == 0


def test_realtime_trades_within_the_day_without_waiting_for_the_close(tmp_path: Path) -> None:
    world, db = World(), open_db(tmp_path / "r.sqlite3")
    fetched: list[str] = []

    def fetch(symbol: str, interval: str, limit: int) -> list[Bar]:
        fetched.append(interval)
        if interval == "1d":
            return world.fetch(symbol, interval, limit)
        minute = int(world.now * 1000) // MINUTE_MS * MINUTE_MS
        price = Decimal(16000 if symbol == "USDTIDR" else world.price)
        return [Bar(minute - i * MINUTE_MS, price, price, price, price) for i in (1, 0)]

    live = Realtime(db, fetch, now=lambda: world.now, sleep=world.sleep)
    assert live.step() == []
    world.now += 60
    world.price = 102  # above the 20-day high of 101, same day
    seen = int(world.now * 1000)
    assert len(live.step()) == len(ASSETS)
    assert db.execute("SELECT min(fill_ms) FROM fills").fetchone()[0] > seen
    world.now += 60
    assert live.step() == []  # already holding
    world.now += 60
    world.price = 98  # below the 10-day low of 99, still the same day
    assert len(live.step()) == len(ASSETS)
    assert db.execute("SELECT count(*) FROM fills").fetchone()[0] == 2 * len(ASSETS)
    assert fetched.count("1d") == len(ASSETS)  # the channel is loaded once per day
    assert "realtime" in status(db, realtime=True)

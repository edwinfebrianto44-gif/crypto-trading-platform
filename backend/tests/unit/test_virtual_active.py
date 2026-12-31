"""Active virtual account: entries by expected value, target, stop, time limit, outage."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.virtual import active
from app.virtual.active import HOUR_MS, Active, Hour, Model, features
from app.virtual.donchian import ASSETS, MINUTE_MS, Bar, DataError, open_db

START = 500_000 * HOUR_MS


def model(expected_positive: bool) -> Model:
    bias = 5.0 if expected_positive else -5.0
    return Model(
        (bias, *[0.0] * 14), (0.0,) * 14, (1.0,) * 14, 1.05, 0.975, Decimal("0.05"), Decimal("0.03"), 96
    )


class World:
    def __init__(self, folder: Path, *, buys: bool = True) -> None:
        self.now = START / 1000 + 5
        self.price = 100.0
        self.low: float | None = None
        self.db = open_db(folder / "a.sqlite3")
        self.engine = Active(
            self.db, self.fetch, self.hours, model(buys), now=lambda: self.now, sleep=self.sleep
        )

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def fetch(self, symbol: str, interval: str, limit: int) -> list[Bar]:
        minute = int(self.now * 1000) // MINUTE_MS * MINUTE_MS
        p = Decimal(16000) if symbol == "USDTIDR" else Decimal(str(self.price))
        low = Decimal(str(self.low)) if self.low and symbol != "USDTIDR" else p
        return [Bar(minute - i * MINUTE_MS, p, p, low, p) for i in range(limit - 1, -1, -1)]

    def hours(self, symbol: str, start: int) -> list[Hour]:
        end = int(self.now * 1000) // HOUR_MS * HOUR_MS  # includes the open hour, which must be ignored
        return [
            Hour(t, 101 + t // HOUR_MS % 3, 99, 100 + t // HOUR_MS % 2, 5)
            for t in range(start, end + 1, HOUR_MS)
        ]

    def minutes(self, count: int) -> list[str]:
        self.now += 60 * count
        return self.engine.step()

    def note(self) -> str:
        return str(self.db.execute("SELECT note FROM notes ORDER BY fill_ms DESC LIMIT 1").fetchone()[0])

    def holding(self) -> int:
        return int(self.db.execute("SELECT count(*) FROM positions").fetchone()[0])


def test_buys_only_when_the_expected_result_after_costs_is_positive(tmp_path: Path) -> None:
    world = World(tmp_path, buys=False)
    assert world.engine.step() == []
    assert world.db.execute("SELECT count(*) FROM signals").fetchone()[0] == len(ASSETS)


def test_break_even_gross_is_negative_after_costs() -> None:
    flat = Model((0.0, *[0.0] * 14), (0.0,) * 14, (1.0,) * 14, 1.0, 1.0, Decimal("0.05"), Decimal("0.03"), 96)
    probability, expected = flat.evaluate([0.0] * 14)
    assert probability == pytest.approx(0.5)
    assert expected == pytest.approx(-0.01006, abs=1e-4)


@pytest.mark.parametrize(
    ("price", "low", "minutes", "reason"),
    [(105.1, None, 2, "target profit"), (99.0, 96.9, 2, "stop-loss"), (105.1, 96.9, 2, "stop-loss"),
     (101.0, None, 96 * 60 + 2, "batas waktu")],
)  # fmt: skip
def test_exits(tmp_path: Path, price: float, low: float | None, minutes: int, reason: str) -> None:
    world = World(tmp_path)
    assert len(world.engine.step()) == len(ASSETS)
    assert "Stop-loss: 97 USDT" in world.note()
    world.engine._model = model(False)
    assert world.minutes(1) == []
    world.price, world.low = price, low
    assert world.minutes(minutes) == [f"jual {a}" for a in ASSETS]
    assert reason in world.note()
    assert world.holding() == 0


def test_stop_still_works_when_hourly_data_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(tmp_path)
    world.engine.step()

    def broken(*args: Any) -> Any:
        raise DataError("no hours")

    monkeypatch.setattr(world.engine, "_fetch_hours", broken)
    world.price = 90.0
    with pytest.raises(DataError):
        world.minutes(60)
    assert world.holding() == 0


def test_features_refuse_gaps_and_the_shipped_model_loads() -> None:
    hours = [Hour(i * HOUR_MS, 101, 99, 100, 5) for i in range(1600)]
    loaded = Model.load()
    assert len(features(hours, 0.0)) == len(loaded.mean) == len(loaded.weights) - 1
    with pytest.raises(DataError, match="gap"):
        features(hours[:50] + hours[51:], 0.0)
    assert active.MODEL_FILE.exists()

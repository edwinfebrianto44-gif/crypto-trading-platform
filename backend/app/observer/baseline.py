"""The statistical model without an LLM: a frozen copy of the hourly model of virtual account 4.

Copied on purpose: the observer must not depend on an account's code, and retraining that account must not
change the baseline in the middle of the comparison. ``tests/unit/test_observer.py`` checks that both give the
same numbers. Part of the locked protocol.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

MODEL_FILE: Final = Path(__file__).with_name("baseline.json")
HOUR_MS: Final = 3_600_000
HISTORY: Final = 6000
# What is left of one unit after buying and selling: commission, tax, spread and slippage. No swap: spot only.
KEPT: Final = {
    "ajaib": 0.999 * (1 - 0.003 - 0.0021) / (1.001 * 1.003),
    "indodax": 0.992,
    "stress": 0.999 * (1 - 0.003 - 0.0021) / (1.001 * 1.003) - 0.003,
}


@dataclass(frozen=True, slots=True)
class Bar:
    open_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class Baseline:
    weights: tuple[float, ...]
    mean: tuple[float, ...]
    std: tuple[float, ...]
    gross_win: float
    gross_other: float
    target: float
    stop: float
    max_hours: int

    @classmethod
    def load(cls, path: Path = MODEL_FILE) -> Baseline:
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            tuple(d["weights"]),
            tuple(d["mean"]),
            tuple(d["std"]),
            d["gross_win"],
            d["gross_other"],
            float(d["target"]),
            float(d["stop"]),
            d["max_hours"],
        )

    def score(self, features: Sequence[float]) -> float:
        """Log-odds that the target is reached first."""
        return self.weights[0] + sum(
            w * (x - m) / s
            for w, x, m, s in zip(self.weights[1:], features, self.mean, self.std, strict=True)
        )

    def expected(self, p: float, cost: str = "ajaib") -> float:
        """Expected net return of buying now, after all costs."""
        return (p * self.gross_win + (1 - p) * self.gross_other) * KEPT[cost] - 1


def _smooth(values: Sequence[float], weight: float) -> float:
    result = values[0]
    for value in values:
        result += weight * (value - result)
    return result


def day_change(bars: Sequence[Bar]) -> float:
    return math.log(bars[-1].close / bars[-25].close)


def features(bars: Sequence[Bar], btc_day_change: float) -> list[float]:
    """The 14 price features for the last closed hour. Raises ``ValueError`` for short or broken history."""
    if len(bars) < 1500 or bars[-1].open_ms - bars[0].open_ms != (len(bars) - 1) * HOUR_MS:
        raise ValueError("short or broken hourly history")
    closes = [b.close for b in bars]
    before = [closes[0], *closes[:-1]]
    moves = [c - b for c, b in zip(closes, before, strict=True)]
    up = _smooth([max(m, 0.0) for m in moves], 1 / 14)
    down = _smooth([max(-m, 0.0) for m in moves], 1 / 14)
    ranges = [max(b.high - b.low, abs(b.high - c), abs(b.low - c)) for b, c in zip(bars, before, strict=True)]
    close = closes[-1]
    atr = _smooth(ranges, 1 / 14) / close
    window = bars[-49:-1]
    volume_ratio = bars[-1].volume / (sum(b.volume for b in window) / 48 + 1e-9)
    result = [math.log(close / closes[-1 - n]) / (atr * math.sqrt(n)) for n in (1, 4, 24, 72, 168)]
    result.append((100 * up / (up + down + 1e-12) - 50) / 20)
    result += [
        (close / _smooth(closes, 2 / (n + 1)) - 1) / atr / scale
        for n, scale in ((50, 5), (200, 10), (1200, 20))
    ]
    result += [
        (close / max(b.high for b in window) - 1) / atr,
        (close / min(b.low for b in window) - 1) / atr / 5,
        math.log(atr * 100),
        math.log(volume_ratio + 0.01),
        btc_day_change * 20,
    ]
    return [min(5.0, max(-5.0, x)) for x in result]


def outcome(model: Baseline, bars: Sequence[Bar], entry: int) -> tuple[float, bool, int] | None:
    """(gross result, target reached first, exit index) of buying at ``bars[entry].open``, or None while it is
    still open. When one candle touches both, the stop counts."""
    price = bars[entry].open
    for i in range(entry, min(entry + model.max_hours, len(bars))):
        bar = bars[i]
        if bar.low <= price * (1 - model.stop):
            return min(bar.open / price, 1 - model.stop), False, i
        if bar.high >= price * (1 + model.target):
            return 1 + model.target, True, i
        if i == entry + model.max_hours - 1:
            return bar.close / price, False, i
    return None

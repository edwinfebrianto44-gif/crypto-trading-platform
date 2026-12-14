"""Regenerate talib_patterns_reference.json for tests/unit/test_ta_patterns.py (not run by the test suite).

It needs TA-Lib 0.8.4 and the numpy it installs, in a throwaway virtual environment rather than the
backend's (use bin/python instead of Scripts\\python.exe on Linux and macOS):

    python -m venv <tmp>\\venv
    <tmp>\\venv\\Scripts\\python.exe -m pip install TA-Lib==0.8.4
    <tmp>\\venv\\Scripts\\python.exe backend\\tests\\unit\\data\\make_talib_patterns_reference.py

Six TA-Lib functions run with the default candle settings (penetration 0.3 for the stars) on:

- 3,000 synthetic candles from a fixed seed, built to give many small bodies, long wicks and gaps, the six
  patterns and near misses. The three 1,000-candle segments use the price grids 1/64, 0.01 (an exchange
  tick) and 0.000001. They also hold traps that only a port repeating TA-Lib's arithmetic gets right:
  - 18 tie traps on the 1/64 grid, where all the arithmetic is exact: one measure sits exactly on a
    threshold (an average body or range, the hammer's distance to the prior low, a zero gap, the 30%
    close), so a < written as <= or the reverse changes the result.
  - 16 fused multiply-add traps: the third star candle closes exactly 30% into the first body, at prices
    where a fused multiply-add and a separate multiply and add round to different sides. TA-Lib fuses in
    CDLMORNINGSTAR only.
  - two crashes with ranges of 40-140% of the price. With ordinary candles TA-Lib's running totals of
    ranges and bodies are exact; with these they are not, and the total of ranges stays a rounding error
    below zero through the flat candles after them, which are therefore not dojis for TA-Lib.
  - runs of flat candles (no movement), where the averages are zero.
- The Binance candles of the Phase 2 prototype (docs/upgrade/evidence/phase2/runs/ta-patterns): 1h for BTC
  (October and November 2026), ETH, SOL, BNB and XRP (November 2026) and 15m for BTC (November 2026), from
  data.binance.vision, checked against the SHA-256 that Phase 2 recorded in outputs/checksums.txt. Its 5m and
  1m sets are left out to keep the fixture small; the paper engine reads patterns on 15m to 1d.

The fixture keeps the inputs, TA-Lib's lookbacks, and only the nonzero outputs ([index, value] pairs) with
their counts.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import random
import sys
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import talib
from talib import abstract

OUTPUT = Path(__file__).with_name("talib_patterns_reference.json")
SEED = 20261214
COUNT = 3000
SEGMENT = 1000
FLAT_LENGTH, CRASH_LENGTH = 12, 30
TIE_TRAPS = [
    "shooting touch", "star touch morning", "star touch evening", "hammer body", "hammer near",
    "hammer upper", "shooting body", "shooting lower", "shooting gap", "star short morning",
    "star short evening", "star long morning", "star long evening", "star third morning",
    "star third evening", "star reach morning", "star reach evening", "shooting close",
]  # fmt: skip
# Where the special runs start (see Synthetic.tie_trap, fma_trap, flat and crash): the tie traps every 55
# candles in the 1/64 segment, the rest in the other two.
EVENTS = {20 + 55 * n: kind for n, kind in enumerate(TIE_TRAPS)} | {
    1100: "fma morning", 1150: "flat", 1200: "fma evening", 1275: "fma morning", 1400: "flat",
    1475: "fma evening", 1525: "fma morning", 1650: "flat", 1725: "fma evening", 1775: "fma morning",
    1900: "flat", 1950: "fma evening", 2050: "fma morning", 2100: "fma evening", 2150: "flat",
    2250: "fma morning", 2300: "crash", 2400: "fma evening", 2450: "fma morning", 2550: "fma evening",
    2600: "crash", 2750: "fma morning", 2850: "fma evening", 2900: "flat",
}  # fmt: skip
# Tie traps after candles with body 0.25 and range 1.25 (0.1 x range = 0.125, 0.2 x range = 0.25), the last
# of them white or not: open and close (above the prior candle's low for a hammer, above its body top for a
# shooting star), upper and lower shadow.
SHADOW_TIES = {
    "hammer body": (False, 0.125, 0.375, 0.0, 0.5),  # body = average body
    "hammer near": (False, 0.25, 0.375, 0.0, 0.75),  # body bottom = prior low + 0.2 x average range
    "hammer upper": (False, 0.0, 0.125, 0.125, 0.75),  # upper shadow = 0.1 x average range
    "shooting body": (False, 0.25, 0.5, 0.5, 0.0),  # body = average body
    "shooting lower": (False, 0.25, 0.375, 0.5, 0.125),  # lower shadow = 0.1 x average range
    "shooting gap": (False, 0.0, 0.125, 0.5, 0.0625),  # opens at the prior open: no gap
    "shooting touch": (False, 0.125, 0.0, 0.5, 0.0625),  # closes at the prior open
    "shooting close": (True, 0.125, 0.0, 0.5, 0.0625),  # closes at the prior close
}
# Star ties after candles with body 0.5: (first body, star body, gap, third opens at the star's far end,
# third close beyond the first close).
STAR_TIES = {
    "star short": (1.4375, 0.59375, 1 / 64, True, 0.5),  # star body = its average
    "star long": (0.5, 0.125, 1 / 64, True, 0.375),  # first body = its average
    "star third": (1.5, 0.125, 1 / 64, False, 0.546875),  # third body = its average, 0.5625
    "star reach": (1.25, 0.125, 0.25, True, 0.375),  # third closes exactly 30% into the first body
    "star touch": (1.25, 0.125, 0.0, True, 0.5),  # the star closes at the first close: no gap
}
SYNTHETIC_INTERVAL_MS = 3_600_000
PENETRATION = 0.3
FUNCTIONS: dict[str, dict[str, float]] = {
    "CDLDOJI": {},
    "CDLHAMMER": {},
    "CDLSHOOTINGSTAR": {},
    "CDLENGULFING": {},
    "CDLMORNINGSTAR": {"penetration": PENETRATION},
    "CDLEVENINGSTAR": {"penetration": PENETRATION},
}
BINANCE = "https://data.binance.vision/data/spot/monthly/klines"
INTERVAL_MS = {"15m": 900_000, "1h": 3_600_000}
# The monthly files and the SHA-256 that Phase 2 recorded for them.
PHASE2_SHA256 = {
    "BTCUSDT-1h-2026-10": "da174c1563c8436f1700be3587800376f6edadfa12e28a142ac8a5dc53f2d1a3",
    "BTCUSDT-1h-2026-11": "685950d060b6a819c8831d4f3064c7517237901d1e9190940031319c1228f9cc",
    "ETHUSDT-1h-2026-11": "78558bba89323c271cf621ae3105d0649cf25416f7ebea7425d4928714c20f8e",
    "SOLUSDT-1h-2026-11": "4d6364e791fb3f9cec523a731b013a3478d404c609e92570597eb3b34933a517",
    "BNBUSDT-1h-2026-11": "ce7f165ec7751fef39c97fa2a83958c76dcad4c6b63eabd843f576b1b24bf414",
    "XRPUSDT-1h-2026-11": "4d49fc74f2da6ce7517fac5e5221e0aeb1d10af299265e21b6f407ca1d2c2697",
    "BTCUSDT-15m-2026-11": "627eae59704122637b3432f382a61f07aa1179a5fe84a10c8934911193523907",
}
REAL_DATASETS = {
    "BTCUSDT 1h": ["BTCUSDT-1h-2026-10", "BTCUSDT-1h-2026-11"],
    "ETHUSDT 1h": ["ETHUSDT-1h-2026-11"],
    "SOLUSDT 1h": ["SOLUSDT-1h-2026-11"],
    "BNBUSDT 1h": ["BNBUSDT-1h-2026-11"],
    "XRPUSDT 1h": ["XRPUSDT-1h-2026-11"],
    "BTCUSDT 15m": ["BTCUSDT-15m-2026-11"],
}

Candle = tuple[float, float, float, float]  # open, high, low, close


class Synthetic:
    """Random candles mixed with pattern motifs whose sizes straddle TA-Lib's thresholds."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.candles: list[Candle] = []
        self.last = 100.0

    def size(self) -> float:
        """A high-low range of about 1% of the price."""
        return self.last * 0.01 * math.exp(self.rng.gauss(0.0, 0.3))

    def add(self, open_: float, close: float, upper: float, lower: float) -> None:
        self.candles.append((open_, max(open_, close) + upper, min(open_, close) - lower, close))
        self.last = close

    def opening(self, size: float) -> float:
        """Half of the candles open at the previous close, as on an exchange; the others gap a little."""
        return self.last if self.rng.random() < 0.5 else self.last + self.rng.gauss(0.0, 0.15) * size

    def random_candle(self) -> None:
        r = self.rng
        size = self.size()
        kind = r.random()
        if kind < 0.3:
            body = size * r.uniform(0.0, 0.08)  # doji-like
        elif kind < 0.65:
            body = size * r.uniform(0.05, 0.35)
        else:
            body = size * r.uniform(0.35, 0.95)
        share = r.random()
        if r.random() < 0.5:  # one long wick
            share = r.uniform(0.0, 0.1) if r.random() < 0.5 else r.uniform(0.9, 1.0)
        # Mean reversion keeps the price near 100.
        white = r.random() < 0.5 - 0.4 * math.tanh(5.0 * math.log(self.last / 100.0))
        open_ = self.opening(size)
        self.add(
            open_, open_ + body if white else open_ - body, (size - body) * share, (size - body) * (1 - share)
        )

    def hammer(self) -> None:
        """A falling candle that closes near its low, then a small body on top of a long lower wick."""
        r = self.rng
        size = self.size()
        open_ = self.opening(size)
        self.add(
            open_, open_ - size * r.uniform(0.4, 1.2), size * r.uniform(0.0, 0.3), size * r.uniform(0.0, 0.15)
        )
        span = size * r.uniform(0.6, 1.6)
        body, upper = span * r.uniform(0.0, 0.3), span * r.uniform(0.0, 0.1)
        open_ = self.last + size * r.uniform(-0.3, 0.1)
        close = open_ + body if r.random() < 0.5 else open_ - body
        self.add(open_, close, upper, span - body - upper)

    def shooting_star(self) -> None:
        """A rising candle, then a small body above its body with a long upper wick."""
        r = self.rng
        size = self.size()
        open_ = self.opening(size)
        self.add(
            open_, open_ + size * r.uniform(0.4, 1.2), size * r.uniform(0.0, 0.15), size * r.uniform(0.0, 0.3)
        )
        span = size * r.uniform(0.6, 1.6)
        body, lower = span * r.uniform(0.0, 0.3), span * r.uniform(0.0, 0.1)
        bottom = self.last + size * r.uniform(-0.05, 0.4)
        open_, close = (bottom, bottom + body) if r.random() < 0.5 else (bottom + body, bottom)
        self.add(open_, close, span - body - lower, lower)

    def engulfing(self, bullish: bool) -> None:
        """A candle, then one of the other colour whose body covers it. Ends are often equal (TA-Lib's 80)."""
        r = self.rng
        size = self.size()
        sign = 1.0 if bullish else -1.0
        first_open = self.opening(size)
        first_close = first_open - sign * size * r.uniform(0.1, 0.6)
        self.add(first_open, first_close, size * r.uniform(0.0, 0.3), size * r.uniform(0.0, 0.3))
        near = 0.0 if r.random() < 0.5 else size * r.uniform(-0.05, 0.3)
        far = 0.0 if r.random() < 0.25 else size * r.uniform(-0.1, 0.6)
        self.add(
            first_close - sign * near,
            first_open + sign * far,
            size * r.uniform(0.0, 0.2),
            size * r.uniform(0.0, 0.2),
        )

    def star(self, bullish: bool) -> None:
        """Morning (bullish) or evening star: a long candle, a short body gapping away from it, then a long
        candle back into the first body, by 0 to 90% of it where TA-Lib needs more than 30%."""
        r = self.rng
        size = self.size()
        sign = 1.0 if bullish else -1.0
        first_open = self.opening(size)
        first_body = size * r.uniform(1.0, 2.5)
        first_close = first_open - sign * first_body
        self.add(first_open, first_close, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))
        near_end = first_close - sign * size * r.uniform(-0.05, 0.5)
        far_end = near_end - sign * size * r.uniform(0.0, 0.6)
        star_open, star_close = (near_end, far_end) if r.random() < 0.5 else (far_end, near_end)
        self.add(star_open, star_close, size * r.uniform(0.0, 0.5), size * r.uniform(0.0, 0.5))
        open_ = star_close + sign * size * r.uniform(-0.1, 0.2)
        close = first_close + sign * first_body * r.uniform(0.0, 0.9)
        self.add(open_, close, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))

    def uniform(self, count: int, body: float, size: float) -> None:
        """Candles of one body and range, in alternating colours, on the 1/64 grid: exact averages."""
        self.last = round(self.last * 64) / 64
        wick = (size - body) / 2
        for i in range(count):
            self.add(self.last, self.last + body if i % 2 else self.last - body, wick, wick)

    def tie_trap(self, kind: str) -> None:
        """A hammer, shooting star or star with one measure exactly at TA-Lib's threshold and the others clear
        of theirs. On the 1/64 grid the arithmetic is exact, so the comparison's strictness alone decides."""
        if kind in SHADOW_TIES:
            prior_white, open_, close, upper, lower = SHADOW_TIES[kind]
            self.uniform(12 if prior_white else 13, 0.25, 1.25)
            prior_open, _, prior_low, prior_close = self.candles[-1]
            base = prior_low if kind.startswith("hammer") else max(prior_open, prior_close)
            self.add(base + open_, base + close, upper, lower)
            return
        name, side = kind.rsplit(" ", 1)
        first, star, gap, from_far_end, reach = STAR_TIES[name]
        sign = 1.0 if side == "morning" else -1.0
        self.uniform(12, 0.5, 1.0)
        first_close = self.last - sign * first
        self.add(self.last, first_close, 0.0625, 0.0625)
        near_end = first_close - sign * gap
        far_end = near_end - sign * star
        self.add(far_end, near_end, 0.0625, 0.0625)
        self.add(far_end if from_far_end else near_end, first_close + sign * reach, 0.0625, 0.0625)

    def fma_trap(self, bullish: bool, digits: int) -> None:
        """A clear morning or evening star except for its third candle, which closes exactly 30% into the
        first body on a grid of ``digits`` decimals, at a price where a fused multiply-add and a separate
        multiply and add round to different sides. TA-Lib fuses for CDLMORNINGSTAR only, so these candles
        tell the two apart."""
        r = self.rng
        sign = 1.0 if bullish else -1.0
        tick, size = 10.0**-digits, self.last * 0.01
        while True:
            first_close = round(self.last + size * r.uniform(-0.2, 0.2), digits)
            tens = round(size * r.uniform(2.5, 3.5) / (10 * tick))  # first body: 10 x tens ticks
            first_open = round(first_close + sign * 10 * tens * tick, digits)
            third_close = round(first_close + sign * 3 * tens * tick, digits)
            body = abs(first_close - first_open)
            fused = float(Fraction(sign * body) * Fraction(PENETRATION) + Fraction(first_close))
            separate = first_close + sign * (body * PENETRATION)
            if (sign * third_close > sign * fused) != (sign * third_close > sign * separate):
                break
        self.add(first_open, first_close, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))
        near_end = first_close - sign * size * r.uniform(0.2, 0.4)
        far_end = near_end - sign * size * r.uniform(0.0, 0.1)
        self.add(near_end, far_end, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))
        self.add(far_end, third_close, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))

    def flat(self) -> None:
        """Candles without any movement, as in a halted market."""
        for _ in range(FLAT_LENGTH):
            self.add(self.last, self.last, 0.0, 0.0)

    def crash(self) -> None:
        """Candles around 2 whose ranges are 40-140% of the price, then flat candles and a jump back to 100.
        Ordinary ranges are so small next to the prices that TA-Lib's running totals are exact; these are
        not. The crash is drawn again until TA-Lib's total of ranges is left below zero after the flat run,
        so the last flat candles are not dojis for TA-Lib although their exact average range is 0."""
        r = self.rng
        start = len(self.candles)
        for _ in range(1000):
            del self.candles[start:]
            for _ in range(CRASH_LENGTH):
                centre = 2.0 * math.exp(r.gauss(0.0, 0.2))
                low, high = centre * r.uniform(0.4, 0.8), centre * r.uniform(1.2, 1.8)
                self.candles.append((r.uniform(low, high), high, low, r.uniform(low, high)))
                self.last = self.candles[-1][3]
            self.flat()
            rounded = [[on_grid(i, price) for price in candle] for i, candle in enumerate(self.candles)]
            if talib.CDLDOJI(*np.asarray(rounded, dtype=np.float64).T)[-1] == 0:
                self.last = 100.0
                return
        raise SystemExit("no crash left TA-Lib's total of ranges below zero")


def on_grid(index: int, price: float) -> float:
    segment = index // SEGMENT
    if segment == 0:
        return round(price * 64) / 64
    return round(price, 2 if segment == 1 else 6)


def synthetic_candles() -> list[Candle]:
    series = Synthetic(SEED)
    motifs: list[Callable[[], None]] = [
        series.hammer,
        series.shooting_star,
        lambda: series.engulfing(True),
        lambda: series.engulfing(False),
        lambda: series.star(True),
        lambda: series.star(False),
    ]
    pending = sorted(EVENTS)
    while len(series.candles) < COUNT:
        if pending and len(series.candles) >= pending[0]:
            event = EVENTS[pending.pop(0)]
            if event == "flat":
                series.flat()
            elif event == "crash":
                series.crash()
            elif event.startswith("fma "):
                digits = 2 if len(series.candles) < 2 * SEGMENT else 6
                series.fma_trap(event == "fma morning", digits)
            else:
                series.tie_trap(event)
        elif series.rng.random() < 0.45:
            series.rng.choice(motifs)()
        else:
            series.random_candle()
    return [
        (on_grid(i, o), on_grid(i, h), on_grid(i, low), on_grid(i, c))
        for i, (o, h, low, c) in enumerate(series.candles[:COUNT])
    ]


def download(file: str) -> list[list[str]]:
    symbol, interval, _ = file.split("-", 2)
    url = f"{BINANCE}/{symbol}/{interval}/{file}.zip"
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - a fixed https URL
        blob = response.read()
    actual = hashlib.sha256(blob).hexdigest()
    if actual != PHASE2_SHA256[file]:
        raise SystemExit(f"{file}.zip: SHA-256 {actual} differs from Phase 2's {PHASE2_SHA256[file]}")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        text = archive.read(archive.namelist()[0]).decode()
    return [row for row in csv.reader(io.StringIO(text)) if row and row[0].isdigit()]  # skip a header


def real_dataset(name: str, files: list[str]) -> dict[str, Any]:
    interval = files[0].split("-")[1]
    rows = [row for file in files for row in download(file)]
    # Spot files hold microseconds since 2025 and milliseconds before.
    times = [int(row[0]) // 1000 if int(row[0]) > 10**14 else int(row[0]) for row in rows]
    order = sorted(range(len(rows)), key=times.__getitem__)
    step = INTERVAL_MS[interval]
    if any(times[b] - times[a] != step for a, b in pairwise(order)):
        raise SystemExit(f"{name}: candles are missing or repeated; store the open times instead")
    candles: list[Candle] = [
        (float(rows[i][1]), float(rows[i][2]), float(rows[i][3]), float(rows[i][4])) for i in order
    ]
    return {
        "name": name,
        "source": f"{BINANCE}/<symbol>/{interval}/<symbol>-{interval}-<month>.zip",
        "files": {f"{file}.zip": PHASE2_SHA256[file] for file in files},
        "first_open_time": times[order[0]],
        "interval_ms": step,
        **talib_outputs(candles),
    }


def talib_outputs(candles: list[Candle]) -> dict[str, Any]:
    columns = [np.asarray(values, dtype=np.float64) for values in zip(*candles, strict=True)]
    signals: dict[str, list[list[int]]] = {}
    counts: dict[str, dict[str, int]] = {}
    for function, parameters in FUNCTIONS.items():
        values = getattr(talib, function)(*columns, **parameters)
        pairs = [[int(index), int(values[index])] for index in np.flatnonzero(values)]
        signals[function] = pairs
        counts[function] = {str(value): n for value, n in sorted(Counter(v for _, v in pairs).items())}
    return {
        "open": [c[0] for c in candles],
        "high": [c[1] for c in candles],
        "low": [c[2] for c in candles],
        "close": [c[3] for c in candles],
        "counts": counts,
        "signals": signals,
    }


def main() -> None:
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else OUTPUT
    datasets = [
        {
            "name": "synthetic",
            "source": f"Synthetic in make_talib_patterns_reference.py, seed {SEED}",
            "first_open_time": 0,
            "interval_ms": SYNTHETIC_INTERVAL_MS,
            **talib_outputs(synthetic_candles()),
        }
    ]
    datasets += [real_dataset(name, files) for name, files in REAL_DATASETS.items()]
    payload = {
        "talib": talib.__version__,
        "talib_c": talib.__ta_version__.decode(),
        "numpy": np.__version__,
        "parameters": FUNCTIONS,
        "lookback": {
            function: abstract.Function(function, **parameters).lookback
            for function, parameters in FUNCTIONS.items()
        },
        "datasets": datasets,
    }
    output.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    for dataset in datasets:
        counts = {function: sum(n.values()) for function, n in dataset["counts"].items()}
        print(f"{dataset['name']}: {len(dataset['close'])} candles, {counts}")
    size = output.stat().st_size
    print(f"wrote {output} ({size:,} bytes), TA-Lib {talib.__version__}, numpy {np.__version__}")


if __name__ == "__main__":
    main()

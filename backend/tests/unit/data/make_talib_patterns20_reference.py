"""Regenerate talib_patterns20_reference.json for tests/unit/test_ta_candles20.py (not run by the test suite).

It needs TA-Lib 0.8.4 and the numpy it installs, in a throwaway virtual environment rather than the backend's,
like make_talib_patterns_reference.py, whose synthetic motifs and candles it reuses (bin/python on Linux):

    <tmp>\\venv\\Scripts\\python.exe -m pip install TA-Lib==0.8.4
    <tmp>\\venv\\Scripts\\python.exe backend\\tests\\unit\\data\\make_talib_patterns20_reference.py

The 14 TA-Lib functions behind the 16 TA-Lib forms of app/ta/candles20.py run with the default candle settings
(penetration 0.3 for the stars, 0.5 for CDLDARKCLOUDCOVER) on:

- "synthetic20": 3,000 synthetic candles from a fixed seed with motifs for the eight functions ported in
  candles20.py (and the six frozen ones), sized to straddle TA-Lib's thresholds, on the price grids 1/64, 0.01
  and 0.000001 (1,000 candles each). The 1/64 segment holds 41 tie traps: after uniform candles, where every
  average is exact, one measure of a pattern sits exactly on its threshold (an average body or range, a share
  of it, an equal open, close, high or low), so a < written as <= or the reverse changes the result; each trap
  is checked to give a TA-Lib hit when that measure is moved one 1/64 step to the clear side. The other two
  segments hold 24 multiply-add traps (the hanging man's previous high - 0.2 x average range and the three
  white soldiers' previous close + 0.2 x average range) at prices where a fused multiply-add and a separate
  multiply and add decide differently, each checked the same way (one grid step); TA-Lib 0.8.4 multiplies
  and adds separately there. Such prices exist only just above a power of two, with the averaged ranges from
  prices just below it (see fma_trap); the soldiers' body - 0.6 x average range and the piercing line's
  close + 0.5 x body never depend on fusing.
- the seven datasets of talib_patterns_reference.json (its synthetic candles, with crashes where TA-Lib's
  running totals are inexact, and the six Phase 2 Binance sets): only TA-Lib's output is stored here, with the
  SHA-256 of the candles it was computed from ("inputs_sha256", over json.dumps([open, high, low, close])
  without spaces).
- "windows": 24-candle windows of Binance 5m candles (BTC, ETH, SOL, BNB and XRP against USDT, October and
  November 2026, from data.binance.vision, each monthly file checked against its .CHECKSUM), one around each
  of at most 12 hits per rare form (piercing, dark cloud cover, three white soldiers, three black crows,
  rising and falling three methods), each window judged on its own.

The fixture keeps the inputs, TA-Lib's lookbacks and only the nonzero outputs ([index, value] pairs) with
their counts.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import talib
from talib import abstract

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from make_talib_patterns_reference import Synthetic, on_grid  # noqa: E402

OUTPUT = HERE / "talib_patterns20_reference.json"
PATTERNS_REFERENCE = HERE / "talib_patterns_reference.json"
SEED = 20261218
COUNT, SEGMENT = 3000, 1000
FUNCTIONS: dict[str, dict[str, float]] = {
    "CDLDOJI": {},
    "CDLSPINNINGTOP": {},
    "CDLHAMMER": {},
    "CDLHANGINGMAN": {},
    "CDLINVERTEDHAMMER": {},
    "CDLSHOOTINGSTAR": {},
    "CDLENGULFING": {},
    "CDLPIERCING": {},
    "CDLDARKCLOUDCOVER": {"penetration": 0.5},
    "CDLMORNINGSTAR": {"penetration": 0.3},
    "CDLEVENINGSTAR": {"penetration": 0.3},
    "CDL3WHITESOLDIERS": {},
    "CDL3BLACKCROWS": {},
    "CDLRISEFALL3METHODS": {},
}
TICK = 1 / 64
TIE_TRAPS: list[tuple[str, str]] = [
    (family, variant)
    for family, variants in (
        ("spinning", ("body", "upper", "lower")),
        ("hanging", ("body", "lower", "upper", "near")),
        ("inverted", ("body", "upper", "lower", "gap")),
        ("piercing", ("first", "second", "open", "close", "mid")),
        ("dark", ("first", "open", "close", "mid")),
        ("soldiers", ("upper", "near", "far", "body", "open", "close")),
        ("crows", ("lower", "top", "bottom", "high", "close", "doji")),
        (
            "methods",
            ("first", "small", "hold", "falling", "open", "close", "last", "fall open", "fall close"),
        ),
    )
    for variant in variants
]
TRAP_FUNCTION = {
    "spinning": "CDLSPINNINGTOP",
    "hanging": "CDLHANGINGMAN",
    "inverted": "CDLINVERTEDHAMMER",
    "piercing": "CDLPIERCING",
    "dark": "CDLDARKCLOUDCOVER",
    "soldiers": "CDL3WHITESOLDIERS",
    "crows": "CDL3BLACKCROWS",
    "methods": "CDLRISEFALL3METHODS",
}
FMA_TRAPS = ("fma hanging", "fma near")
# Where the special runs start: tie traps every 23 candles in the 1/64 segment, multiply-add traps and flat
# runs
# in the other two.
EVENTS: dict[int, str] = (
    {20 + 23 * n: f"tie {n}" for n in range(len(TIE_TRAPS))}
    | {start + 80 * n: FMA_TRAPS[n % 2] for start in (1040, 2040) for n in range(12)}
    | {1500: "flat", 2500: "flat", 2980: "flat"}
)
SYNTHETIC_INTERVAL_MS = 3_600_000
VISION = "https://data.binance.vision/data/spot/monthly/klines"
WINDOW_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
WINDOW_MONTHS = ("2026-10", "2026-11")
WINDOW_INTERVAL, WINDOW_INTERVAL_MS = "5m", 300_000
WINDOW_BEFORE, WINDOW_AFTER = 20, 3  # candles before and after the hit
WINDOW_FORMS = {
    "CDLPIERCING": (100,),
    "CDLDARKCLOUDCOVER": (-100,),
    "CDL3WHITESOLDIERS": (100,),
    "CDL3BLACKCROWS": (-100,),
    "CDLRISEFALL3METHODS": (100, -100),
}
WINDOWS_PER_FORM = 12

Candle = tuple[float, float, float, float]  # open, high, low, close


def fused(a: float, b: float, c: float) -> float:
    """a * b + c rounded once."""
    return float(Fraction(a) * Fraction(b) + Fraction(c))


def total(values: list[float]) -> float:
    out = 0.0
    for value in values:
        out += value
    return out


class Synthetic20(Synthetic):
    """The motifs of make_talib_patterns_reference.Synthetic plus motifs and traps for the eight new ports."""

    def __init__(self, seed: int) -> None:
        super().__init__(seed)
        self.traps: dict[str, int] = {}  # trap name -> index of the candle that completes it

    def hanging_man(self) -> None:
        """A rising candle, then a small body near its high with a long lower and a short upper shadow."""
        r = self.rng
        size = self.size()
        open_ = self.opening(size)
        self.add(
            open_, open_ + size * r.uniform(0.4, 1.2), size * r.uniform(0.0, 0.15), size * r.uniform(0, 0.3)
        )
        prior_high = self.candles[-1][1]
        span = size * r.uniform(0.6, 1.6)
        body, upper = span * r.uniform(0.0, 0.3), span * r.uniform(0.0, 0.12)
        bottom = prior_high + size * r.uniform(-0.35, 0.1)
        open_, close = (bottom, bottom + body) if r.random() < 0.5 else (bottom + body, bottom)
        self.add(open_, close, upper, span - body - upper)

    def inverted_hammer(self) -> None:
        """A falling candle, then a small body near or below its body with a long upper shadow."""
        r = self.rng
        size = self.size()
        open_ = self.opening(size)
        self.add(
            open_, open_ - size * r.uniform(0.4, 1.2), size * r.uniform(0.0, 0.3), size * r.uniform(0, 0.15)
        )
        span = size * r.uniform(0.6, 1.6)
        body, lower = span * r.uniform(0.0, 0.3), span * r.uniform(0.0, 0.12)
        top = self.last + size * r.uniform(-0.4, 0.08)
        open_, close = (top, top - body) if r.random() < 0.5 else (top - body, top)
        self.add(open_, close, span - body - lower, lower)

    def piercing(self, bullish: bool) -> None:
        """Piercing line (bullish) or dark cloud cover: a long candle, then one of the other colour opening
        beyond its low (high) and closing 30-105% back into its body, where TA-Lib needs more than 50%."""
        r = self.rng
        size = self.size()
        sign = 1.0 if bullish else -1.0
        open_ = self.opening(size)
        body = size * r.uniform(0.7, 2.5)
        close = open_ - sign * body
        wick = size * r.uniform(0.0, 0.2)
        self.add(
            open_, close, *((size * r.uniform(0, 0.2), wick) if bullish else (wick, size * r.uniform(0, 0.2)))
        )
        end = close - sign * wick
        second_open = end - sign * size * r.uniform(-0.05, 0.3)
        second_close = close + sign * body * r.uniform(0.3, 1.05)
        self.add(second_open, second_close, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))

    def soldiers(self) -> None:
        """Three white candles with short upper shadows, each opening inside or a little above the last
        body."""
        r = self.rng
        size = self.size()
        open_ = self.opening(size)
        for _ in range(3):
            body = size * r.uniform(0.25, 1.2)
            self.add(open_, open_ + body, size * r.uniform(0.0, 0.13), size * r.uniform(0.0, 0.3))
            open_ = self.last - body * r.uniform(-0.3, 0.95)

    def crows(self) -> None:
        """A white candle, then three black ones with short lower shadows, each opening inside the last
        body."""
        r = self.rng
        size = self.size()
        open_ = self.opening(size)
        self.add(
            open_, open_ + size * r.uniform(0.2, 1.0), size * r.uniform(0.0, 0.3), size * r.uniform(0, 0.3)
        )
        open_ = self.last + size * r.uniform(-0.3, 0.15)
        for _ in range(3):
            body = size * r.uniform(0.25, 1.2)
            self.add(open_, open_ - body, size * r.uniform(0.0, 0.3), size * r.uniform(0.0, 0.13))
            open_ = self.last + body * r.uniform(-0.1, 1.05)

    def methods(self, rising: bool) -> None:
        """Rising (falling) three methods: a long candle, three small ones of the other colour drifting back
        inside its range, then a long candle of the first colour."""
        r = self.rng
        size = self.size()
        sign = 1.0 if rising else -1.0
        open_ = self.opening(size)
        body = size * r.uniform(0.6, 2.2)
        first_close = open_ + sign * body
        self.add(open_, first_close, size * r.uniform(0.0, 0.2), size * r.uniform(0.0, 0.2))
        price = first_close - sign * body * r.uniform(-0.05, 0.3)
        for _ in range(3):
            small = size * r.uniform(0.02, 0.45)
            self.add(price, price - sign * small, size * r.uniform(0.0, 0.25), size * r.uniform(0.0, 0.25))
            price = self.last + sign * small * r.uniform(-0.3, 0.6)
        self.add(
            self.last + sign * size * r.uniform(-0.08, 0.3),
            first_close + sign * size * r.uniform(-0.25, 1.0),
            size * r.uniform(0.0, 0.2),
            size * r.uniform(0.0, 0.2),
        )

    def flat_run(self, count: int) -> None:
        for _ in range(count):
            self.add(self.last, self.last, 0.0, 0.0)


# Tie traps. Each builder adds uniform candles (exact averages: body, high-low range) and the pattern; ``tie``
# puts the measure named by the variant exactly on its threshold, otherwise one 1/64 step on the clear side.


def spinning_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(12, 0.25, 1.25)  # average body 0.25
    body, upper, lower = 0.125, 0.5, 0.5
    if variant == "body":
        body = 0.25 if tie else 0.25 - TICK
    elif variant == "upper":
        upper = 0.125 if tie else 0.125 + TICK
    else:
        lower = 0.125 if tie else 0.125 + TICK
    s.add(s.last, s.last + body, upper, lower)


def hanging_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(12, 0.25, 1.25)  # average body 0.25, 0.1 x range 0.125, 0.2 x range 0.25; last candle white
    high = s.last + 0.5
    body, upper, lower, bottom = 0.125, 0.0625, 0.5, high - 0.125
    if variant == "body":
        body = 0.25 if tie else 0.25 - TICK
    elif variant == "lower":
        lower = 0.125 if tie else 0.125 + TICK
    elif variant == "upper":
        upper = 0.125 if tie else 0.125 - TICK
    else:  # near: the body's bottom at the previous high - 0.2 x average range
        bottom = high - 0.25 if tie else high - 0.125
    s.add(bottom, bottom + body, upper, lower)


def inverted_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(12, 0.25, 1.25)  # the last candle is white, its body from s.last - 0.25 to s.last
    prior_bottom = s.last - 0.25
    body, upper, lower, top = 0.125, 0.5, 0.0625, prior_bottom - 0.125
    if variant == "body":
        body = 0.25 if tie else 0.25 - TICK
    elif variant == "upper":
        upper = 0.125 if tie else 0.125 + TICK
    elif variant == "lower":
        lower = 0.125 if tie else 0.125 - TICK
    else:  # gap: the body's top at the previous body's bottom
        top = prior_bottom if tie else prior_bottom - TICK
    s.add(top, top - body, upper, lower)


def piercing_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(13, 0.25, 1.25)  # average body 0.25
    first_open, first_body, first_lower = s.last, 1.5, 0.125
    if variant == "first":
        first_body = 0.25 if tie else 0.25 + TICK
    elif variant == "second":  # the second candle's average body is (9 x 16 + 26) / 10 = 17 steps
        first_body, first_lower = 26 * TICK, 0.0
    first_close = first_open - first_body
    first_low = first_close - first_lower
    s.add(first_open, first_close, 0.0625, first_lower)
    open_, close = first_low - 0.125, first_close + 1.0
    if variant == "first":
        close = first_open - TICK
    elif variant == "second":
        open_ = first_close - TICK
        close = open_ + (17 if tie else 18) * TICK
    elif variant == "open":
        open_ = first_low if tie else first_low - TICK
    elif variant == "close":
        close = first_open if tie else first_open - TICK
    elif variant == "mid":
        close = first_close + 0.75 if tie else first_close + 0.75 + TICK
    s.add(open_, close, 0.0625, 0.0625)


def dark_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(13, 0.25, 1.25)
    first_open, first_body, first_upper = s.last, 1.5, 0.125
    if variant == "first":
        first_body = 0.25 if tie else 0.25 + TICK
    first_close = first_open + first_body
    first_high = first_close + first_upper
    s.add(first_open, first_close, first_upper, 0.0625)
    open_, close = first_high + 0.125, first_close - 1.0
    if variant == "first":
        close = first_open + TICK
    elif variant == "open":
        open_ = first_high if tie else first_high + TICK
    elif variant == "close":
        close = first_open if tie else first_open + TICK
    elif variant == "mid":
        close = first_close - 0.75 if tie else first_close - 0.75 - TICK
    s.add(open_, close, 0.0625, 0.0625)


def soldiers_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(12, 0.125, 1.25)  # average body 0.125; ranges of 1.25 keep 0.1, 0.2 and 0.6 x range exact
    bodies = [0.75, 0.75, 0.75]
    third_upper = 0.0625
    if variant == "far":
        bodies[1:] = [1.0625, 0.3125 if tie else 0.3125 + TICK]  # third body = second - 0.6 x range
    elif variant == "body":
        bodies[2] = 0.25 if tie else 0.25 + TICK  # average body (8 x 0.125 + 0.75 + 0.75) / 10
    elif variant == "open":
        bodies[1] = 0.875
    elif variant == "upper":
        third_upper = 0.125 if tie else 0.125 - TICK
    first_open = s.last
    first_close = first_open + bodies[0]
    second_open = first_close - 0.25
    if variant == "open":
        second_open = first_open if tie else first_open + TICK
    second_close = second_open + bodies[1]
    third_open = second_close - 0.25
    if variant == "near":  # the tie passes: open <= previous close + 0.2 x range
        third_open = second_close + 0.25 if tie else second_close - 0.25
    elif variant in ("far", "body"):
        third_open = second_close - 0.125
    elif variant == "close":
        third_open = second_close - 0.5
    third_close = third_open + bodies[2]
    if variant == "close":
        third_close = second_close if tie else second_close + TICK
    s.add(first_open, first_close, 0.0625, 1.25 - bodies[0] - 0.0625)
    s.add(second_open, second_close, 0.0625, 1.25 - bodies[1] - 0.0625)
    s.add(third_open, third_close, third_upper, 0.4375)


def crows_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    s.uniform(12, 0.25, 1.25)  # 0.1 x range 0.125; every pattern candle keeps the range of 1.25
    base = s.last
    if variant == "doji" and tie:  # a white candle for TA-Lib: close >= open
        s.add(base, base, 0.625, 0.625)
    else:
        s.add(base, base + 0.5, 0.25, 0.5)
    white_high = s.candles[-1][1]
    bodies, lowers = [0.75, 0.75, 0.75], [0.0625, 0.0625, 0.0625]
    first_open = white_high - 0.25
    if variant == "high":  # the first crow closes at the white candle's high
        first_open = white_high + 0.75 if tie else white_high + 0.75 - TICK
    first_close = first_open - bodies[0]
    second_open = first_close + 0.25
    if variant == "top":
        bodies[1] = 1.0
        second_open = first_open if tie else first_open - TICK
    second_close = second_open - bodies[1]
    third_open = second_close + 0.25
    if variant == "bottom":
        third_open = second_close if tie else second_close + TICK
    third_close = third_open - bodies[2]
    if variant == "close":
        third_close = second_close if tie else second_close - TICK
        bodies[2] = third_open - third_close
    if variant == "lower":
        lowers[2] = 0.125 if tie else 0.125 - TICK
    for open_, close, body, lower in zip(
        (first_open, second_open, third_open),
        (first_close, second_close, third_close),
        bodies,
        lowers,
        strict=True,
    ):
        s.add(open_, close, 1.25 - body - lower, lower)


def methods_trap(s: Synthetic20, variant: str, tie: bool) -> None:
    sign = -1.0 if variant.startswith("fall ") else 1.0  # the falling form: "fall open", "fall close"
    variant = variant.removeprefix("fall ")
    s.uniform(14, 0.25, 1.25)  # average body 0.25
    first_open, first_body = s.last, 1.5
    if variant == "first":
        first_body = 0.25 if tie else 0.25 + TICK
    elif variant == "last":  # average body of the last candle: (6 x 0.25 + 1.5625 + 3 x 0.125) / 10 = 0.34375
        first_body = 1.5625
    first_close = first_open + sign * first_body
    s.add(first_open, first_close, 0.125, 0.125)
    first_high = s.candles[-1][1]
    small = [0.125, 0.125, 0.125]
    if variant == "small":  # the first small body = its average (9 x 0.25 + 1.5) / 10
        small[0] = 0.375 if tie else 0.375 - TICK
    opens, closes = [first_close], []
    if variant == "hold":  # the first small candle's body lies above the first candle's high
        opens[0] = first_high + 0.125 if tie else first_high + 0.125 - TICK
    for k in range(3):
        if k:
            opens.append(closes[-1])
        if variant == "falling" and k == 1:  # the second small close equals the first
            opens[1] = closes[0] + 0.0625
            closes.append(closes[0] if tie else closes[0] - TICK)
        else:
            closes.append(opens[k] - sign * small[k])
        s.add(opens[k], closes[k], 0.0625, 0.0625)
    last_open, last_close = closes[-1] + sign * 0.0625, first_close + sign * 0.5
    if variant == "open":
        last_open = closes[-1] if tie else closes[-1] + sign * TICK
    elif variant == "close":
        last_open = closes[-1] + sign * TICK
        last_close = first_close if tie else first_close + sign * TICK
    elif variant == "last":
        last_open = first_close - sign * (0.34375 - TICK)
        last_close = last_open + sign * (0.34375 if tie else 0.34375 + TICK)
    s.add(last_open, last_close, 0.0625, 0.0625)


TRAP_BUILDERS: dict[str, Callable[[Synthetic20, str, bool], None]] = {
    "spinning": spinning_trap,
    "hanging": hanging_trap,
    "inverted": inverted_trap,
    "piercing": piercing_trap,
    "dark": dark_trap,
    "soldiers": soldiers_trap,
    "crows": crows_trap,
    "methods": methods_trap,
}


def talib_on(candles: list[Candle], function: str) -> np.ndarray:
    columns = [np.asarray(values, dtype=np.float64) for values in zip(*candles, strict=True)]
    return getattr(talib, function)(*columns, **FUNCTIONS[function])


def check_tie_traps() -> dict[str, int]:
    """Every trap must give a TA-Lib hit on its clear side; returns TA-Lib's output for each tie."""
    verdicts: dict[str, int] = {}
    for family, variant in TIE_TRAPS:
        outputs = []
        for tie in (False, True):
            scratch = Synthetic20(0)
            TRAP_BUILDERS[family](scratch, variant, tie)
            outputs.append(int(talib_on(scratch.candles, TRAP_FUNCTION[family])[-1]))
        if outputs[0] == 0:
            raise SystemExit(f"tie trap {family} {variant}: no TA-Lib hit on the clear side")
        verdicts[f"{family} {variant}"] = outputs[1]
    return verdicts


# Multiply-add traps: prices on a grid of ``digits`` decimals where TA-Lib's separate multiply and add and a
# fused multiply-add decide differently.


def grid(n: int, digits: int) -> float:
    return n / 10**digits


def prefix_candles(s: Synthetic20, digits: int, ticks: list[int]) -> list[float]:
    """Five candles whose ranges are the given numbers of grid steps; returns their ranges as doubles."""
    base = round(s.last * 10**digits)
    ranges: list[float] = []
    for i, steps in enumerate(ticks):
        low = base - steps // 2 + (1 if i % 2 else -1) * s.rng.randint(0, steps // 4)
        high = low + steps
        open_, close = (
            (low + steps // 3, high - steps // 3) if i % 2 else (high - steps // 4, low + steps // 4)
        )
        s.candles.append((grid(open_, digits), grid(high, digits), grid(low, digits), grid(close, digits)))
        s.last = grid(close, digits)
        ranges.append(grid(high, digits) - grid(low, digits))
    return ranges


def split(total_steps: int, parts: int, rng: Any) -> list[int]:
    """``total_steps`` as ``parts`` positive numbers near the mean."""
    mean = total_steps // parts
    out = [mean + rng.randint(-mean // 4, mean // 4) for _ in range(parts - 1)]
    return [*out, total_steps - sum(out)]


def candle(open_: int, high: int, low: int, close: int, digits: int) -> Candle:
    """A candle from prices in grid steps."""
    return grid(open_, digits), grid(high, digits), grid(low, digits), grid(close, digits)


def fma_trap(s: Synthetic20, kind: str, digits: int) -> int:
    """Add a hanging man ("fma hanging") or three white soldiers ("fma near") whose comparison of a price
    with another price -/+ 0.2 x average range decides differently when fused; return the index of the
    completing candle. All other conditions hold clearly.

    Five candles near 127 set the average range: their ranges add up to 25 x ``unit`` grid steps in decimal
    terms and to a multiple of 2^-46 in binary, as for any prices from 64 to 256. The compared prices lie
    above 128, where a double's step is 2^-45: only there can that multiple / 25 fall next to a rounding
    midpoint, so that a fused multiply-add and a separate multiply and add round to different sides. (Below
    128, and for the soldiers' body - 0.6 x average range, the two always agree on such prices.) The binary
    sum is an odd multiple of 25 x 2^-46 only for some ``unit``: on 2 decimals ``unit`` mod 25 must be 8,
    11, 14 or 17, so ``unit`` spans more than 25 steps."""
    r = s.rng
    scale = 10**digits
    start = len(s.candles)
    size = round(1.27 * scale)  # 1% of the price, in grid steps
    for _ in range(200_000):
        del s.candles[start:]
        s.last = grid(round(r.uniform(126.8, 127.4) * scale), digits)
        unit = max(1, round(size * r.uniform(0.15, 0.35)))
        ranges = prefix_candles(s, digits, split(25 * unit, 5, r))
        q = total(ranges) / 5  # TA-Lib's average range: the five ranges add up exactly
        top = round(128.3 * scale) + r.randint(0, size)
        if kind == "fma hanging":
            prior_high = top + size
            s.candles.append(candle(top, prior_high, top - 2, prior_high - 1, digits))
            high = grid(prior_high, digits)
            separate, joined = high - 0.2 * q, fused(-0.2, q, high)
            target = min(separate, joined)  # the body's bottom; the test is >=
            bottom = round(target * scale)
            if separate == joined or grid(bottom, digits) != target:
                continue
            body = max(1, size // 20)
            s.candles.append(candle(bottom, bottom + body, bottom - size // 2, bottom + body, digits))
            s.last = grid(bottom + body, digits)
            return len(s.candles) - 1
        first_close = top + size
        close_value = grid(first_close, digits)
        separate, joined = close_value + 0.2 * q, fused(0.2, q, close_value)
        target = max(separate, joined)  # the second open; the test is <=
        second_open = round(target * scale)
        if separate == joined or grid(second_open, digits) != target:
            continue
        second_close = second_open + size
        third_open = second_close - size // 4
        third_close = third_open + 3 * size  # long enough to beat the average body of any 10 candles before
        for open_, close in ((top, first_close), (second_open, second_close), (third_open, third_close)):
            s.candles.append(candle(open_, close, open_ - size // 3, close, digits))  # no upper shadow
        s.last = grid(third_close, digits)
        return len(s.candles) - 1
    raise SystemExit(f"no {kind} trap found on {digits} decimals")


def synthetic_candles() -> tuple[list[Candle], dict[str, int], dict[str, int]]:
    series = Synthetic20(SEED)
    motifs: list[tuple[float, Callable[[], None]]] = [
        (1.0, series.hammer),
        (1.0, series.shooting_star),
        (1.0, lambda: series.engulfing(True)),
        (1.0, lambda: series.engulfing(False)),
        (1.0, lambda: series.star(True)),
        (1.0, lambda: series.star(False)),
        (2.0, series.hanging_man),
        (2.0, series.inverted_hammer),
        (3.0, lambda: series.piercing(True)),
        (3.0, lambda: series.piercing(False)),
        (3.0, series.soldiers),
        (3.0, series.crows),
        (3.0, lambda: series.methods(True)),
        (3.0, lambda: series.methods(False)),
    ]
    weights = [weight for weight, _ in motifs]
    pending = sorted(EVENTS)
    fma_digits = {1: 2, 2: 6}
    starts: dict[str, int] = {}
    while len(series.candles) < COUNT:
        if pending and len(series.candles) >= pending[0]:
            event = EVENTS[pending.pop(0)]
            start = len(series.candles)
            if event == "flat":
                series.flat_run(12)
                continue
            if event.startswith("tie "):
                family, variant = TIE_TRAPS[int(event.split()[1])]
                TRAP_BUILDERS[family](series, variant, True)
                name, index = f"{family} {variant}", len(series.candles) - 1
            else:
                index = fma_trap(series, event, fma_digits[start // SEGMENT])
                name = f"{event} {sum(1 for key in series.traps if key.startswith(event))}"
            series.traps[name], starts[name] = index, start
        elif series.rng.random() < 0.5:
            series.rng.choices([motif for _, motif in motifs], weights)[0]()
        else:
            series.random_candle()
    candles = [
        (on_grid(i, o), on_grid(i, h), on_grid(i, low), on_grid(i, c))
        for i, (o, h, low, c) in enumerate(series.candles[:COUNT])
    ]
    for name, index in series.traps.items():
        start = starts[name]
        if start // SEGMENT != index // SEGMENT or index >= COUNT:
            raise SystemExit(f"trap {name} ({start}-{index}) is not inside one segment")
        if [tuple(c) for c in series.candles[start : index + 1]] != candles[start : index + 1]:
            raise SystemExit(f"trap {name} ({start}-{index}) moved when rounded to its grid")
        if name.startswith("fma "):
            check_fma_trap(candles, name, index, fma_digits[index // SEGMENT])
    return candles, series.traps, check_tie_traps()


def check_fma_trap(candles: list[Candle], name: str, index: int, digits: int) -> None:
    """The compared price must decide the trap: one grid step to the clear side gives a TA-Lib hit, so the
    pattern's other conditions hold in the series (its averages include the candles before the trap)."""
    step = 10.0**-digits
    moved = list(candles[: index + 1])
    if name.startswith("fma hanging"):  # the body's bottom (the open) one step higher
        function, value, at = "CDLHANGINGMAN", -100, index
        open_, high, low, close = moved[at]
        moved[at] = (open_ + step, high, low, close)
    else:  # the second soldier's open one step lower
        function, value, at = "CDL3WHITESOLDIERS", 100, index - 1
        open_, high, low, close = moved[at]
        moved[at] = (open_ - step, high, low, close)
    if int(talib_on(moved, function)[index]) != value:
        raise SystemExit(f"{name} at {index}: no TA-Lib hit with the compared price on the clear side")


def talib_outputs(candles: list[Candle]) -> dict[str, Any]:
    columns = [np.asarray(values, dtype=np.float64) for values in zip(*candles, strict=True)]
    signals: dict[str, list[list[int]]] = {}
    counts: dict[str, dict[str, int]] = {}
    for function, parameters in FUNCTIONS.items():
        values = getattr(talib, function)(*columns, **parameters)
        pairs = [[int(index), int(values[index])] for index in np.flatnonzero(values)]
        signals[function] = pairs
        counts[function] = {str(value): n for value, n in sorted(Counter(v for _, v in pairs).items())}
    return {"counts": counts, "signals": signals}


def inputs_sha256(open_: list[float], high: list[float], low: list[float], close: list[float]) -> str:
    return hashlib.sha256(json.dumps([open_, high, low, close], separators=(",", ":")).encode()).hexdigest()


def fetch(symbol: str, month: str) -> tuple[list[list[str]], str]:
    file = f"{symbol}-{WINDOW_INTERVAL}-{month}.zip"
    url = f"{VISION}/{symbol}/{WINDOW_INTERVAL}/{file}"
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - a fixed https URL
        blob = response.read()
    with urllib.request.urlopen(url + ".CHECKSUM", timeout=60) as response:  # noqa: S310
        expected = response.read().decode().split()[0]
    actual = hashlib.sha256(blob).hexdigest()
    if actual != expected:
        raise SystemExit(f"{file}: SHA-256 {actual} differs from the published {expected}")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        text = archive.read(archive.namelist()[0]).decode()
    return [row for row in csv.reader(io.StringIO(text)) if row and row[0].isdigit()], actual


def binance_windows() -> tuple[list[dict[str, Any]], dict[str, str]]:
    files: dict[str, str] = {}
    hits: dict[tuple[str, int], list[tuple[str, int]]] = {}  # (function, value) -> [(symbol, index)]
    series: dict[str, tuple[list[int], list[Candle]]] = {}
    for symbol in WINDOW_SYMBOLS:
        rows: list[list[str]] = []
        for month in WINDOW_MONTHS:
            month_rows, digest = fetch(symbol, month)
            files[f"{symbol}-{WINDOW_INTERVAL}-{month}.zip"] = digest
            rows += month_rows
        # Spot files hold microseconds since 2025 and milliseconds before.
        times = [int(row[0]) // 1000 if int(row[0]) > 10**14 else int(row[0]) for row in rows]
        if any(b - a != WINDOW_INTERVAL_MS for a, b in pairwise(times)):
            raise SystemExit(f"{symbol}: candles are missing or out of order")
        candles = [(float(row[1]), float(row[2]), float(row[3]), float(row[4])) for row in rows]
        series[symbol] = (times, candles)
        for function, values in WINDOW_FORMS.items():
            output = talib_on(candles, function)
            for value in values:
                for index in np.flatnonzero(output == value):
                    if WINDOW_BEFORE <= index < len(candles) - WINDOW_AFTER:
                        hits.setdefault((function, value), []).append((symbol, int(index)))
    windows: list[dict[str, Any]] = []
    for (function, value), found in sorted(hits.items()):
        step = max(1, len(found) // WINDOWS_PER_FORM)
        for symbol, index in found[::step][:WINDOWS_PER_FORM]:
            times, candles = series[symbol]
            window = candles[index - WINDOW_BEFORE : index + WINDOW_AFTER + 1]
            if talib_on(window, function)[WINDOW_BEFORE] != value:
                print(f"skipped {symbol} {index}: the {function} hit is lost in its window")
                continue
            windows.append(
                {
                    "symbol": symbol,
                    "form": f"{function} {value}",
                    "first_open_time": times[index - WINDOW_BEFORE],
                    "open": [c[0] for c in window],
                    "high": [c[1] for c in window],
                    "low": [c[2] for c in window],
                    "close": [c[3] for c in window],
                    **talib_outputs(window),
                }
            )
    counts = Counter(window["form"] for window in windows)
    print(
        f"windows: {len(windows)} {dict(counts)}; hits found {[(k, len(v)) for k, v in sorted(hits.items())]}"
    )
    return windows, files


def dataset(name: str, source: str, candles: list[Candle], interval_ms: int, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "source": source,
        "first_open_time": 0,
        "interval_ms": interval_ms,
        "open": [c[0] for c in candles],
        "high": [c[1] for c in candles],
        "low": [c[2] for c in candles],
        "close": [c[3] for c in candles],
        **extra,
        **talib_outputs(candles),
    }


def main() -> None:
    candles, traps, verdicts = synthetic_candles()
    datasets = [
        dataset(
            "synthetic20",
            f"Synthetic20 in make_talib_patterns20_reference.py, seed {SEED}",
            candles,
            SYNTHETIC_INTERVAL_MS,
            traps=traps,
            tie_verdicts=verdicts,
        )
    ]
    reference = json.loads(PATTERNS_REFERENCE.read_text(encoding="utf-8"))
    for source in reference["datasets"]:
        reused = list(zip(source["open"], source["high"], source["low"], source["close"], strict=True))
        datasets.append(
            {
                "name": source["name"],
                "inputs": PATTERNS_REFERENCE.name,
                "inputs_sha256": inputs_sha256(
                    source["open"], source["high"], source["low"], source["close"]
                ),
                **talib_outputs(reused),
            }
        )
    windows, files = binance_windows()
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
        "windows_source": {
            "url": f"{VISION}/<symbol>/{WINDOW_INTERVAL}/<symbol>-{WINDOW_INTERVAL}-<month>.zip",
            "recorded": datetime.now(UTC).date().isoformat(),  # the day the files were downloaded
            "files": files,
            "interval_ms": WINDOW_INTERVAL_MS,
            "hit_index": WINDOW_BEFORE,
        },
        "windows": windows,
    }
    OUTPUT.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    for item in datasets:
        counts = {function: sum(n.values()) for function, n in item["counts"].items()}
        print(f"{item['name']}: {counts}")
    print(f"tie verdicts: {verdicts}")
    size = OUTPUT.stat().st_size
    print(f"wrote {OUTPUT} ({size:,} bytes), TA-Lib {talib.__version__}, numpy {np.__version__}")


if __name__ == "__main__":
    main()

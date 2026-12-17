"""Regenerate talib_reference_adx.json for tests/unit/test_ta_indicators_ext.py (not run by the test suite).

It needs TA-Lib 0.8.4, which is only a test oracle, so install it in a throwaway virtual environment:

    python -m venv <tmp>/talib-venv
    <tmp>/talib-venv/Scripts/python -m pip install TA-Lib==0.8.4   (bin/python on Linux)
    <tmp>/talib-venv/Scripts/python backend/tests/unit/data/make_talib_reference_adx.py

ADX, PLUS_DI and MINUS_DI (period 14) run on:

- three synthetic series from fixed seeds: "synthetic" (prices near 100: flat candles from the start, so the
  true-range sum is exactly 0 for the first DX values, opening gaps, inside candles where both moves are
  negative, candles whose up and down moves are exactly equal, and a flat stretch later on), "tiny" (prices
  near 3e-8, where the true-range sum stays below TA-Lib's old fixed 1e-8 band, issue #253) and "subnormal"
  (prices near 1e-300 followed by 260 flat candles, so the true-range sum decays below the smallest normal
  double, issue #633);
- two Binance sets already in talib_patterns_reference.json ("ETHUSDT 1h" and "XRPUSDT 1h", November 2026,
  data.binance.vision, SHA-256 in that file): only TA-Lib's output is stored here, with the SHA-256 of the
  candles it was computed from ("inputs_sha256", over json.dumps([open, high, low, close]) without spaces).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from pathlib import Path
from typing import Any

import numpy as np
import talib
from talib import abstract

HERE = Path(__file__).parent
OUTPUT = HERE / "talib_reference_adx.json"
PATTERNS_REFERENCE = HERE / "talib_patterns_reference.json"
PERIOD = 14
REUSED = ("ETHUSDT 1h", "XRPUSDT 1h")
Series = dict[str, list[float]]


def as_list(values: np.ndarray) -> list[float | None]:
    return [None if math.isnan(v) else float(v) for v in values.tolist()]


def inputs_sha256(open_: list[float], high: list[float], low: list[float], close: list[float]) -> str:
    return hashlib.sha256(json.dumps([open_, high, low, close], separators=(",", ":")).encode()).hexdigest()


def walk(rng: random.Random, count: int, price: float, series: Series | None = None) -> Series:
    """A random walk on a grid of price / 1e4 with special candles every 17: an opening gap of 3-5%, a candle
    inside the previous one (both moves negative), and one reaching as far above the previous high as below
    the previous low (equal moves, both directional movements 0)."""
    out: Series = series if series is not None else {"open": [], "high": [], "low": [], "close": []}
    tick = price / 1e4
    close = out["close"][-1] if out["close"] else price
    for i in range(count):
        kind = i % 17
        prev_high = out["high"][-1] if out["high"] else close
        prev_low = out["low"][-1] if out["low"] else close
        if kind == 13 and out["high"]:
            reach = prev_high - prev_low
            row = [prev_low, prev_high + reach, prev_low - reach, prev_high]
        else:
            gap = rng.choice((-1, 1)) * rng.uniform(0.03, 0.05) if kind == 5 else rng.gauss(0.0, 0.002)
            open_ = close * math.exp(gap)
            close = open_ * math.exp(rng.gauss(0.0, 0.015))
            high = max(open_, close) * math.exp(abs(rng.gauss(0.0, 0.006)))
            low = min(open_, close) * math.exp(-abs(rng.gauss(0.0, 0.006)))
            if kind == 9 and out["high"]:
                high = prev_high - (prev_high - prev_low) * 0.2
                low = prev_low + (prev_high - prev_low) * 0.2
                open_ = close = (high + low) / 2
            row = [round(value / tick) * tick for value in (open_, high, low, close)]
            row[1], row[2] = max(row), min(row)
        for key, value in zip(("open", "high", "low", "close"), row, strict=True):
            out[key].append(value)
        close = out["close"][-1]
    return out


def flat(series: Series, count: int) -> None:
    last = series["close"][-1]
    for key in series:
        series[key].extend([last] * count)


def synthetic() -> Series:
    rng = random.Random(20261215)
    series: Series = {key: [100.0] * 35 for key in ("open", "high", "low", "close")}
    walk(rng, 300, 100.0, series)
    flat(series, 24)
    walk(rng, 265, 100.0, series)
    return series


def scaled(seed: int, price: float, count: int, flat_count: int) -> Series:
    series = walk(random.Random(seed), count, price)
    if flat_count:
        flat(series, flat_count)
    return series


def outputs(series: Series) -> dict[str, list[float | None]]:
    high, low, close = (np.asarray(series[key], dtype=np.float64) for key in ("high", "low", "close"))
    return {
        "adx": as_list(talib.ADX(high, low, close, timeperiod=PERIOD)),
        "plus_di": as_list(talib.PLUS_DI(high, low, close, timeperiod=PERIOD)),
        "minus_di": as_list(talib.MINUS_DI(high, low, close, timeperiod=PERIOD)),
    }


def equal_moves(series: Series) -> int:
    """Candles whose move above the previous high equals the move below the previous low (both > 0)."""
    high, low = series["high"], series["low"]
    return sum(1 for i in range(1, len(high)) if high[i] - high[i - 1] == low[i - 1] - low[i] > 0)


def main() -> None:
    datasets: list[dict[str, Any]] = []
    for name, series in (
        ("synthetic", synthetic()),
        ("tiny", scaled(20261216, 3e-8, 300, 0)),
        ("subnormal", scaled(20261217, 1e-300, 40, 260)),
    ):
        print(f"{name}: {equal_moves(series)} candles with equal moves")
        datasets.append({"name": name, **series, **outputs(series)})
    reference = json.loads(PATTERNS_REFERENCE.read_text(encoding="utf-8"))
    by_name = {dataset["name"]: dataset for dataset in reference["datasets"]}
    for name in REUSED:
        source = by_name[name]
        series = {key: source[key] for key in ("open", "high", "low", "close")}
        datasets.append(
            {
                "name": name,
                "inputs": PATTERNS_REFERENCE.name,
                "inputs_sha256": inputs_sha256(*series.values()),
                **outputs(series),
            }
        )
    payload = {
        "talib": talib.__version__,
        "talib_c": talib.__ta_version__.decode(),
        "numpy": np.__version__,
        "period": PERIOD,
        "lookback": {
            function: abstract.Function(function, timeperiod=PERIOD).lookback
            for function in ("ADX", "PLUS_DI", "MINUS_DI")
        },
        "datasets": datasets,
    }
    OUTPUT.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    for dataset in datasets:
        first = next(i for i, v in enumerate(dataset["adx"]) if v is not None)
        print(f"{dataset['name']}: {len(dataset['adx'])} candles, first ADX at {first}")
    print(f"wrote {OUTPUT.name} ({OUTPUT.stat().st_size:,} bytes): TA-Lib {talib.__version__}")


if __name__ == "__main__":
    main()

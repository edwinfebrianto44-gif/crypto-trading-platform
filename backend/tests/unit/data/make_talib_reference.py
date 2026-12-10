"""Regenerate talib_reference.json for tests/unit/test_ta_indicators.py (not run by the test suite).

    docker run --rm -v "$PWD/backend/tests/unit/data:/data" -w /data python:3.12.16-slim-bookworm \
      sh -c "pip install -q numpy==2.5.5 TA-Lib==0.8.4 && python make_talib_reference.py"

The input is a synthetic random walk with a fixed seed, so the fixture holds no third-party market data.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

import numpy as np
import talib

SEED = 20261210
COUNT = 400


def closes() -> list[float]:
    rng = random.Random(SEED)
    price = 100.0
    values: list[float] = []
    for i in range(COUNT):
        # Two unchanged closes in a row exercise a zero change inside the series.
        if i not in (200, 201):
            price *= math.exp(rng.gauss(0.0, 0.02))
        values.append(round(price, 6))
    return values


def as_list(values: np.ndarray) -> list[float | None]:
    return [None if math.isnan(v) else float(v) for v in values.tolist()]


def main() -> None:
    series = closes()
    array = np.asarray(series, dtype=float)
    payload = {
        "talib": talib.__version__,
        "numpy": np.__version__,
        "seed": SEED,
        "close": series,
        "rsi14": as_list(talib.RSI(array, timeperiod=14)),
        "ema20": as_list(talib.EMA(array, timeperiod=20)),
        "ema50": as_list(talib.EMA(array, timeperiod=50)),
    }
    Path("talib_reference.json").write_text(json.dumps(payload) + "\n", encoding="utf-8")
    print(f"wrote talib_reference.json: TA-Lib {talib.__version__}, numpy {np.__version__}, {COUNT} closes")


if __name__ == "__main__":
    main()

"""Regenerate talib_reference_ohlc.json for tests/unit/test_ta_indicators_more.py (not run by the test suite).

It needs TA-Lib 0.8.4, which is only a test oracle, so install it in a throwaway virtual environment:

    python -m venv <tmp>/talib-venv
    <tmp>/talib-venv/Scripts/python -m pip install numpy==2.5.5 TA-Lib==0.8.4   (bin/python on Linux)
    <tmp>/talib-venv/Scripts/python backend/tests/unit/data/make_talib_reference_ohlc.py

The JSON is written next to this script. The input is 400 synthetic candles from a fixed seed, so the fixture
holds no third-party market data. Besides the random walk it has opening gaps, where the true range comes from
the previous close, and a flat stretch with open = high = low = close (zero true range and Bollinger width).
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

import numpy as np
import talib

SEED = 20261211
COUNT = 400
GAPS = {57: 0.045, 131: -0.05, 214: 0.035, 342: -0.04}  # log distance of the open from the previous close
FLAT = range(280, 304)  # a market without trades: every price equals the previous close


def candles() -> dict[str, list[float]]:
    rng = random.Random(SEED)
    series: dict[str, list[float]] = {"open": [], "high": [], "low": [], "close": []}
    close = 100.0
    for i in range(COUNT):
        if i in FLAT:
            open_ = high = low = close
        else:
            gap = GAPS[i] if i in GAPS else rng.gauss(0.0, 0.003)
            open_ = close * math.exp(gap)
            close = open_ * math.exp(rng.gauss(0.0, 0.02))
            high = max(open_, close) * math.exp(abs(rng.gauss(0.0, 0.008)))
            low = min(open_, close) * math.exp(-abs(rng.gauss(0.0, 0.008)))
        # Rounding is monotonic, so high >= max(open, close) and low <= min(open, close) still hold.
        for key, value in (("open", open_), ("high", high), ("low", low), ("close", close)):
            series[key].append(round(value, 6))
        close = series["close"][-1]
    return series


def as_list(values: np.ndarray) -> list[float | None]:
    return [None if math.isnan(v) else float(v) for v in values.tolist()]


def main() -> None:
    data = candles()
    high, low, close = (np.asarray(data[key], dtype=float) for key in ("high", "low", "close"))
    macd, signal, hist = talib.MACD(close, fastperiod=12, slowperiod=26, signalperiod=9)
    upper, middle, lower = talib.BBANDS(
        close, timeperiod=20, nbdevup=2.0, nbdevdn=2.0, matype=talib.MA_Type.SMA
    )
    payload = {
        "talib": talib.__version__,
        "numpy": np.__version__,
        "seed": SEED,
        **data,
        "sma20": as_list(talib.SMA(close, timeperiod=20)),
        "sma50": as_list(talib.SMA(close, timeperiod=50)),
        "sma200": as_list(talib.SMA(close, timeperiod=200)),
        "ema200": as_list(talib.EMA(close, timeperiod=200)),
        "macd": as_list(macd),
        "macd_signal": as_list(signal),
        "macd_hist": as_list(hist),
        "bb_upper": as_list(upper),
        "bb_middle": as_list(middle),
        "bb_lower": as_list(lower),
        "trange": as_list(talib.TRANGE(high, low, close)),
        "atr14": as_list(talib.ATR(high, low, close, timeperiod=14)),
    }
    target = Path(__file__).with_name("talib_reference_ohlc.json")
    target.write_text(json.dumps(payload) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {target.name}: TA-Lib {talib.__version__}, numpy {np.__version__}, {COUNT} candles")


if __name__ == "__main__":
    main()

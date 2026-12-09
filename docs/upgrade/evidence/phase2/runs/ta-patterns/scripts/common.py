"""Shared helpers: load Binance kline CSVs (microsecond or millisecond timestamps)."""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "outputs"


def load(*names: str) -> dict[str, np.ndarray]:
    rows: list[list[float]] = []
    for name in names:
        with (DATA / f"{name}.csv").open(newline="") as f:
            for r in csv.reader(f):
                if not r or not r[0].isdigit():
                    continue  # header line, if any
                rows.append([float(x) for x in r[:6]])
    a = np.array(rows, dtype=np.float64)
    t = a[:, 0]
    t = np.where(t > 1e14, t / 1000.0, t)  # microseconds (spot data since 2025) -> milliseconds
    order = np.argsort(t)
    a, t = a[order], t[order]
    return {"time": t, "open": a[:, 1], "high": a[:, 2], "low": a[:, 3], "close": a[:, 4], "volume": a[:, 5]}


INDICATORS = ["RSI14", "MACD", "MACDs", "MACDh", "EMA20", "EMA50", "EMA200", "ATR14", "BBU", "BBM", "BBL"]

"""Benchmark: all indicators (RSI14, MACD 12/26/9, EMA20/50/200, ATR14, BB20/2) + candlestick patterns for
10 symbols x 4 timeframes x 500 candles (40 series from real Binance data windows).

Usage: python bench.py IMPL [REPEATS]
IMPL: baseline | numpy | talib | ptc | purepy | talipp | hexital | pandas_ta
Prints one JSON line: import time, RSS after import, median time per full pass (40 series), per series, peak RSS.
Run each IMPL in a fresh process (run_bench.py does that)."""
from __future__ import annotations

import json
import os
import statistics
import sys
import time

T0 = time.perf_counter()
IMPL = sys.argv[1]
REPEATS = int(sys.argv[2]) if len(sys.argv) > 2 else 5
N = 500


def rss_mb() -> tuple[float, float]:
    """(current, peak) resident memory in MB."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        h = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        return pmc.WorkingSetSize / 2**20, pmc.PeakWorkingSetSize / 2**20
    cur = peak = 0.0
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                cur = int(line.split()[1]) / 1024
            elif line.startswith("VmHWM:"):
                peak = int(line.split()[1]) / 1024
    return cur, peak


def load_series():
    """40 windows of 500 bars as plain Python lists of floats (what the service would read from the DB)."""
    import csv
    from pathlib import Path

    data = Path(__file__).resolve().parent.parent / "data"

    def read(name):
        rows = []
        with (data / f"{name}.csv").open() as f:
            for r in csv.reader(f):
                if r and r[0].isdigit():
                    rows.append([float(x) for x in r[1:6]])
        return rows

    plan = {
        "1h": [("BTCUSDT-1h-2026-10", 0), ("BTCUSDT-1h-2026-10", 240), ("BTCUSDT-1h-2026-11", 0), ("BTCUSDT-1h-2026-11", 220),
               ("ETHUSDT-1h-2026-11", 0), ("ETHUSDT-1h-2026-11", 220), ("SOLUSDT-1h-2026-11", 0), ("SOLUSDT-1h-2026-11", 220),
               ("BNBUSDT-1h-2026-11", 0), ("XRPUSDT-1h-2026-11", 0)],
        "15m": [("BTCUSDT-15m-2026-11", k * 230) for k in range(10)],
        "5m": [("BTCUSDT-5m-2026-11", k * 800) for k in range(10)],
        "1m": [("BTCUSDT-1m-2026-11", k * 4000) for k in range(10)],
    }
    cache = {}
    series = []
    for tf, items in plan.items():
        for name, off in items:
            if name not in cache:
                cache[name] = read(name)
            rows = cache[name][off : off + N]
            assert len(rows) == N, (name, off, len(rows))
            o, h, l, c, v = (list(x) for x in zip(*rows))
            series.append({"open": o, "high": h, "low": l, "close": c, "volume": v})
    return series


SERIES = load_series()
T_LOAD = time.perf_counter()

# ------------------------------------------------------------------ implementations
if IMPL == "baseline":
    def run(s):
        return None

elif IMPL == "numpy":
    import numpy as np

    import own_ind as oi
    import own_patterns as op

    def run(s):
        o, h, l, c = (np.asarray(s[k], dtype=np.float64) for k in ("open", "high", "low", "close"))
        out = {"rsi": oi.rsi(c), "macd": oi.macd(c), "bb": oi.bollinger(c), "atr": oi.atr(h, l, c)}
        for n in (20, 50, 200):
            out[n] = oi.ema(c, n)
        out["patterns"] = op.all_patterns(o, h, l, c, atr=out["atr"])
        return out

elif IMPL == "talib":
    import numpy as np
    import talib

    import own_patterns as op

    CDL = [("CDLENGULFING", {}), ("CDLHAMMER", {}), ("CDLINVERTEDHAMMER", {}), ("CDLMORNINGSTAR", {"penetration": 0.3}),
           ("CDLPIERCING", {}), ("CDL3WHITESOLDIERS", {}), ("CDLSHOOTINGSTAR", {}), ("CDLHANGINGMAN", {}),
           ("CDLEVENINGSTAR", {"penetration": 0.3}), ("CDLDARKCLOUDCOVER", {"penetration": 0.5}), ("CDL3BLACKCROWS", {}),
           ("CDLDOJI", {}), ("CDLSPINNINGTOP", {}), ("CDLRISEFALL3METHODS", {})]
    FN = [(getattr(talib, n), kw) for n, kw in CDL]

    def run(s):
        o, h, l, c = (np.asarray(s[k], dtype=np.float64) for k in ("open", "high", "low", "close"))
        out = {"rsi": talib.RSI(c, 14), "macd": talib.MACD(c, 12, 26, 9), "bb": talib.BBANDS(c, 20, 2.0, 2.0, 0),
               "atr": talib.ATR(h, l, c, 14)}
        for n in (20, 50, 200):
            out[n] = talib.EMA(c, n)
        out["cdl"] = [f(o, h, l, c, **kw) for f, kw in FN]
        k = op.Candles(o, h, l, c)  # patterns TA-Lib lacks
        out["own"] = (op.inside_bar(k), op.outside_bar(k), op.tweezers(k, op.shift(out["atr"])))
        return out

elif IMPL == "ptc":
    import pandas as pd
    import pandas_ta_classic as ptc

    NAMES = ["engulfing", "hammer", "invertedhammer", "morningstar", "piercing", "3whitesoldiers", "shootingstar",
             "hangingman", "eveningstar", "darkcloudcover", "3blackcrows", "doji", "spinningtop", "risefall3methods"]

    def run(s):
        df = pd.DataFrame(s)
        c = df["close"]
        out = {"rsi": ptc.rsi(c, 14), "macd": ptc.macd(c, 12, 26, 9), "bb": ptc.bbands(c, 20, 2),
               "atr": ptc.atr(df["high"], df["low"], c, 14)}
        for n in (20, 50, 200):
            out[n] = ptc.ema(c, n)
        out["cdl"] = ptc.cdl_pattern(df["open"], df["high"], df["low"], c, name=NAMES)
        out["inside"] = ptc.cdl_inside(df["open"], df["high"], df["low"], c)
        return out

elif IMPL == "pandas_ta":
    import pandas as pd
    import pandas_ta as pta

    def run(s):
        df = pd.DataFrame(s)
        c = df["close"]
        out = {"rsi": pta.rsi(c, 14, talib=False), "macd": pta.macd(c, 12, 26, 9, talib=False),
               "bb": pta.bbands(c, 20, talib=False), "atr": pta.atr(df["high"], df["low"], c, 14, talib=False)}
        for n in (20, 50, 200):
            out[n] = pta.ema(c, n, talib=False)
        return out

elif IMPL == "purepy":
    import own_ind as oi

    def run(s):
        o, h, l, c = s["open"], s["high"], s["low"], s["close"]
        out = {"rsi": oi.py_rsi(c), "macd": oi.py_macd(c), "bb": oi.py_bollinger(c), "atr": oi.py_atr(h, l, c)}
        for n in (20, 50, 200):
            out[n] = oi.py_ema(c, n)
        return out

elif IMPL == "talipp":
    from talipp.indicators import ATR, BB, EMA, MACD, RSI
    from talipp.ohlcv import OHLCV

    def build(s, upto=N):
        c = s["close"][:upto]
        bars = [OHLCV(o, h, l, cl, v) for o, h, l, cl, v in zip(s["open"], s["high"], s["low"], s["close"], s["volume"])][:upto]
        return [RSI(14, input_values=c), MACD(12, 26, 9, input_values=c), BB(20, 2, input_values=c),
                ATR(14, input_values=bars), EMA(20, input_values=c), EMA(50, input_values=c), EMA(200, input_values=c)], bars

    def run(s):
        return build(s)

elif IMPL == "hexital":
    from hexital import ATR, BBANDS, EMA, MACD, RSI, Candle, Hexital

    def run(s):
        candles = [Candle(o, h, l, c, int(v)) for o, h, l, c, v in zip(s["open"], s["high"], s["low"], s["close"], s["volume"])]
        hx = Hexital("bench", candles, [RSI(period=14), MACD(), BBANDS(period=20), ATR(period=14),
                                         EMA(period=20), EMA(period=50), EMA(period=200)])
        hx.calculate()
        return hx

else:
    raise SystemExit(f"unknown impl {IMPL}")

T_IMPORT = time.perf_counter()
RSS_IMPORT = rss_mb()[0]

series = SERIES if IMPL != "hexital" else SERIES[:8]  # hexital is slow: 8 series, scaled x5 below
scale = len(SERIES) / len(series)
first = time.perf_counter()
for s in series:
    run(s)
t_first = (time.perf_counter() - first) * scale
times = []
for _ in range(REPEATS):
    t = time.perf_counter()
    for s in series:
        run(s)
    times.append((time.perf_counter() - t) * scale)
med = statistics.median(times)
extra = {}
if IMPL == "talipp":  # incremental: add one new candle to every series' indicators
    objs = [build(s, upto=N - 1) for s in SERIES]
    t = time.perf_counter()
    for (inds, _), s in zip(objs, SERIES):
        c = s["close"][-1]
        bar = OHLCV(s["open"][-1], s["high"][-1], s["low"][-1], c, s["volume"][-1])
        for ind in inds:
            ind.add(bar if isinstance(ind, ATR) else c)
    extra["incremental_add_1_candle_all_40_ms"] = round((time.perf_counter() - t) * 1000, 3)
cur, peak = rss_mb()
print(json.dumps({"impl": IMPL, "platform": sys.platform, "python": sys.version.split()[0],
                  "import_s": round(T_IMPORT - T_LOAD, 3), "rss_after_import_mb": round(RSS_IMPORT, 1),
                  "first_pass_ms": round(t_first * 1000, 1), "median_pass_ms": round(med * 1000, 2),
                  "per_series_ms": round(med * 1000 / len(SERIES), 3), "repeats": REPEATS,
                  "rss_end_mb": round(cur, 1), "rss_peak_mb": round(peak, 1), "series": len(SERIES), "bars": N,
                  "measured_series": len(series), **extra}))

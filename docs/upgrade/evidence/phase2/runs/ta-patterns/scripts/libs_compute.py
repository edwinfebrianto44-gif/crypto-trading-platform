"""Compute RSI14, MACD(12,26,9), EMA20/50/200, ATR14, BB(20,2) with each library.
Every function returns {indicator: float64 array of input length, NaN in warm-up}."""
from __future__ import annotations

import numpy as np


def _arr(x) -> np.ndarray:
    return np.array([np.nan if v is None else float(v) for v in x], dtype=np.float64)


def _pick(df, prefix: str) -> np.ndarray:
    cols = [c for c in df.columns if str(c).startswith(prefix)]
    if not cols:
        raise KeyError(f"no column {prefix}* in {list(df.columns)}")
    return df[cols[0]].to_numpy(dtype=np.float64)


def compute_talib(d):
    import talib

    c, h, l = d["close"], d["high"], d["low"]
    m, s, hh = talib.MACD(c, 12, 26, 9)
    u, mid, lo = talib.BBANDS(c, 20, 2.0, 2.0, 0)
    out = {"RSI14": talib.RSI(c, 14), "MACD": m, "MACDs": s, "MACDh": hh, "ATR14": talib.ATR(h, l, c, 14),
           "BBU": u, "BBM": mid, "BBL": lo}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = talib.EMA(c, n)
    return out


def compute_own_numpy(d):
    import own_ind as oi

    c, h, l = d["close"], d["high"], d["low"]
    m, s, hh = oi.macd(c, 12, 26, 9, talib_compat=True)
    u, mid, lo = oi.bollinger(c, 20, 2.0)
    out = {"RSI14": oi.rsi(c, 14), "MACD": m, "MACDs": s, "MACDh": hh, "ATR14": oi.atr(h, l, c, 14),
           "BBU": u, "BBM": mid, "BBL": lo}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = oi.ema(c, n)
    return out


def compute_own_numpy_textbook_macd(d):
    import own_ind as oi

    m, s, hh = oi.macd(d["close"], 12, 26, 9, talib_compat=False)
    return {"MACD": m, "MACDs": s, "MACDh": hh}


def compute_own_purepy(d):
    import own_ind as oi

    c, h, l = list(map(float, d["close"])), list(map(float, d["high"])), list(map(float, d["low"]))
    line, sig = oi.py_macd(c, 12, 26, 9)
    u, mid, lo = oi.py_bollinger(c, 20, 2.0)
    m, s = _arr(line), _arr(sig)
    m = np.where(np.isnan(s), np.nan, m)
    out = {"RSI14": _arr(oi.py_rsi(c, 14)), "MACD": m, "MACDs": s, "MACDh": m - s,
           "ATR14": _arr(oi.py_atr(h, l, c, 14)), "BBU": _arr(u), "BBM": _arr(mid), "BBL": _arr(lo)}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = _arr(oi.py_ema(c, n))
    return out


def _df(d):
    import pandas as pd

    return pd.DataFrame({k: d[k] for k in ("open", "high", "low", "close", "volume")})


def compute_pandas_ta_like(mod, d):
    """pandas-ta and pandas-ta-classic share the API. talib=False forces the native code path."""
    df = _df(d)
    s = df["close"]
    mc = mod.macd(s, fast=12, slow=26, signal=9, talib=False)
    bb = mod.bbands(s, length=20, std=2, talib=False)
    out = {"RSI14": mod.rsi(s, length=14, talib=False).to_numpy(dtype=np.float64),
           "MACD": _pick(mc, "MACD_"), "MACDs": _pick(mc, "MACDs_"), "MACDh": _pick(mc, "MACDh_"),
           "ATR14": mod.atr(df["high"], df["low"], s, length=14, talib=False).to_numpy(dtype=np.float64),
           "BBU": _pick(bb, "BBU_"), "BBM": _pick(bb, "BBM_"), "BBL": _pick(bb, "BBL_")}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = mod.ema(s, length=n, talib=False).to_numpy(dtype=np.float64)
    return out


def compute_pandas_ta_classic(d):
    import pandas_ta_classic as ptc

    return compute_pandas_ta_like(ptc, d)


def compute_ta(d):
    from ta.momentum import RSIIndicator
    from ta.trend import MACD, EMAIndicator
    from ta.volatility import AverageTrueRange, BollingerBands

    df = _df(d)
    c = df["close"]
    m = MACD(c, window_slow=26, window_fast=12, window_sign=9)
    bb = BollingerBands(c, window=20, window_dev=2)
    atr = AverageTrueRange(df["high"], df["low"], c, window=14).average_true_range().to_numpy(dtype=np.float64)
    atr = np.where(atr == 0, np.nan, atr)  # ta fills warm-up with 0.0
    out = {"RSI14": RSIIndicator(c, window=14).rsi().to_numpy(dtype=np.float64),
           "MACD": m.macd().to_numpy(dtype=np.float64), "MACDs": m.macd_signal().to_numpy(dtype=np.float64),
           "MACDh": m.macd_diff().to_numpy(dtype=np.float64), "ATR14": atr,
           "BBU": bb.bollinger_hband().to_numpy(dtype=np.float64), "BBM": bb.bollinger_mavg().to_numpy(dtype=np.float64),
           "BBL": bb.bollinger_lband().to_numpy(dtype=np.float64)}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = EMAIndicator(c, window=n).ema_indicator().to_numpy(dtype=np.float64)
    return out


def compute_talipp(d):
    from talipp.indicators import ATR, BB, EMA, MACD, RSI
    from talipp.ohlcv import OHLCV

    c = [float(x) for x in d["close"]]
    bars = [OHLCV(float(o), float(h), float(l), float(cl), float(v))
            for o, h, l, cl, v in zip(d["open"], d["high"], d["low"], d["close"], d["volume"])]
    macd = list(MACD(12, 26, 9, input_values=c))
    bb = list(BB(20, 2, input_values=c))
    out = {"RSI14": _arr(RSI(14, input_values=c)),
           "MACD": _arr([None if v is None or v.signal is None else v.macd for v in macd]),
           "MACDs": _arr([None if v is None else v.signal for v in macd]),
           "MACDh": _arr([None if v is None else v.histogram for v in macd]),
           "ATR14": _arr(ATR(14, input_values=bars)),
           "BBU": _arr([None if v is None else v.ub for v in bb]), "BBM": _arr([None if v is None else v.cb for v in bb]),
           "BBL": _arr([None if v is None else v.lb for v in bb])}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = _arr(EMA(n, input_values=c))
    for k, v in out.items():
        assert len(v) == len(c), (k, len(v), len(c))
    return out


def compute_hexital(d):
    from hexital import ATR, BBANDS, EMA, MACD, RSI, Candle

    def candles():
        return [Candle(float(o), float(h), float(l), float(c), int(v))
                for o, h, l, c, v in zip(d["open"], d["high"], d["low"], d["close"], d["volume"])]

    def run(ind):
        ind.calculate()
        return ind.series()

    out = {"RSI14": _arr(run(RSI(candles=candles(), period=14, rounding=None))),
           "ATR14": _arr(run(ATR(candles=candles(), period=14, rounding=None)))}
    for n in (20, 50, 200):
        out[f"EMA{n}"] = _arr(run(EMA(candles=candles(), period=n, rounding=None)))
    macd = run(MACD(candles=candles(), rounding=None))
    bb = run(BBANDS(candles=candles(), period=20, std=2.0, rounding=None))

    def field(seq, *names):
        res = []
        for v in seq:
            if not isinstance(v, dict):
                res.append(None)
                continue
            key = next((k for k in v if k in names or any(k.lower() == n.lower() for n in names)), None)
            res.append(None if key is None else v[key])
        return _arr(res)

    out["MACD"] = field(macd, "MACD", "macd")
    out["MACDs"] = field(macd, "signal", "MACDs", "Signal")
    out["MACDh"] = field(macd, "histogram", "MACDh", "Histogram")
    out["BBU"] = field(bb, "BBU", "upper")
    out["BBM"] = field(bb, "BBM", "middle", "basis")
    out["BBL"] = field(bb, "BBL", "lower")
    out["_raw_macd_example"] = macd[-1]
    out["_raw_bb_example"] = bb[-1]
    return out


def compute_finta(d):
    from finta import TA

    df = _df(d)
    m = TA.MACD(df, period_fast=12, period_slow=26, signal=9)
    bb = TA.BBANDS(df, period=20, std_multiplier=2)
    out = {"RSI14": TA.RSI(df, period=14).to_numpy(dtype=np.float64),
           "MACD": m["MACD"].to_numpy(dtype=np.float64), "MACDs": m["SIGNAL"].to_numpy(dtype=np.float64),
           "ATR14": TA.ATR(df, period=14).to_numpy(dtype=np.float64),
           "BBU": bb["BB_UPPER"].to_numpy(dtype=np.float64), "BBM": bb["BB_MIDDLE"].to_numpy(dtype=np.float64),
           "BBL": bb["BB_LOWER"].to_numpy(dtype=np.float64)}
    out["MACDh"] = out["MACD"] - out["MACDs"]
    for n in (20, 50, 200):
        out[f"EMA{n}"] = TA.EMA(df, period=n).to_numpy(dtype=np.float64)
    return out


LIBS = {
    "own-numpy": compute_own_numpy,
    "own-purepy": compute_own_purepy,
    "pandas-ta-classic": compute_pandas_ta_classic,
    "ta": compute_ta,
    "talipp": compute_talipp,
    "hexital": compute_hexital,
    "finta": compute_finta,
}

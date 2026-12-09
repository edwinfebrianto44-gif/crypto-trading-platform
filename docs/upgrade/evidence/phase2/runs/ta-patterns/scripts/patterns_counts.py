"""Run TA-Lib CDL functions for the 20 required patterns on real candles, count signals, and show whether
trend context is applied (Hammer vs Hanging Man). Also cross-checks pandas-ta-classic's native ports.

Usage: python patterns_counts.py  (datasets are fixed below). Writes outputs/patterns_counts.md
"""
from __future__ import annotations

import numpy as np
import talib

import common
import own_ind as oi

# required pattern -> (talib function, sign filter, kwargs)
REQUIRED = [
    ("Bullish Engulfing", "CDLENGULFING", +1, {}),
    ("Hammer", "CDLHAMMER", +1, {}),
    ("Inverted Hammer", "CDLINVERTEDHAMMER", +1, {}),
    ("Morning Star", "CDLMORNINGSTAR", +1, {"penetration": 0.3}),
    ("Piercing Line", "CDLPIERCING", +1, {}),
    ("Three White Soldiers", "CDL3WHITESOLDIERS", +1, {}),
    ("Tweezer Bottom", None, +1, {}),
    ("Bearish Engulfing", "CDLENGULFING", -1, {}),
    ("Shooting Star", "CDLSHOOTINGSTAR", -1, {}),
    ("Hanging Man", "CDLHANGINGMAN", -1, {}),
    ("Evening Star", "CDLEVENINGSTAR", -1, {"penetration": 0.3}),
    ("Dark Cloud Cover", "CDLDARKCLOUDCOVER", -1, {"penetration": 0.5}),
    ("Three Black Crows", "CDL3BLACKCROWS", -1, {}),
    ("Tweezer Top", None, -1, {}),
    ("Doji", "CDLDOJI", 0, {}),
    ("Spinning Top", "CDLSPINNINGTOP", 0, {}),
    ("Inside Bar", None, 0, {}),
    ("Outside Bar", None, 0, {}),
    ("Rising Three Methods", "CDLRISEFALL3METHODS", +1, {}),
    ("Falling Three Methods", "CDLRISEFALL3METHODS", -1, {}),
]
PTC_NAME = {"CDLENGULFING": "engulfing", "CDLHAMMER": "hammer", "CDLINVERTEDHAMMER": "invertedhammer",
            "CDLMORNINGSTAR": "morningstar", "CDLPIERCING": "piercing", "CDL3WHITESOLDIERS": "3whitesoldiers",
            "CDLSHOOTINGSTAR": "shootingstar", "CDLHANGINGMAN": "hangingman", "CDLEVENINGSTAR": "eveningstar",
            "CDLDARKCLOUDCOVER": "darkcloudcover", "CDL3BLACKCROWS": "3blackcrows", "CDLDOJI": "doji",
            "CDLSPINNINGTOP": "spinningtop", "CDLRISEFALL3METHODS": "risefall3methods"}
DATASETS = [("BTCUSDT 1h Nov", ["BTCUSDT-1h-2026-11"]), ("BTCUSDT 1h Oct+Nov", ["BTCUSDT-1h-2026-10", "BTCUSDT-1h-2026-11"]),
            ("ETHUSDT 1h Nov", ["ETHUSDT-1h-2026-11"]), ("SOLUSDT 1h Nov", ["SOLUSDT-1h-2026-11"]),
            ("BNBUSDT 1h Nov", ["BNBUSDT-1h-2026-11"]), ("XRPUSDT 1h Nov", ["XRPUSDT-1h-2026-11"]),
            ("BTCUSDT 15m Nov", ["BTCUSDT-15m-2026-11"]), ("BTCUSDT 5m Nov", ["BTCUSDT-5m-2026-11"]),
            ("BTCUSDT 1m Nov", ["BTCUSDT-1m-2026-11"])]


def run_talib(d):
    o, h, l, c = d["open"], d["high"], d["low"], d["close"]
    cache = {}
    for _, fn, _, kw in REQUIRED:
        if fn and fn not in cache:
            cache[fn] = getattr(talib, fn)(o, h, l, c, **kw)
    return cache


def counts(d):
    res = run_talib(d)
    row = {}
    for name, fn, sign, _ in REQUIRED:
        if fn is None:
            row[name] = None
            continue
        v = res[fn]
        row[name] = int(np.count_nonzero(v > 0)) if sign > 0 else int(np.count_nonzero(v < 0)) if sign < 0 else int(np.count_nonzero(v))
    return row, res


def trend_context(d, res):
    """For Hammer / Hanging Man / Shooting Star / Inverted Hammer: share of signals in a prior down / up trend.
    Prior trend at bar i: slope of EMA20 between i-6 and i-1 (both closed before the pattern bar)."""
    c = d["close"]
    e20 = oi.ema(c, 20)
    slope = np.full(len(c), np.nan)
    slope[6:] = e20[5:-1] - e20[:-6]  # e20[i-1] - e20[i-6]
    out = {}
    for fn in ("CDLHAMMER", "CDLHANGINGMAN", "CDLINVERTEDHAMMER", "CDLSHOOTINGSTAR", "CDLENGULFING"):
        v = res.get(fn)
        if v is None:
            v = getattr(talib, fn)(d["open"], d["high"], d["low"], c)
        for sgn, label in ((1, "bull"), (-1, "bear")):
            idx = np.flatnonzero(np.sign(v) == sgn)
            idx = idx[np.isfinite(slope[idx])]
            if len(idx) == 0:
                continue
            out[f"{fn}{'+' if sgn > 0 else '-'}"] = {
                "n": int(len(idx)), "prior_down": int((slope[idx] < 0).sum()), "prior_up": int((slope[idx] > 0).sum())}
    # same shape check: hammer-shaped candles irrespective of position vs prior candle
    o, h, l = d["open"], d["high"], d["low"]
    body = np.abs(c - o)
    lower = np.minimum(o, c) - l
    upper = h - np.maximum(o, c)
    hl = h - l
    avg_body10 = np.full(len(c), np.nan)
    avg_hl10 = np.full(len(c), np.nan)
    for i in range(10, len(c)):
        avg_body10[i] = body[i - 10 : i].mean()
        avg_hl10[i] = hl[i - 10 : i].mean()
    shape = (body < avg_body10) & (lower > body) & (upper < 0.1 * avg_hl10)
    both = (res["CDLHAMMER"] != 0) & (res["CDLHANGINGMAN"] != 0)
    out["hammer_shape_candles"] = int(np.nansum(shape))
    out["shape_and_hammer"] = int(np.count_nonzero(shape & (res["CDLHAMMER"] != 0)))
    out["shape_and_hangingman"] = int(np.count_nonzero(shape & (res["CDLHANGINGMAN"] != 0)))
    out["hammer_and_hangingman_same_bar"] = int(both.sum())
    sidx = np.flatnonzero(shape & np.isfinite(slope))
    out["shape_prior_down"] = int((slope[sidx] < 0).sum())
    out["shape_prior_up"] = int((slope[sidx] > 0).sum())
    return out


def ptc_agreement(d, res):
    """Compare pandas-ta-classic native candle ports with TA-Lib, bar by bar (sign agreement)."""
    import pandas as pd
    import pandas_ta_classic as ptc

    df = pd.DataFrame({k: d[k] for k in ("open", "high", "low", "close")})
    out = {}
    for fn, pname in PTC_NAME.items():
        try:
            r = ptc.cdl_pattern(df["open"], df["high"], df["low"], df["close"], name=pname, talib=False)
            v = r.iloc[:, 0].fillna(0).to_numpy()
        except Exception as e:  # noqa: BLE001
            out[fn] = f"ERR {type(e).__name__}: {str(e)[:80]}"
            continue
        t = res.get(fn)
        if t is None:
            t = getattr(talib, fn)(d["open"], d["high"], d["low"], d["close"])
        agree = int(np.count_nonzero(np.sign(v) == np.sign(t)))
        out[fn] = {"talib_nonzero": int(np.count_nonzero(t)), "ptc_nonzero": int(np.count_nonzero(v)),
                   "bars_disagree": int(len(t) - agree)}
    inside = ptc.cdl_inside(df["open"], df["high"], df["low"], df["close"])
    out["cdl_inside_nonzero"] = int(np.count_nonzero(inside.fillna(0).to_numpy()))
    return out


def main() -> None:
    lines = ["# TA-Lib 0.8.4 CDL counts for the 20 required patterns", ""]
    table = {}
    contexts = {}
    agreements = {}
    for label, names in DATASETS:
        d = common.load(*names)
        row, res = counts(d)
        table[label] = (len(d["close"]), row)
        contexts[label] = trend_context(d, res)
        if label in ("BTCUSDT 1h Nov", "BTCUSDT 5m Nov", "BTCUSDT 1m Nov"):
            agreements[label] = ptc_agreement(d, res)
    labels = [k for k, _ in DATASETS]
    lines.append("| Pattern | TA-Lib function | " + " | ".join(f"{k} ({table[k][0]})" for k in labels) + " |")
    lines.append("|" + "---|" * (len(labels) + 2))
    for name, fn, sign, kw in REQUIRED:
        f = "-" if fn is None else fn + ("(+)" if sign > 0 else "(-)" if sign < 0 else "") + (f" {kw}" if kw else "")
        lines.append(f"| {name} | {f} | " + " | ".join("tidak ada" if table[k][1][name] is None else str(table[k][1][name]) for k in labels) + " |")
    lines += ["", "## Trend context (prior EMA20 slope over bars i-6..i-1)", ""]
    for k in labels:
        lines.append(f"- {k}: {contexts[k]}")
    lines += ["", "## pandas-ta-classic native vs TA-Lib (sign agreement per bar)", ""]
    for k, v in agreements.items():
        lines.append(f"- {k}: {v}")
    md = "\n".join(lines)
    (common.OUT / "patterns_counts.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()

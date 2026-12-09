"""Compare each library's RSI/MACD/EMA/ATR/BB with TA-Lib on real BTCUSDT 1h candles.

Usage: python indicators_compare.py DATASET_TAG CSVNAME [CSVNAME ...]
Writes outputs/indcmp_<tag>.md (tables) and outputs/indcmp_<tag>.json.
Metrics per (library, indicator):
  first   = first index with a value (TA-Lib's first index is the reference lookback)
  max_all = max |lib - talib| over all bars where both have a value
  max_250 = same, only bars with index >= 250 (after a generous warm-up)
  conv    = first bar index after which |diff| stays <= tol (RSI: 0.01 points; price-scaled: 1e-6 * median close)
"""
from __future__ import annotations

import json
import sys
import time
import traceback

import numpy as np

import common
import libs_compute as lc

PRICE_SCALED = {"MACD", "MACDs", "MACDh", "EMA20", "EMA50", "EMA200", "ATR14", "BBU", "BBM", "BBL"}


def conv_index(diff: np.ndarray, valid: np.ndarray, tol: float):
    idx = np.flatnonzero(valid)
    if len(idx) == 0:
        return None
    bad = idx[np.abs(diff[idx]) > tol]
    if len(bad) == 0:
        return int(idx[0])
    if bad[-1] == idx[-1]:
        return "never"
    return int(idx[np.searchsorted(idx, bad[-1]) + 1])


def metrics(ref: np.ndarray, x: np.ndarray, tol: float):
    valid = np.isfinite(ref) & np.isfinite(x)
    diff = np.where(valid, x - ref, np.nan)
    first = int(np.flatnonzero(np.isfinite(x))[0]) if np.isfinite(x).any() else None
    late = valid.copy()
    late[:250] = False
    return {
        "first": first,
        "max_all": float(np.nanmax(np.abs(diff))) if valid.any() else None,
        "max_250": float(np.nanmax(np.abs(diff[late]))) if late.any() else None,
        "conv": conv_index(diff, valid, tol),
        "n_cmp": int(valid.sum()),
    }


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, str):
        return v
    if isinstance(v, int):
        return str(v)
    if v == 0:
        return "0"
    return f"{v:.2e}" if (abs(v) < 0.01 or abs(v) >= 1e4) else f"{v:.4g}"


def main() -> None:
    tag, names = sys.argv[1], sys.argv[2:]
    d = common.load(*names)
    n = len(d["close"])
    med = float(np.median(d["close"]))
    print(f"dataset {tag}: {names} bars={n} median_close={med:.2f}")
    import talib

    print("talib unstable periods:", {f: talib.get_unstable_period(f) for f in ("EMA", "RSI", "ATR")})
    ref = lc.compute_talib(d)
    results, errors, timing = {}, {}, {}
    extra = {"own-numpy (MACD textbook)": lc.compute_own_numpy_textbook_macd}
    for name, fn in {**lc.LIBS, **extra}.items():
        t0 = time.perf_counter()
        try:
            vals = fn(d)
        except Exception as e:  # noqa: BLE001
            errors[name] = f"{type(e).__name__}: {str(e)[:200]}"
            traceback.print_exc()
            continue
        timing[name] = round((time.perf_counter() - t0) * 1000, 1)
        results[name] = {}
        for ind in common.INDICATORS:
            if ind not in vals:
                continue
            tol = 1e-6 * med if ind in PRICE_SCALED else 0.01
            results[name][ind] = metrics(ref[ind], np.asarray(vals[ind], dtype=np.float64), tol)
        for k in vals:
            if k.startswith("_raw"):
                results[name][k] = str(vals[k])[:200]
    # pandas-ta (original) values computed in .venv-pta by pta_compute.py
    pta_file = common.OUT / f"pta_values_{tag}.npz"
    if pta_file.exists():
        z = np.load(pta_file)
        results["pandas-ta 0.4.71b0"] = {}
        for ind in common.INDICATORS:
            if ind in z.files:
                tol = 1e-6 * med if ind in PRICE_SCALED else 0.01
                results["pandas-ta 0.4.71b0"][ind] = metrics(ref[ind], z[ind], tol)
    ref_first = {ind: int(np.flatnonzero(np.isfinite(ref[ind]))[0]) for ind in common.INDICATORS}

    lines = [f"# Indicator comparison vs TA-Lib 0.8.4 — {tag} ({n} bars, median close {med:.2f})", "",
             f"TA-Lib first valid index: {ref_first}", "",
             "Cell = max_all / max_250 / conv (bar index from which |diff| <= tol stays true; tol RSI 0.01, price-scaled 1e-6*median close)", ""]
    header = "| Library | " + " | ".join(common.INDICATORS) + " |"
    lines += [header, "|" + "---|" * (len(common.INDICATORS) + 1)]
    for name, res in results.items():
        cells = []
        for ind in common.INDICATORS:
            m = res.get(ind)
            cells.append("n/a" if m is None else f"{fmt(m['max_all'])} / {fmt(m['max_250'])} / {fmt(m['conv'])}")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "First valid index per library:", ""]
    for name, res in results.items():
        lines.append(f"- {name}: " + ", ".join(f"{ind}={res[ind]['first']}" for ind in common.INDICATORS if ind in res))
    lines += ["", f"Errors: {errors}", f"Compute time ms (one series, incl. import on first call): {timing}"]
    for name, res in results.items():
        for k, v in res.items():
            if k.startswith("_raw"):
                lines.append(f"- {name} {k}: {v}")
    md = "\n".join(lines)
    (common.OUT / f"indcmp_{tag}.md").write_text(md, encoding="utf-8")
    (common.OUT / f"indcmp_{tag}.json").write_text(json.dumps({"results": results, "errors": errors, "ref_first": ref_first,
                                                              "timing_ms": timing}, indent=1), encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()

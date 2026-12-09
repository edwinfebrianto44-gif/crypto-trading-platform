"""Indicators vs TA-Lib, warm-up convergence, candlestick coverage/counts and speed.

Run with the 'ta' research venv (numpy, pandas, TA-Lib 0.8.4, ta 0.11.0, talipp 2.7.0):
    ../ctp-research-tmp/venvs/ta/Scripts/python docs/upgrade/evidence/phase2/ta_compare.py
Writes results/ta_compare.md and <data>/ta_reference.npz (read by pandas_ta_compare.py).
"""

from __future__ import annotations

import time
import tracemalloc

import numpy as np
import pandas as pd
import ta as bta
import talib
from talipp.indicators import ATR as TATR
from talipp.indicators import BB as TBB
from talipp.indicators import EMA as TEMA
from talipp.indicators import MACD as TMACD
from talipp.indicators import RSI as TRSI
from talipp.ohlcv import OHLCV, OHLCVFactory

import indicators_np as ind
from common import DATA_DIR, load_ohlcv, save_text

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
MONTHS_15M = ["2026-09", "2026-10", "2026-11"]
WARMUP = 300
MAPPING = [  # (required pattern, TA-Lib function or None, sign: +1 bullish, -1 bearish, 0 any)
    ("Bullish Engulfing", "CDLENGULFING", 1), ("Hammer", "CDLHAMMER", 1),
    ("Inverted Hammer", "CDLINVERTEDHAMMER", 1), ("Morning Star", "CDLMORNINGSTAR", 1),
    ("Piercing Line", "CDLPIERCING", 1), ("Three White Soldiers", "CDL3WHITESOLDIERS", 1),
    ("Tweezer Bottom", None, 1), ("Bearish Engulfing", "CDLENGULFING", -1),
    ("Shooting Star", "CDLSHOOTINGSTAR", -1), ("Hanging Man", "CDLHANGINGMAN", -1),
    ("Evening Star", "CDLEVENINGSTAR", -1), ("Dark Cloud Cover", "CDLDARKCLOUDCOVER", -1),
    ("Three Black Crows", "CDL3BLACKCROWS", -1), ("Tweezer Top", None, -1),
    ("Doji", "CDLDOJI", 0), ("Spinning Top", "CDLSPINNINGTOP", 0), ("Inside Bar", None, 0),
    ("Outside Bar", None, 0), ("Rising Three Methods", "CDLRISEFALL3METHODS", 1),
    ("Falling Three Methods", "CDLRISEFALL3METHODS", -1),
]
OWN = {"Tweezer Bottom": ind.tweezer_bottom, "Tweezer Top": ind.tweezer_top, "Inside Bar": ind.inside_bar,
       "Outside Bar": ind.outside_bar, "Bullish Engulfing": ind.bullish_engulfing,
       "Bearish Engulfing": ind.bearish_engulfing}


def arr(data: dict[str, list[float]]) -> dict[str, np.ndarray]:
    return {k: np.asarray(v, dtype=float) for k, v in data.items()}


def talipp_values(indicator, attr: str | None = None) -> np.ndarray:
    values = list(indicator)
    if attr:
        return np.array([np.nan if v is None else getattr(v, attr) for v in values], dtype=float)
    return np.array([np.nan if v is None else v for v in values], dtype=float)


def maxdiff(a: np.ndarray, b: np.ndarray, start: int = 0) -> str:
    mask = ~np.isnan(a) & ~np.isnan(b)
    mask[:start] = False
    if not mask.any():
        return "n/a"
    return f"{np.max(np.abs(a[mask] - b[mask])):.2e}"


def compare_indicators(d: dict[str, np.ndarray], lines: list[str]) -> dict[str, np.ndarray]:
    o, h, lo, c = d["open"], d["high"], d["low"], d["close"]
    s = pd.Series(c)
    ref = {
        "RSI14": talib.RSI(c, 14), "EMA20": talib.EMA(c, 20), "EMA50": talib.EMA(c, 50),
        "EMA200": talib.EMA(c, 200), "MACD": talib.MACD(c, 12, 26, 9)[0], "MACDsig": talib.MACD(c, 12, 26, 9)[1],
        "ATR14": talib.ATR(h, lo, c, 14), "BBup": talib.BBANDS(c, 20, 2, 2)[0], "BBlow": talib.BBANDS(c, 20, 2, 2)[2],
    }
    own_macd = ind.macd(c)
    own_bb = ind.bbands(c)
    own = {"RSI14": ind.rsi(c), "EMA20": ind.ema(c, 20), "EMA50": ind.ema(c, 50), "EMA200": ind.ema(c, 200),
           "MACD": own_macd[0], "MACDsig": own_macd[1], "ATR14": ind.atr(h, lo, c), "BBup": own_bb[0],
           "BBlow": own_bb[2]}
    hs, ls = pd.Series(h), pd.Series(lo)
    m = bta.trend.MACD(s, window_slow=26, window_fast=12, window_sign=9)
    bb = bta.volatility.BollingerBands(s, window=20, window_dev=2)
    tal = {"RSI14": bta.momentum.RSIIndicator(s, 14).rsi().to_numpy(copy=True),
           "EMA20": bta.trend.EMAIndicator(s, 20).ema_indicator().to_numpy(copy=True),
           "EMA50": bta.trend.EMAIndicator(s, 50).ema_indicator().to_numpy(copy=True),
           "EMA200": bta.trend.EMAIndicator(s, 200).ema_indicator().to_numpy(copy=True),
           "MACD": m.macd().to_numpy(copy=True), "MACDsig": m.macd_signal().to_numpy(copy=True),
           "ATR14": bta.volatility.AverageTrueRange(hs, ls, s, 14).average_true_range().to_numpy(copy=True),
           "BBup": bb.bollinger_hband().to_numpy(copy=True), "BBlow": bb.bollinger_lband().to_numpy(copy=True)}
    tal["ATR14"][tal["ATR14"] == 0] = np.nan  # ta fills warm-up with 0
    ohlcv = OHLCVFactory.from_dict({"open": list(o), "high": list(h), "low": list(lo), "close": list(c),
                                    "volume": list(d["volume"])})
    tm = TMACD(12, 26, 9, input_values=list(c))
    tb = TBB(20, 2.0, input_values=list(c))
    tlp = {"RSI14": talipp_values(TRSI(14, input_values=list(c))),
           "EMA20": talipp_values(TEMA(20, input_values=list(c))),
           "EMA50": talipp_values(TEMA(50, input_values=list(c))),
           "EMA200": talipp_values(TEMA(200, input_values=list(c))),
           "MACD": talipp_values(tm, "macd"), "MACDsig": talipp_values(tm, "signal"),
           "ATR14": talipp_values(TATR(14, input_values=ohlcv)),
           "BBup": talipp_values(tb, "ub"), "BBlow": talipp_values(tb, "lb")}
    lines += [
        "## 1. Indikator vs TA-Lib (BTCUSDT 1h, 2026-08..2026-11, 2928 candle)",
        "",
        f"Selisih absolut maksimum. Kolom 'semua' = semua indeks yang terdefinisi di kedua sisi; "
        f"'setelah warm-up' = indeks >= {WARMUP}. Harga BTC ~1e5, jadi 1e-6 setara noise floating point.",
        "",
        "| Indikator | Rentang nilai | own numpy (semua) | own numpy (warm-up) | ta (semua) | ta (warm-up) "
        "| talipp (semua) | talipp (warm-up) |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for key, ref_values in ref.items():
        finite = ref_values[~np.isnan(ref_values)]
        lines.append(
            f"| {key} | {finite.min():.4g}..{finite.max():.4g} | {maxdiff(own[key], ref_values)} "
            f"| {maxdiff(own[key], ref_values, WARMUP)} | {maxdiff(tal[key], ref_values)} "
            f"| {maxdiff(tal[key], ref_values, WARMUP)} | {maxdiff(tlp[key], ref_values)} "
            f"| {maxdiff(tlp[key], ref_values, WARMUP)} |"
        )
    np.savez(DATA_DIR / "ta_reference.npz", close=c, high=h, low=lo, **{k: v for k, v in ref.items()})
    return ref


def convergence(d: dict[str, np.ndarray], lines: list[str]) -> None:
    c, h, lo = d["close"], d["high"], d["low"]
    full = {"RSI14": talib.RSI(c, 14), "EMA200": talib.EMA(c, 200), "MACD": talib.MACD(c, 12, 26, 9)[0],
            "ATR14": talib.ATR(h, lo, c, 14)}
    ends = range(len(c) - 200, len(c))
    lines += [
        "",
        "## 2. Warm-up: selisih nilai di candle terakhir bila riwayat dipotong menjadi W candle",
        "",
        "Selisih maksimum terhadap hitungan dengan riwayat penuh, diambil dari 200 titik akhir berbeda. "
        "RSI dalam poin RSI; EMA/MACD/ATR dalam persen harga.",
        "",
        "| W (candle) | RSI14 (poin) | EMA200 (% harga) | MACD (% harga) | ATR14 (% harga) |",
        "|---:|---:|---:|---:|---:|",
    ]
    for w in (30, 50, 100, 150, 200, 300, 500, 800):
        row = []
        for key in ("RSI14", "EMA200", "MACD", "ATR14"):
            worst = 0.0
            for e in ends:
                cs, hs, ls = c[e - w + 1: e + 1], h[e - w + 1: e + 1], lo[e - w + 1: e + 1]
                if key == "RSI14":
                    v = talib.RSI(cs, 14)[-1]
                elif key == "EMA200":
                    v = talib.EMA(cs, 200)[-1] if w >= 200 else np.nan
                elif key == "MACD":
                    v = talib.MACD(cs, 12, 26, 9)[0][-1] if w >= 34 else np.nan
                else:
                    v = talib.ATR(hs, ls, cs, 14)[-1]
                if np.isnan(v):
                    worst = np.nan
                    break
                diff = abs(v - full[key][e])
                worst = max(worst, diff if key == "RSI14" else 100 * diff / c[e])
            row.append("n/a" if np.isnan(worst) else f"{worst:.2g}")
        lines.append(f"| {w} | " + " | ".join(row) + " |")


def patterns(lines: list[str]) -> None:
    lines += [
        "",
        "## 3. Pola candlestick: cakupan TA-Lib dan jumlah kemunculan",
        "",
        "Data 15m 2026-09..2026-11, 5 aset x 8736 candle = 43.680 candle. 'own' = definisi sendiri di "
        "`indicators_np.py`.",
        "",
        "| Pola wajib | Fungsi TA-Lib | Kemunculan TA-Lib | Kemunculan own | Per 1000 candle |",
        "|---|---|---:|---:|---:|",
    ]
    data = {s: arr(load_ohlcv(s, "15m", MONTHS_15M)) for s in SYMBOLS}
    total = sum(len(d["close"]) for d in data.values())
    for name, func, sign in MAPPING:
        count_ta = count_own = 0
        for d in data.values():
            o, h, lo, c = d["open"], d["high"], d["low"], d["close"]
            if func:
                out = getattr(talib, func)(o, h, lo, c)
                count_ta += int(np.sum(out > 0) if sign > 0 else np.sum(out < 0) if sign < 0 else np.sum(out != 0))
            if name in OWN:
                count_own += int(np.nansum(OWN[name](o, h, lo, c)))
        rate = (count_ta or count_own) * 1000 / total
        lines.append(f"| {name} | {func or 'tidak ada'} | {count_ta if func else '-'} "
                     f"| {count_own if name in OWN else '-'} | {rate:.1f} |")

    lines += [
        "",
        "### Konteks tren: Hammer vs Hanging Man vs Engulfing (TA-Lib, data yang sama)",
        "",
        "Tren sebelumnya = return 10 candle sebelum pola. Jika TA-Lib menerapkan syarat tren, Hammer "
        "seharusnya 100% di tren turun dan Hanging Man 100% di tren naik.",
        "",
        "| Pola | n | di tren turun | di tren naik | candle yang juga ditandai pola lawan |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, func, sign, twin in (("Hammer", "CDLHAMMER", 1, "CDLHANGINGMAN"),
                                   ("Hanging Man", "CDLHANGINGMAN", -1, "CDLHAMMER"),
                                   ("Bullish Engulfing", "CDLENGULFING", 1, None),
                                   ("Bearish Engulfing", "CDLENGULFING", -1, None)):
        n = down = up = both = 0
        for d in data.values():
            o, h, lo, c = d["open"], d["high"], d["low"], d["close"]
            out = getattr(talib, func)(o, h, lo, c)
            hit = out > 0 if sign > 0 else out < 0
            prior = ind.prior_return(c, 10)
            valid = hit & ~np.isnan(prior)
            n += int(valid.sum())
            down += int((valid & (prior < 0)).sum())
            up += int((valid & (prior > 0)).sum())
            if twin:
                both += int((hit & (getattr(talib, twin)(o, h, lo, c) != 0)).sum())
        lines.append(f"| {name} | {n} | {100 * down / n:.0f}% | {100 * up / n:.0f}% | {both if twin else '-'} |")


def performance(lines: list[str]) -> None:
    series = []
    for sym in SYMBOLS:
        d = arr(load_ohlcv(sym, "15m", MONTHS_15M))
        for w in range(8):
            series.append({k: v[w * 1000: w * 1000 + 500].copy() for k, v in d.items()})
    cdl = [f for _, f, _ in MAPPING if f]

    def talib_pass() -> None:
        for s in series:
            o, h, lo, c = s["open"], s["high"], s["low"], s["close"]
            talib.RSI(c, 14), talib.EMA(c, 20), talib.EMA(c, 50), talib.EMA(c, 200), talib.MACD(c, 12, 26, 9)
            talib.ATR(h, lo, c, 14), talib.BBANDS(c, 20, 2, 2), talib.ADX(h, lo, c, 14)
            for f in cdl:
                getattr(talib, f)(o, h, lo, c)

    def numpy_pass() -> None:
        for s in series:
            o, h, lo, c = s["open"], s["high"], s["low"], s["close"]
            ind.rsi(c), ind.ema(c, 20), ind.ema(c, 50), ind.ema(c, 200), ind.macd(c), ind.atr(h, lo, c)
            ind.bbands(c)
            for fn in OWN.values():
                fn(o, h, lo, c)

    def ta_pass() -> None:
        for s in series:
            cs, hs, ls = pd.Series(s["close"]), pd.Series(s["high"]), pd.Series(s["low"])
            bta.momentum.RSIIndicator(cs, 14).rsi()
            for n in (20, 50, 200):
                bta.trend.EMAIndicator(cs, n).ema_indicator()
            bta.trend.MACD(cs).macd_signal(), bta.volatility.AverageTrueRange(hs, ls, cs, 14).average_true_range()
            bta.volatility.BollingerBands(cs, 20, 2).bollinger_hband()

    def timed(fn) -> tuple[float, float]:
        best = float("inf")
        for _ in range(5):
            t = time.perf_counter()
            fn()
            best = min(best, time.perf_counter() - t)
        tracemalloc.start()
        fn()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        return best * 1000, peak / 1e6

    rows = [("TA-Lib: 8 indikator + 14 fungsi CDL", *timed(talib_pass)),
            ("numpy sendiri: 7 indikator + 6 pola", *timed(numpy_pass)),
            ("ta (pandas): 7 indikator", *timed(ta_pass))]
    # talipp incremental: indicators pre-filled with 499 candles, then time one new candle for all 40 series
    inc = []
    for s in series:
        c = list(s["close"][:-1])
        bars = OHLCVFactory.from_dict({"open": list(s["open"][:-1]), "high": list(s["high"][:-1]),
                                       "low": list(s["low"][:-1]), "close": c, "volume": list(s["volume"][:-1])})
        inc.append((s, [TRSI(14, input_values=c), TEMA(20, input_values=c), TEMA(50, input_values=c),
                        TEMA(200, input_values=c), TMACD(12, 26, 9, input_values=c), TBB(20, 2.0, input_values=c)],
                    TATR(14, input_values=bars)))
    t = time.perf_counter()
    for s, close_inds, atr_ind in inc:
        for i_ in close_inds:
            i_.add(float(s["close"][-1]))
        atr_ind.add(OHLCV(s["open"][-1], s["high"][-1], s["low"][-1], s["close"][-1], s["volume"][-1]))
    rows.append(("talipp: tambah 1 candle baru ke 7 indikator", (time.perf_counter() - t) * 1000, float("nan")))
    lines += [
        "",
        "## 4. Kecepatan: 40 seri (5 aset x 8 jendela) x 500 candle, satu putaran penuh",
        "",
        "Waktu terbaik dari 5 putaran di PC dev (Windows, Python 3.12). Laptop Z480 (CPU 2012) "
        "diperkirakan 3-5x lebih lambat (belum diukur).",
        "",
        "| Cara | Waktu ms | Puncak memori Python MB |",
        "|---|---:|---:|",
    ]
    for name, ms, mb in rows:
        lines.append(f"| {name} | {ms:.1f} | {'-' if np.isnan(mb) else f'{mb:.1f}'} |")


def main() -> None:
    lines = ["# Perbandingan indikator & pola (Phase 2)", "",
             f"TA-Lib {talib.__version__} (C {talib.__ta_version__.decode() if isinstance(talib.__ta_version__, bytes) else talib.__ta_version__}), "
             f"numpy {np.__version__}, pandas {pd.__version__}, ta 0.11.0, talipp 2.7.0.", ""]
    d1h = arr(load_ohlcv("BTCUSDT", "1h", ["2026-08", "2026-09", "2026-10", "2026-11"]))
    compare_indicators(d1h, lines)
    convergence(d1h, lines)
    patterns(lines)
    performance(lines)
    save_text("ta_compare.md", "\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

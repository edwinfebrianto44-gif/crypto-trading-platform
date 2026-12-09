"""In-house event-study core: numpy only, deterministic, every parameter explicit.

Conventions (all times are candle indices on one symbol/timeframe):
- a signal at index t uses only data up to and including the CLOSE of candle t;
- realistic entry = OPEN of candle t+1 ("next_open"); exit = CLOSE of candle t+N (holding N candles);
- costs per side: fee_side (exchange/broker fee) and slip_side (spread/2 + slippage), applied on both legs:
  net = exit*(1-slip)*(1-fee) / (entry*(1+slip)*(1+fee)) - 1
- MAE/MFE are measured on the candles held (lows/highs), relative to the entry price, before costs.
"""
from __future__ import annotations

import io
import math
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
Z95 = 1.959963984540054


def months(start: str, end: str) -> list[str]:
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    out: list[str] = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def load_klines(symbol: str, tf: str, month_list: list[str]) -> dict[str, np.ndarray]:
    """Concatenate monthly Binance spot kline zips. open time normalised to milliseconds."""
    parts = []
    for mon in month_list:
        path = DATA / f"data/spot/monthly/klines/{symbol}/{tf}/{symbol}-{tf}-{mon}.zip"
        with zipfile.ZipFile(path) as zf:
            text = zf.read(zf.namelist()[0]).decode()
        parts.append(np.loadtxt(io.StringIO(text), delimiter=",", usecols=(0, 1, 2, 3, 4, 5), ndmin=2))
    a = np.concatenate(parts)
    t = a[:, 0].astype(np.int64)
    t = np.where(t > 10**14, t // 1000, t)  # spot files from 2025-01-01 use microseconds
    order = np.argsort(t, kind="stable")
    a, t = a[order], t[order]
    gaps = np.flatnonzero(np.diff(t) != TF_MS[tf])
    return {"t": t, "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "v": a[:, 5], "gaps": gaps}


# ---------------------------------------------------------------- indicators and patterns
def rsi_wilder(close: np.ndarray, n: int = 14) -> np.ndarray:
    """Wilder RSI: SMA seed of the first n changes, then (prev*(n-1)+x)/n. NaN until index n."""
    out = np.full(close.shape, np.nan)
    d = np.diff(close)
    if len(d) < n:
        return out
    gain = np.where(d > 0, d, 0.0).tolist()
    loss = np.where(d < 0, -d, 0.0).tolist()
    ag = sum(gain[:n]) / n
    al = sum(loss[:n]) / n

    def value(g: float, lo: float) -> float:
        if lo == 0.0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / lo)

    out[n] = value(ag, al)
    for i in range(n, len(d)):
        ag = (ag * (n - 1) + gain[i]) / n
        al = (al * (n - 1) + loss[i]) / n
        out[i + 1] = value(ag, al)
    return out


def bullish_engulfing(o: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Candle t-1 bearish (c<o), candle t bullish (c>o), body t covers body t-1:
    o[t] <= c[t-1] and c[t] >= o[t-1], and body t strictly larger than body t-1."""
    sig = np.zeros(len(o), dtype=bool)
    prev_bear = c[:-1] < o[:-1]
    cur_bull = c[1:] > o[1:]
    covers = (o[1:] <= c[:-1]) & (c[1:] >= o[:-1])
    larger = (c[1:] - o[1:]) > (o[:-1] - c[:-1])
    sig[1:] = prev_bear & cur_bull & covers & larger
    return sig


# ---------------------------------------------------------------- outcomes
@dataclass(frozen=True)
class Costs:
    fee_side: float = 0.001
    slip_side: float = 0.0005


def outcomes(d: dict[str, np.ndarray], idx: np.ndarray, horizon: int, costs: Costs,
             entry: str = "next_open", entry_px: np.ndarray | None = None,
             exit_mode: str = "close_n") -> dict[str, np.ndarray]:
    """Per-event gross/net return, MAE, MFE. entry: next_open | close | signal_open (LOOKAHEAD) | custom.

    exit_mode: close_n = close of t+N; open_n1 = open of t+N+1 (what bar-based frameworks fill when the
    exit order is placed at the close of t+N).
    """
    o, h, l, c = d["o"], d["h"], d["l"], d["c"]
    n = len(c)
    exit_i = idx + horizon + (1 if exit_mode == "open_n1" else 0)
    keep = exit_i < n
    idx, exit_i = idx[keep], exit_i[keep]
    if entry == "next_open":
        e_px, first = o[idx + 1], idx + 1
    elif entry == "close":
        e_px, first = c[idx], idx + 1
    elif entry == "signal_open":  # lookahead: buys before the pattern is known
        e_px, first = o[idx], idx
    elif entry == "custom":
        assert entry_px is not None
        e_px, first = entry_px[keep], idx + 1
    else:
        raise ValueError(entry)
    x_px = o[exit_i] if exit_mode == "open_n1" else c[exit_i]
    last = idx + horizon
    gross = x_px / e_px - 1.0
    f, s = costs.fee_side, costs.slip_side
    net = (x_px * (1 - s) * (1 - f)) / (e_px * (1 + s) * (1 + f)) - 1.0
    mae = np.empty(len(idx))
    mfe = np.empty(len(idx))
    for k, (a, b) in enumerate(zip(first.tolist(), last.tolist())):
        mae[k] = l[a:b + 1].min() / e_px[k] - 1.0
        mfe[k] = h[a:b + 1].max() / e_px[k] - 1.0
    return {"idx": idx, "entry": e_px, "exit": x_px, "gross": gross, "net": net, "mae": mae, "mfe": mfe}


def non_overlapping(idx: np.ndarray, horizon: int) -> np.ndarray:
    """Greedy: keep a signal only if the previous kept trade has been closed (t >= last + N + 1)."""
    kept: list[int] = []
    last = -10**12
    for t in idx.tolist():
        if t >= last + horizon + 1:
            kept.append(t)
            last = t
    return np.asarray(kept, dtype=np.int64)


# ---------------------------------------------------------------- statistics
def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    if n == 0:
        return (math.nan, math.nan)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (centre - half, centre + half)


def summarize(r: dict[str, np.ndarray]) -> dict[str, float]:
    net = r["net"]
    n = len(net)
    if n == 0:
        return {"n": 0}
    k = int((net > 0).sum())
    lo, hi = wilson(k, n)
    gains, losses = net[net > 0].sum(), -net[net < 0].sum()
    sd = float(net.std(ddof=1)) if n > 1 else math.nan
    return {
        "n": n,
        "hits": k,
        "hit_rate": k / n,
        "wilson_lo": lo,
        "wilson_hi": hi,
        "mean_net": float(net.mean()),
        "median_net": float(np.median(net)),
        "sd_net": sd,
        "t_stat": float(net.mean() / (sd / math.sqrt(n))) if n > 1 and sd > 0 else math.nan,
        "mean_gross": float(r["gross"].mean()),
        "mae_mean": float(r["mae"].mean()),
        "mae_p10": float(np.quantile(r["mae"], 0.10)),
        "mfe_mean": float(r["mfe"].mean()),
        "mfe_p90": float(np.quantile(r["mfe"], 0.90)),
        "profit_factor": float(gains / losses) if losses > 0 else math.inf,
        "worst": float(net.min()),
        "best": float(net.max()),
    }


def bh_reject(pvals: np.ndarray, q: float = 0.05) -> np.ndarray:
    """Benjamini-Hochberg step-up: boolean mask of rejected hypotheses at FDR q."""
    m = len(pvals)
    order = np.argsort(pvals)
    ranked = pvals[order]
    below = ranked <= q * (np.arange(1, m + 1) / m)
    mask = np.zeros(m, dtype=bool)
    if below.any():
        kmax = np.flatnonzero(below).max()
        mask[order[: kmax + 1]] = True
    return mask


def binom_z_pvalue(k: int, n: int, p0: float) -> float:
    """Two-sided normal-approximation p-value of k successes in n against p0."""
    if n == 0:
        return 1.0
    z = (k - n * p0) / math.sqrt(n * p0 * (1 - p0))
    return math.erfc(abs(z) / math.sqrt(2))


def fmt_pct(x: float, nd: int = 2) -> str:
    return "nan" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.{nd}f}%"

"""Validation pitfalls with numbers (numpy only, seeded, deterministic).

A. 12 months BTCUSDT 15m (2025-12..2026-11): same signal as smoke test, monthly counts, IS/OOS split.
B. Walk-forward selection (train 3 months -> test next month) over 20 configs: optimism gap.
C. Recursive warm-up: RSI(14) computed with only W candles of history vs 12 months of history.
D. Minimum sample size (Wilson half-width, n for 55% vs 50%).
E. Multiple testing: (E1) 400 random signals; (E2) 20 patterns x 4 TF x 5 assets, IS Sep-Oct, OOS Nov 2026.
F. Survivorship / symbol reuse: LUNAUSDT 2022-05.
"""
from __future__ import annotations

import io
import json
import math
import time
import zipfile

import numpy as np

import es_core as es
from memutil import peak_rss_mib

T0 = time.perf_counter()
OUT: dict = {}
SEED = 20261209
COSTS = es.Costs(0.001, 0.0005)


def ms(s: str) -> int:
    return int(np.datetime64(s, "ms").astype(np.int64))


def signal(d: dict, rsi_max: float = 35.0, rsi: np.ndarray | None = None) -> np.ndarray:
    r = es.rsi_wilder(d["c"], 14) if rsi is None else rsi
    return es.bullish_engulfing(d["o"], d["c"]) & (r < rsi_max)


# ---------------------------------------------------------------- A
def part_a() -> None:
    d = es.load_klines("BTCUSDT", "15m", es.months("2025-12", "2026-11"))
    rsi = es.rsi_wilder(d["c"], 14)
    sig = signal(d, rsi=rsi)
    sig[:200] = False  # warm-up
    idx = np.flatnonzero(sig)
    mon = (d["t"][idx].astype("datetime64[ms]").astype("datetime64[M]")).astype(str)
    per_month = {m: int((mon == m).sum()) for m in sorted(set(mon.tolist()))}
    split = ms("2026-08-01T00:00")
    is_idx, oos_idx = idx[d["t"][idx] < split], idx[d["t"][idx] >= split]
    allc = np.arange(200, len(d["c"]))
    OUT["A"] = {
        "candles": int(len(d["c"])), "gaps": int(len(d["gaps"])), "signals_per_month": per_month,
        "all_12m": es.summarize(es.outcomes(d, idx, 4, COSTS)),
        "IS_2025-12..2026-07": es.summarize(es.outcomes(d, is_idx, 4, COSTS)),
        "OOS_2026-08..2026-11": es.summarize(es.outcomes(d, oos_idx, 4, COSTS)),
        "baseline_all_candles_12m": es.summarize(es.outcomes(d, allc, 4, COSTS)),
        "gross_cost_free_12m": es.summarize(es.outcomes(d, idx, 4, es.Costs(0.0, 0.0))),
        "baseline_cost_free_12m": es.summarize(es.outcomes(d, allc, 4, es.Costs(0.0, 0.0))),
    }


# ---------------------------------------------------------------- B
def part_b() -> None:
    mons = es.months("2025-12", "2026-11")
    d = es.load_klines("BTCUSDT", "15m", mons)
    rsi = es.rsi_wilder(d["c"], 14)
    eng = es.bullish_engulfing(d["o"], d["c"])
    eng[:200] = False
    grid = [(r, h) for r in (25, 30, 35, 40, 45) for h in (2, 4, 8, 16)]
    month_of = d["t"].astype("datetime64[ms]").astype("datetime64[M]").astype(str)
    rows, oos_nets = [], []
    for k in range(3, len(mons)):
        train = np.isin(month_of, mons[k - 3:k])
        test = month_of == mons[k]
        best, best_mean = None, -math.inf
        for r, h in grid:
            idx = np.flatnonzero(eng & (rsi < r) & train)
            res = es.outcomes(d, idx, h, COSTS)
            # a trade belongs to the window where its exit happens -> drop trades leaking into test
            res_net = res["net"][res["idx"] + h < np.flatnonzero(test)[0]] if test.any() else res["net"]
            if len(res_net) >= 10 and res_net.mean() > best_mean:
                best, best_mean = (r, h), float(res_net.mean())
        if best is None:
            continue
        r, h = best
        idx = np.flatnonzero(eng & (rsi < r) & test)
        res = es.outcomes(d, idx, h, COSTS)
        oos_nets.append(res["net"])
        rows.append({"test_month": mons[k], "chosen": {"rsi_max": r, "horizon": h}, "is_mean_net": best_mean,
                     "oos_n": int(len(res["net"])),
                     "oos_mean_net": float(res["net"].mean()) if len(res["net"]) else math.nan})
    allo = np.concatenate(oos_nets) if oos_nets else np.array([])
    k = int((allo > 0).sum())
    OUT["B"] = {
        "grid_size": len(grid), "windows": rows,
        "avg_is_mean_net_of_chosen": float(np.mean([r["is_mean_net"] for r in rows])),
        "avg_oos_mean_net": float(np.nanmean([r["oos_mean_net"] for r in rows])),
        "pooled_oos": {"n": int(len(allo)), "hit_rate": k / len(allo) if len(allo) else math.nan,
                       "wilson": es.wilson(k, len(allo)), "mean_net": float(allo.mean()) if len(allo) else math.nan},
    }


# ---------------------------------------------------------------- C
def part_c() -> None:
    d = es.load_klines("BTCUSDT", "15m", es.months("2025-12", "2026-11"))
    c = d["c"]
    full = es.rsi_wilder(c, 14)
    nov = np.flatnonzero(d["t"] >= ms("2026-11-01T00:00"))
    eng = es.bullish_engulfing(d["o"], c)
    res = {}
    for w in (15, 30, 50, 100, 200, 500):
        short = np.array([es.rsi_wilder(c[t - w:t + 1], 14)[-1] for t in nov])
        diff = np.abs(short - full[nov])
        flips = int(((short < 35) != (full[nov] < 35)).sum())
        sig_flips = int(((eng[nov] & (short < 35)) != (eng[nov] & (full[nov] < 35))).sum())
        res[f"W={w}"] = {"max_abs_diff": float(diff.max()), "mean_abs_diff": float(diff.mean()),
                         "rsi<35_flips": flips, "signal_flips": sig_flips}
    OUT["C"] = {"candles_checked": int(len(nov)), "by_history_length": res}


# ---------------------------------------------------------------- D
def part_d() -> None:
    table = {}
    for n in (10, 12, 30, 50, 100, 200, 400, 1000):
        k = round(0.55 * n)
        lo, hi = es.wilson(k, n)
        table[n] = {"k": k, "wilson_lo": lo, "wilson_hi": hi, "half_width": (hi - lo) / 2}
    z_a, z_b, p0, p1 = 1.959964, 0.841621, 0.5, 0.55
    n_req = ((z_a * math.sqrt(p0 * (1 - p0)) + z_b * math.sqrt(p1 * (1 - p1))) / (p1 - p0)) ** 2
    OUT["D"] = {"wilson_at_55pct": table, "n_required_55_vs_50_two_sided_a05_power80": math.ceil(n_req)}


# ---------------------------------------------------------------- E
def ema(x: np.ndarray, n: int) -> np.ndarray:
    a = 2 / (n + 1)
    out = np.empty_like(x)
    acc = x[0]
    xs = x.tolist()
    for i, v in enumerate(xs):
        acc = a * v + (1 - a) * acc
        out[i] = acc
    return out


def patterns(d: dict) -> dict[str, np.ndarray]:
    o, h, l, c, v = d["o"], d["h"], d["l"], d["c"], d["v"]
    n = len(c)
    body = c - o
    ab = np.abs(body)
    rng = h - l
    upper = h - np.maximum(o, c)
    lower = np.minimum(o, c) - l
    rsi = es.rsi_wilder(c, 14)

    def lag(x, k=1, fill=np.nan):
        y = np.empty_like(x, dtype=float)
        y[:k] = fill
        y[k:] = x[:-k]
        return y

    def lagb(x, k=1):
        y = np.zeros(n, dtype=bool)
        y[k:] = x[:-k]
        return y

    bull, bear = c > o, c < o
    p = {}
    p["bull_engulf"] = es.bullish_engulfing(o, c)
    p["bear_engulf"] = lagb(bull) & bear & (o >= lag(c)) & (c <= lag(o)) & (ab > lag(ab))
    p["hammer"] = (ab > 0) & (lower >= 2 * ab) & (upper <= ab)
    p["shooting_star"] = (ab > 0) & (upper >= 2 * ab) & (lower <= ab)
    p["doji"] = (rng > 0) & (ab <= 0.1 * rng)
    p["three_white"] = bull & lagb(bull) & lagb(bull, 2) & (c > lag(c)) & (lag(c) > lag(c, 2))
    p["three_black"] = bear & lagb(bear) & lagb(bear, 2) & (c < lag(c)) & (lag(c) < lag(c, 2))
    p["inside_bar"] = (h < lag(h)) & (l > lag(l))
    p["outside_bull"] = (h > lag(h)) & (l < lag(l)) & bull
    p["marubozu_bull"] = (rng > 0) & (ab >= 0.9 * rng) & bull
    p["marubozu_bear"] = (rng > 0) & (ab >= 0.9 * rng) & bear
    p["rsi_up30"] = (lag(rsi) < 30) & (rsi >= 30)
    p["rsi_dn70"] = (lag(rsi) > 70) & (rsi <= 70)
    p["bull_engulf_rsi35"] = p["bull_engulf"] & (rsi < 35)
    p["hammer_rsi35"] = p["hammer"] & (rsi < 35)
    win = np.lib.stride_tricks.sliding_window_view(c, 20)
    sma = np.full(n, np.nan)
    sd = np.full(n, np.nan)
    sma[19:] = win.mean(axis=1)
    sd[19:] = win.std(axis=1)
    p["bb_up_break"] = c > sma + 2 * sd
    p["bb_dn_break"] = c < sma - 2 * sd
    e9, e21 = ema(c, 9), ema(c, 21)
    p["ema_cross_up"] = (lag(e9) <= lag(e21)) & (e9 > e21)
    p["ema_cross_dn"] = (lag(e9) >= lag(e21)) & (e9 < e21)
    vwin = np.lib.stride_tricks.sliding_window_view(v, 20)
    vmed = np.full(n, np.nan)
    vmed[20:] = np.median(vwin[:-1], axis=1)  # median of the 20 candles BEFORE t
    p["vol_spike_bull"] = (v > 3 * vmed) & bull
    for k in p:
        p[k][:100] = False  # warm-up
    return p


def test_hits(d: dict, idx: np.ndarray, base_mask: np.ndarray, horizon: int = 4) -> dict:
    """Hit = gross forward return (open[t+1] -> close[t+N]) > 0, vs base rate of all candles in the split."""
    c, o = d["c"], d["o"]
    nmax = len(c) - horizon - 1
    idx = idx[idx < nmax]
    base = np.flatnonzero(base_mask)
    base = base[base < nmax]
    fwd = lambda ii: c[ii + horizon] / o[ii + 1] - 1.0  # noqa: E731
    p0 = float((fwd(base) > 0).mean())
    idx = es.non_overlapping(idx, horizon)
    k, n = int((fwd(idx) > 0).sum()), int(len(idx))
    return {"n": n, "k": k, "hit": k / n if n else math.nan, "p0": p0, "p": es.binom_z_pvalue(k, n, p0)}


def part_e() -> None:
    rng = np.random.default_rng(SEED)
    split = ms("2026-11-01T00:00")
    null_p, real = [], []
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"):
        for tf in ("1m", "5m", "15m", "1h"):
            d = es.load_klines(sym, tf, ["2026-09", "2026-10", "2026-11"])
            is_mask = (d["t"] < split) & (np.arange(len(d["t"])) >= 100)
            oos_mask = d["t"] >= split
            for j in range(20):  # E1: random signals with 2% frequency (true null)
                rnd = rng.random(len(d["c"])) < 0.02
                null_p.append(test_hits(d, np.flatnonzero(rnd & is_mask), is_mask)["p"])
            for name, m in patterns(d).items():  # E2
                a = test_hits(d, np.flatnonzero(m & is_mask), is_mask)
                b = test_hits(d, np.flatnonzero(m & oos_mask), oos_mask)
                real.append({"sym": sym, "tf": tf, "pattern": name, "is": a, "oos": b})
    null_p = np.array(null_p)
    p_is = np.array([r["is"]["p"] for r in real])
    raw = p_is < 0.05
    bh05, bh10 = es.bh_reject(p_is, 0.05), es.bh_reject(p_is, 0.10)

    def replicated(r):
        a, b = r["is"], r["oos"]
        return b["n"] > 0 and b["p"] < 0.05 and np.sign(a["hit"] - a["p0"]) == np.sign(b["hit"] - b["p0"])

    rep_raw = sum(replicated(r) for r, f in zip(real, raw) if f)
    rep_bh = sum(replicated(r) for r, f in zip(real, bh05) if f)
    small = sum(1 for r in real if r["is"]["n"] < 30)
    top = sorted(real, key=lambda r: r["is"]["p"])[:8]
    OUT["E"] = {
        "E1_null_random_signals": {"tests": int(len(null_p)), "p<0.05": int((null_p < 0.05).sum()),
                                   "expected_at_0.05": 0.05 * len(null_p),
                                   "bh_q0.05": int(es.bh_reject(null_p, 0.05).sum()),
                                   "bh_q0.10": int(es.bh_reject(null_p, 0.10).sum())},
        "E2_real_patterns": {"tests": len(real), "is_raw_p<0.05": int(raw.sum()),
                             "is_bh_q0.05": int(bh05.sum()), "is_bh_q0.10": int(bh10.sum()),
                             "raw_discoveries_replicated_oos": int(rep_raw),
                             "bh05_discoveries_replicated_oos": int(rep_bh),
                             "tests_with_is_n<30": small,
                             "top8_by_is_p": [{"sym": r["sym"], "tf": r["tf"], "pattern": r["pattern"],
                                               "is_n": r["is"]["n"], "is_hit": round(r["is"]["hit"], 3),
                                               "is_p0": round(r["is"]["p0"], 3), "is_p": r["is"]["p"],
                                               "oos_n": r["oos"]["n"], "oos_hit": round(r["oos"]["hit"], 3),
                                               "oos_p0": round(r["oos"]["p0"], 3), "oos_p": r["oos"]["p"]}
                                              for r in top]},
    }
    with open(es.ROOT / "outputs" / "es_pattern_zoo.json", "w") as fh:
        json.dump(real, fh)


# ---------------------------------------------------------------- F
def part_f() -> None:
    p = es.DATA / "data/spot/monthly/klines/LUNAUSDT/1d/LUNAUSDT-1d-2022-05.zip"
    with zipfile.ZipFile(p) as zf:
        a = np.loadtxt(io.StringIO(zf.read(zf.namelist()[0]).decode()), delimiter=",", usecols=(0, 1, 2, 3, 4))
    days = a[:, 0].astype("int64").astype("datetime64[ms]").astype("datetime64[D]").astype(str)
    gap_i = int(np.flatnonzero(np.diff(a[:, 0]) > 86_400_000)[0])
    OUT["F"] = {"rows": [[days[i], a[i, 1], a[i, 2], a[i, 3], a[i, 4]] for i in range(len(a))],
                "first_open": float(a[0, 1]), "last_close_before_gap": float(a[gap_i, 4]),
                "drawdown_first_open_to_last_close": float(a[gap_i, 4] / a[0, 1] - 1),
                "gap_days": float((a[gap_i + 1, 0] - a[gap_i, 0]) / 86_400_000),
                "after_gap_first_open": float(a[gap_i + 1, 1]),
                "naive_jump_across_gap": float(a[gap_i + 1, 1] / a[gap_i, 4] - 1)}


if __name__ == "__main__":
    timings = {}
    for name, fn in (("A", part_a), ("B", part_b), ("C", part_c), ("D", part_d), ("E", part_e), ("F", part_f)):
        t = time.perf_counter()
        fn()
        timings[name] = round(time.perf_counter() - t, 2)
    OUT["timing_s"] = timings
    OUT["peak_rss_mib"] = round(peak_rss_mib(), 1)
    with open(es.ROOT / "outputs" / "es_validation.json", "w") as fh:
        json.dump(OUT, fh, indent=1, default=float)
    print(json.dumps(OUT, indent=1, default=float)[:20000])

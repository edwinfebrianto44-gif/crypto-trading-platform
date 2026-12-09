"""Smoke test 1 (numpy only): bullish engulfing + RSI(14) < 35 on BTCUSDT 15m, November 2026.

Signal at candle t (known at its close): bullish_engulfing(t) and RSI14_wilder(close)[t] < 35.
Outcome: hold N=4 candles. Realistic entry = open[t+1], exit = close[t+4]; fee + slippage per side.
October 2026 is loaded only as indicator warm-up; events are counted for t in November 2026.
Writes outputs/es_smoke_numpy.json and prints a text report.
"""
from __future__ import annotations

import json
import sys
import time

T0 = time.perf_counter()
import numpy as np  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
SYMBOL, TF, N, RSI_N, RSI_MAX = "BTCUSDT", "15m", 4, 14, 35.0
PARAMS = {"detector": "bull_engulf_rsi", "version": 1, "symbol": SYMBOL, "timeframe": TF, "horizon": N,
          "rsi": {"kind": "wilder", "n": RSI_N, "max": RSI_MAX, "evaluated_at": "t"},
          "pattern": "c[t-1]<o[t-1], c[t]>o[t], o[t]<=c[t-1], c[t]>=o[t-1], body_t>body_t-1",
          "entry": "open[t+1]", "exit": "close[t+N]"}


def main() -> None:
    t1 = time.perf_counter()
    d = es.load_klines(SYMBOL, TF, ["2026-10", "2026-11"])
    m1 = es.load_klines(SYMBOL, "1m", ["2026-10", "2026-11"])
    t_load = time.perf_counter() - t1

    t2 = time.perf_counter()
    nov_start = int(np.datetime64("2026-11-01T00:00:00", "ms").astype(np.int64))
    in_nov = d["t"] >= nov_start
    rsi = es.rsi_wilder(d["c"], RSI_N)
    eng = es.bullish_engulfing(d["o"], d["c"])
    rsi_ok = rsi < RSI_MAX
    sig = eng & rsi_ok & in_nov
    idx = np.flatnonzero(sig)
    # variant: RSI on the candle before the pattern (context), reported for information only
    rsi_prev_ok = np.zeros_like(rsi_ok)
    rsi_prev_ok[1:] = rsi[:-1] < RSI_MAX
    counts = {
        "candles_nov": int(in_nov.sum()),
        "bull_engulf_nov": int((eng & in_nov).sum()),
        "rsi_lt35_nov": int((rsi_ok & in_nov).sum()),
        "signal_nov": int(len(idx)),
        "signal_if_rsi_at_t_minus_1": int((eng & rsi_prev_ok & in_nov).sum()),
        "gaps_15m": int(len(d["gaps"])),
        "gaps_1m": int(len(m1["gaps"])),
    }

    base_costs = es.Costs(fee_side=0.001, slip_side=0.0005)
    results: dict[str, dict] = {}

    # entry modes (lookahead demo); custom = 2 minutes after the 15m candle closes (1m close of minute 2)
    pos_1m = {int(t): i for i, t in enumerate(m1["t"].tolist())}
    lat_px = np.array([m1["c"][pos_1m[int(d["t"][t + 1]) + 60_000]] for t in idx if t + 1 < len(d["t"])])
    for mode in ("signal_open", "close", "next_open"):
        results[f"entry={mode}"] = es.summarize(es.outcomes(d, idx, N, base_costs, entry=mode))
    results["entry=next_open+2m"] = es.summarize(
        es.outcomes(d, idx[: len(lat_px)], N, base_costs, entry="custom", entry_px=lat_px))

    # cost grid at the realistic entry
    for fee in (0.001, 0.002, 0.003):
        for slip in (0.0, 0.0005, 0.001):
            c = es.Costs(fee, slip)
            results[f"fee={fee:.3f} slip={slip:.4f}"] = es.summarize(es.outcomes(d, idx, N, c))

    # non-overlapping trades (what a single-position backtester would take), exit at open[t+N+1]
    idx_no = es.non_overlapping(idx, N)
    results["non_overlap exit=open[t+5]"] = es.summarize(
        es.outcomes(d, idx_no, N, base_costs, exit_mode="open_n1"))

    # baseline: every November candle as if it were a signal (same entry/exit/costs)
    all_idx = np.flatnonzero(in_nov & ~np.isnan(rsi))
    results["baseline_all_candles"] = es.summarize(es.outcomes(d, all_idx, N, base_costs))
    results["baseline_bull_engulf_only"] = es.summarize(
        es.outcomes(d, np.flatnonzero(eng & in_nov), N, base_costs))
    t_compute = time.perf_counter() - t2

    events = es.outcomes(d, idx, N, base_costs)
    event_rows = [
        {"t": int(d["t"][t]), "utc": str(np.datetime64(int(d["t"][t]), "ms")), "rsi": round(float(rsi[t]), 2),
         "entry": float(e), "exit": float(x), "gross": round(float(g), 5), "net": round(float(n), 5),
         "mae": round(float(a), 5), "mfe": round(float(f), 5)}
        for t, e, x, g, n, a, f in zip(events["idx"], events["entry"], events["exit"], events["gross"],
                                       events["net"], events["mae"], events["mfe"])
    ]
    report = {
        "params": PARAMS,
        "costs_default": {"fee_side": 0.001, "slip_side": 0.0005},
        "counts": counts,
        "results": results,
        "events": event_rows,
        "timing_s": {"import": round(T_IMPORT, 3), "load_csv": round(t_load, 3), "compute": round(t_compute, 3),
                     "total": round(time.perf_counter() - T0, 3)},
        "peak_rss_mib": round(peak_rss_mib(), 1),
        "python": sys.version.split()[0],
        "numpy": np.__version__,
    }
    with open(es.ROOT / "outputs" / "es_smoke_numpy.json", "w") as fh:
        json.dump(report, fh, indent=1)
    print(json.dumps({k: report[k] for k in ("counts", "timing_s", "peak_rss_mib", "numpy")}))
    hdr = f"{'scenario':34s} {'n':>4s} {'hit':>7s} {'wilson95':>17s} {'mean_net':>9s} {'med_net':>9s} {'MAE':>8s} {'MFE':>8s} {'PF':>5s}"
    print(hdr)
    for name, s in results.items():
        if s.get("n", 0) == 0:
            print(f"{name:34s} {0:4d}")
            continue
        ci = f"[{es.fmt_pct(s['wilson_lo'], 1)}, {es.fmt_pct(s['wilson_hi'], 1)}]"
        print(f"{name:34s} {s['n']:4d} {es.fmt_pct(s['hit_rate'], 1):>7s} {ci:>17s} "
              f"{es.fmt_pct(s['mean_net'], 3):>9s} {es.fmt_pct(s['median_net'], 3):>9s} "
              f"{es.fmt_pct(s['mae_mean'], 2):>8s} {es.fmt_pct(s['mfe_mean'], 2):>8s} {s['profit_factor']:5.2f}")


if __name__ == "__main__":
    main()

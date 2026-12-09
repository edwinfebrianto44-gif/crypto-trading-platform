"""Smoke test 5: same trades in vectorbt 1.2.2 (Apache-2.0 + Commons Clause), compared with numpy.

Entries at bar t+1 and exits at bar t+N+1, both executed at the bar OPEN (price=open), non-overlapping
signals from es.non_overlapping, fees + slippage per side. Also compares vectorbt's RSI with Wilder RSI.
"""
from __future__ import annotations

import json
import time
import traceback
import warnings

T0 = time.perf_counter()
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import vectorbt as vbt  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
warnings.filterwarnings("ignore")
N, FEE, SLIP = 4, 0.001, 0.0005

d = es.load_klines("BTCUSDT", "15m", ["2026-10", "2026-11"])
n = len(d["c"])
rsi = es.rsi_wilder(d["c"], 14)
nov = d["t"] >= int(np.datetime64("2026-11-01T00:00", "ms").astype(np.int64))
eng = es.bullish_engulfing(d["o"], d["c"])
idx = es.non_overlapping(np.flatnonzero(eng & (rsi < 35) & nov), N)
index = pd.to_datetime(d["t"], unit="ms")
close = pd.Series(d["c"], index=index)
open_ = pd.Series(d["o"], index=index)
entries = np.zeros(n, dtype=bool)
exits = np.zeros(n, dtype=bool)
entries[idx + 1] = True
exits[idx + N + 1] = True

report: dict = {"vectorbt": vbt.__version__, "pandas": pd.__version__, "numpy": np.__version__}
t1 = time.perf_counter()
pf = vbt.Portfolio.from_signals(close=close, entries=pd.Series(entries, index=index),
                                exits=pd.Series(exits, index=index), price=open_, fees=FEE, slippage=SLIP,
                                init_cash=10_000.0, freq="15min")
t_first = time.perf_counter() - t1
t2 = time.perf_counter()
pf = vbt.Portfolio.from_signals(close=close, entries=pd.Series(entries, index=index),
                                exits=pd.Series(exits, index=index), price=open_, fees=FEE, slippage=SLIP,
                                init_cash=10_000.0, freq="15min")
t_warm = time.perf_counter() - t2
tr = pf.trades.records_readable
report["trade_columns"] = list(map(str, tr.columns))
ref = es.outcomes(d, idx, N, es.Costs(FEE, SLIP), exit_mode="open_n1")
cmp = {"n_trades_vbt": int(len(tr)), "n_trades_numpy": int(len(idx))}
try:
    ent_col = [c for c in tr.columns if "Entry" in str(c) and "Price" in str(c)][0]
    ex_col = [c for c in tr.columns if "Exit" in str(c) and "Price" in str(c)][0]
    ret_col = [c for c in tr.columns if str(c) == "Return"][0]
    ent = tr[ent_col].to_numpy(dtype=float)
    ex = tr[ex_col].to_numpy(dtype=float)
    ret = tr[ret_col].to_numpy(dtype=float)
    if len(tr) == len(idx):
        cmp["max_abs_entry_px_diff"] = float(np.max(np.abs(ent - ref["entry"] * (1 + SLIP))))
        cmp["max_abs_exit_px_diff"] = float(np.max(np.abs(ex - ref["exit"] * (1 - SLIP))))
        cmp["max_abs_ret_diff_vs_numpy_net_pp"] = float(np.max(np.abs(ret - ref["net"])) * 100)
        alt = (ex * (1 - FEE) - ent * (1 + FEE)) / (ent * (1 + FEE))
        cmp["max_abs_ret_diff_vs_pnl_over_cost_pp"] = float(np.max(np.abs(ret - alt)) * 100)
    cmp["hit_vbt"] = float((ret > 0).mean())
    cmp["mean_ret_vbt_pct"] = float(ret.mean() * 100)
    cmp["numpy_hit"] = float((ref["net"] > 0).mean())
    cmp["numpy_mean_net_pct"] = float(ref["net"].mean() * 100)
except Exception:  # noqa: BLE001
    cmp["error"] = traceback.format_exc()[-800:]
report["comparison"] = cmp
try:
    st = pf.stats()
    report["stats"] = {str(k): str(v) for k, v in st.items()}
except Exception:  # noqa: BLE001
    report["stats_error"] = traceback.format_exc()[-800:]

# RSI definitions: vectorbt default vs Wilder
try:
    t3 = time.perf_counter()
    r_def = vbt.RSI.run(close, window=14).rsi.to_numpy()
    out = {"default_max_abs_diff_vs_wilder_nov": float(np.nanmax(np.abs(r_def[nov] - rsi[nov]))),
           "default_signal_count_nov": int((eng & (r_def < 35) & nov).sum()),
           "wilder_signal_count_nov": int((eng & (rsi < 35) & nov).sum())}
    try:
        r_ewm = vbt.RSI.run(close, window=14, ewm=True).rsi.to_numpy()
        out["ewm_max_abs_diff_vs_wilder_nov"] = float(np.nanmax(np.abs(r_ewm[nov] - rsi[nov])))
        out["ewm_signal_count_nov"] = int((eng & (r_ewm < 35) & nov).sum())
    except Exception as exc:  # noqa: BLE001
        out["ewm_error"] = repr(exc)[:300]
    try:
        r_w = vbt.RSI.run(close, window=14, wtype="wilder").rsi.to_numpy()
        out["wtype_wilder_max_abs_diff_nov"] = float(np.nanmax(np.abs(r_w[nov] - rsi[nov])))
    except Exception as exc:  # noqa: BLE001
        out["wtype_wilder_error"] = repr(exc)[:300]
    out["rsi_s"] = round(time.perf_counter() - t3, 3)
    report["rsi"] = out
except Exception:  # noqa: BLE001
    report["rsi_error"] = traceback.format_exc()[-800:]

report["timing_s"] = {"import": round(T_IMPORT, 3), "from_signals_first_call": round(t_first, 3),
                      "from_signals_warm": round(t_warm, 3), "total": round(time.perf_counter() - T0, 3)}
report["peak_rss_mib"] = round(peak_rss_mib(), 1)
with open(es.ROOT / "outputs" / "smoke_vectorbt.json", "w") as fh:
    json.dump(report, fh, indent=1)
print(json.dumps(report, indent=1))

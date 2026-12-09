"""Compare backtrader trades (outputs/smoke_backtrader.json) with the numpy reference, trade by trade."""
from __future__ import annotations

import json

import numpy as np

import es_core as es

N, FEE, SLIP = 4, 0.001, 0.0005
rep = json.load(open(es.ROOT / "outputs" / "smoke_backtrader.json"))
d = es.load_klines("BTCUSDT", "15m", ["2026-10", "2026-11"])
rsi = es.rsi_wilder(d["c"], 14)
nov = d["t"] >= int(np.datetime64("2026-11-01T00:00", "ms").astype(np.int64))
idx = es.non_overlapping(np.flatnonzero(es.bullish_engulfing(d["o"], d["c"]) & (rsi < 35) & nov), N)

bt_sig_t = np.array([np.datetime64(s["dt"], "ms").astype(np.int64) for s in rep["signals"]])
bt_rsi = np.array([s["rsi"] for s in rep["signals"]])
buys = [o for o in rep["orders"] if o["buy"]]
sells = [o for o in rep["orders"] if not o["buy"]]
same = len(bt_sig_t) == len(idx) and np.array_equal(bt_sig_t, d["t"][idx])
out = {"n_signals_backtrader": int(len(bt_sig_t)), "n_signals_numpy": int(len(idx)), "same_signal_times": bool(same)}
if same:
    out["max_abs_rsi_diff"] = float(np.max(np.abs(bt_rsi - rsi[idx])))
    # expected fills: buy open[t+1]*(1+s) capped at high[t+1]; sell open[t+N+1]*(1-s) floored at low[t+N+1]
    exp_buy = np.minimum(d["o"][idx + 1] * (1 + SLIP), d["h"][idx + 1])
    exp_sell = np.maximum(d["o"][idx + N + 1] * (1 - SLIP), d["l"][idx + N + 1])
    bt_buy = np.array([o["price"] for o in buys])
    bt_sell = np.array([o["price"] for o in sells])
    out["n_buys"], out["n_sells"] = len(bt_buy), len(bt_sell)
    k = min(len(bt_buy), len(bt_sell), len(idx))
    out["max_abs_buy_px_diff"] = float(np.max(np.abs(bt_buy[:k] - exp_buy[:k])))
    out["max_abs_sell_px_diff"] = float(np.max(np.abs(bt_sell[:k] - exp_sell[:k])))
    bt_net = (bt_sell[:k] * (1 - FEE)) / (bt_buy[:k] * (1 + FEE)) - 1
    ref_net = (exp_sell[:k] * (1 - FEE)) / (exp_buy[:k] * (1 + FEE)) - 1
    out["hit_backtrader"] = float((bt_net > 0).mean())
    out["mean_net_backtrader_pct"] = float(bt_net.mean() * 100)
    out["mean_net_numpy_same_rules_pct"] = float(ref_net.mean() * 100)
    out["fills_capped_by_bar_range"] = int(((d["o"][idx + 1] * (1 + SLIP)) > d["h"][idx + 1]).sum()
                                           + ((d["o"][idx + N + 1] * (1 - SLIP)) < d["l"][idx + N + 1]).sum())
json.dump(out, open(es.ROOT / "outputs" / "compare_backtrader.json", "w"), indent=1)
print(json.dumps(out, indent=1))

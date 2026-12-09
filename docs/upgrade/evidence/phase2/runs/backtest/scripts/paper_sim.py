"""Paper-trading reference (no network, no order API): replays closed candles one by one, as the live service
would receive them, and keeps a virtual ledger. Checks that the replay equals the batch event study.

Rules: a signal at the close of candle t opens a virtual long at open[t+1] (+slippage, +fee); it closes at
close[t+N] (-slippage, -fee). A manual decision (user fill price typed in from Ajaib) is tracked next to the
virtual fill so the gap between them (implementation shortfall) is measured.
"""
from __future__ import annotations

import hashlib
import json

import numpy as np

import es_core as es

N, COSTS = 4, es.Costs(0.001, 0.0005)
PARAMS = {"detector": "bull_engulf_rsi", "version": 1, "rsi_n": 14, "rsi_max": 35.0, "horizon": N,
          "entry": "open[t+1]", "exit": "close[t+N]", "fee_side": COSTS.fee_side, "slip_side": COSTS.slip_side}
PARAMS_HASH = hashlib.sha256(json.dumps(PARAMS, sort_keys=True).encode()).hexdigest()[:12]

d = es.load_klines("BTCUSDT", "15m", ["2026-10", "2026-11"])
rsi = es.rsi_wilder(d["c"], 14)
eng = es.bullish_engulfing(d["o"], d["c"])
nov0 = int(np.flatnonzero(d["t"] >= int(np.datetime64("2026-11-01T00:00", "ms").astype(np.int64)))[0])

ledger: list[dict] = []
pending: list[dict] = []  # signals waiting for the next candle's open
open_pos: list[dict] = []
f, s = COSTS.fee_side, COSTS.slip_side
for i in range(nov0, len(d["c"])):  # candle i has just closed
    for p in pending:  # the next candle (i) opened: fill at its open
        p.update(status="OPEN", entry_time=int(d["t"][i]), entry_px=float(d["o"][i]),
                 entry_cost_px=float(d["o"][i] * (1 + s) * (1 + f)), lows=[], highs=[])
        open_pos.append(p)
    pending = []
    for p in open_pos:
        p["lows"].append(float(d["l"][i]))
        p["highs"].append(float(d["h"][i]))
        if i == p["signal_i"] + N:  # close at close[t+N]
            x = float(d["c"][i])
            p.update(status="CLOSED", exit_time=int(d["t"][i]) + 900_000, exit_px=x,
                     net=x * (1 - s) * (1 - f) / p["entry_cost_px"] - 1, gross=x / p["entry_px"] - 1,
                     mae=min(p["lows"]) / p["entry_px"] - 1, mfe=max(p["highs"]) / p["entry_px"] - 1)
            ledger.append({k: v for k, v in p.items() if k not in ("lows", "highs")})
    open_pos = [p for p in open_pos if p["status"] == "OPEN"]
    if eng[i] and rsi[i] < 35 and i + 1 < len(d["c"]):
        pending.append({"source": "system_signal", "params_hash": PARAMS_HASH, "symbol": "BTCUSDT", "tf": "15m",
                        "signal_i": i, "signal_time": int(d["t"][i]), "status": "PENDING"})

# A manual decision example: the user bought 20 minutes after the first signal at a price typed in by hand.
first = ledger[0]
user_fill = first["entry_px"] * 1.0012  # hypothetical Ajaib fill, 12 bps above the virtual fill
manual = {"source": "user_manual", "linked_signal_time": first["signal_time"], "user_fill_px": user_fill,
          "virtual_fill_px": first["entry_px"], "shortfall_bps": (user_fill / first["entry_px"] - 1) * 1e4,
          "note": "user price is typed in; nothing is sent to any broker"}

batch = es.outcomes(d, np.array([p["signal_i"] for p in ledger]), N, COSTS)
net = np.array([p["net"] for p in ledger])
out = {"params": PARAMS, "params_hash": PARAMS_HASH, "closed_trades": len(ledger),
       "hit_rate": float((net > 0).mean()), "mean_net": float(net.mean()),
       "replay_equals_batch": bool(np.allclose(net, batch["net"], rtol=0, atol=1e-12)),
       "max_abs_diff_vs_batch": float(np.max(np.abs(net - batch["net"]))), "manual_example": manual}
with open(es.ROOT / "outputs" / "paper_ledger.jsonl", "w") as fh:
    for p in ledger:
        fh.write(json.dumps(p) + "\n")
json.dump(out, open(es.ROOT / "outputs" / "paper_sim.json", "w"), indent=1)
print(json.dumps(out, indent=1))

"""Smoke test 7: data-snooping-robust test with arch 9.0.0 (NCSA): Hansen's SPA and Romano-Wolf StepM.

20 configs (RSI max x horizon) of the bullish-engulfing signal on BTCUSDT 15m 2025-12..2026-11, daily P/L
(sum of net trade returns by exit day, fee 0.1% + slip 0.05% per side), benchmark = no trade (0).
Positive control: the same signal with LOOKAHEAD entry (open of the signal candle) must be detected.
"""
from __future__ import annotations

import json
import time

T0 = time.perf_counter()
import arch  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from arch.bootstrap import SPA, StepM  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
COSTS = es.Costs(0.001, 0.0005)
d = es.load_klines("BTCUSDT", "15m", es.months("2025-12", "2026-11"))
rsi = es.rsi_wilder(d["c"], 14)
eng = es.bullish_engulfing(d["o"], d["c"])
eng[:200] = False
days = pd.date_range("2025-12-01", "2026-11-30", freq="D")


def daily_pnl(idx: np.ndarray, h: int, entry: str = "next_open") -> pd.Series:
    r = es.outcomes(d, idx, h, COSTS, entry=entry)
    t = pd.to_datetime(d["t"][r["idx"] + h], unit="ms").normalize()
    return pd.Series(r["net"], index=t).groupby(level=0).sum().reindex(days, fill_value=0.0)


models, names = [], []
for rmax in (25, 30, 35, 40, 45):
    for h in (2, 4, 8, 16):
        models.append(daily_pnl(np.flatnonzero(eng & (rsi < rmax)), h))
        names.append(f"rsi<{rmax}_h{h}")
real = pd.concat(models, axis=1, keys=names)
lookahead = daily_pnl(np.flatnonzero(eng & (rsi < 35)), 4, entry="signal_open").rename("LOOKAHEAD_rsi<35_h4")
bench_loss = pd.Series(0.0, index=days)

out = {"arch": arch.__version__, "n_days": len(days), "n_models": len(names)}
t1 = time.perf_counter()
spa = SPA(bench_loss, -real, reps=2000, block_size=10, bootstrap="stationary", seed=20261209)
spa.compute()
out["spa_real_pvalues"] = {k: float(v) for k, v in spa.pvalues.items()}
spa2 = SPA(bench_loss, -pd.concat([real, lookahead], axis=1), reps=2000, block_size=10, seed=20261209)
spa2.compute()
out["spa_with_lookahead_pvalues"] = {k: float(v) for k, v in spa2.pvalues.items()}
stepm = StepM(bench_loss, -pd.concat([real, lookahead], axis=1), size=0.05, reps=2000, block_size=10, seed=20261209)
stepm.compute()
out["stepm_superior_models"] = [str(x) for x in stepm.superior_models]
out["best_in_sample_mean_daily_pnl"] = {"model": str(real.mean().idxmax()), "mean": float(real.mean().max())}
out["lookahead_mean_daily_pnl"] = float(lookahead.mean())
out["timing_s"] = {"import": round(T_IMPORT, 3), "tests": round(time.perf_counter() - t1, 3),
                   "total": round(time.perf_counter() - T0, 3)}
out["peak_rss_mib"] = round(peak_rss_mib(), 1)
json.dump(out, open(es.ROOT / "outputs" / "smoke_arch.json", "w"), indent=1)
print(json.dumps(out, indent=1))

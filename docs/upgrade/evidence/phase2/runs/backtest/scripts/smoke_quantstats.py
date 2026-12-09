"""Smoke test 4: quantstats 0.0.86 (Apache-2.0) metrics on the 12-month event-study trades vs in-house numbers.

Trades: bullish engulfing + RSI14<35, BTCUSDT 15m 2025-12..2026-11, non-overlapping, entry open[t+1], exit
close[t+4], fee 0.1% + slippage 0.05% per side, full equity per trade (compounded), daily returns 365/yr.
No benchmark is passed (quantstats would download one through yfinance).
"""
from __future__ import annotations

import json
import time
import warnings

T0 = time.perf_counter()
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import quantstats as qs  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
warnings.filterwarnings("ignore")

d = es.load_klines("BTCUSDT", "15m", es.months("2025-12", "2026-11"))
rsi = es.rsi_wilder(d["c"], 14)
sig = es.bullish_engulfing(d["o"], d["c"]) & (rsi < 35)
sig[:200] = False
idx = es.non_overlapping(np.flatnonzero(sig), 4)
res = es.outcomes(d, idx, 4, es.Costs(0.001, 0.0005))
exit_t = pd.to_datetime(d["t"][res["idx"] + 4] + 15 * 60_000, unit="ms")
trades = pd.Series(res["net"], index=exit_t)
days = pd.date_range("2025-12-01", "2026-11-30", freq="D")
daily = ((1 + trades).groupby(trades.index.normalize()).prod() - 1).reindex(days, fill_value=0.0)

t1 = time.perf_counter()
m = qs.reports.metrics(daily, mode="full", display=False, periods_per_year=365, compounded=True)
qs_vals = {
    "sharpe_365": float(qs.stats.sharpe(daily, periods=365)),
    "sharpe_default": float(qs.stats.sharpe(daily)),
    "max_drawdown": float(qs.stats.max_drawdown(daily)),
    "win_rate_days_nonzero": float(qs.stats.win_rate(daily)),
    "profit_factor_days": float(qs.stats.profit_factor(daily)),
    "comp_total_return": float(qs.stats.comp(daily)),
}
t_qs = time.perf_counter() - t1

eq = np.cumprod(1 + daily.to_numpy())
inhouse = {
    "sharpe_365": float(daily.mean() / daily.std(ddof=1) * np.sqrt(365)),
    "sharpe_252": float(daily.mean() / daily.std(ddof=1) * np.sqrt(252)),
    "max_drawdown": float((eq / np.maximum.accumulate(np.r_[1.0, eq])[1:] - 1).min()),
    "win_rate_trades": float((res["net"] > 0).mean()),
    "win_rate_days_nonzero": float((daily[daily != 0] > 0).mean()),
    "comp_total_return": float(eq[-1] - 1),
    "n_trades": int(len(res["net"])), "n_days_with_trades": int((daily != 0).sum()),
}
report = {"quantstats": qs.__version__, "pandas": pd.__version__, "qs": qs_vals, "inhouse": inhouse,
          "qs_metrics_rows": int(len(m)),
          "qs_metrics_head": {str(k): str(v) for k, v in m.iloc[:25, 0].items()},
          "timing_s": {"import": round(T_IMPORT, 3), "metrics": round(t_qs, 3), "total": round(time.perf_counter() - T0, 3)},
          "peak_rss_mib": round(peak_rss_mib(), 1)}
with open(es.ROOT / "outputs" / "smoke_quantstats.json", "w") as fh:
    json.dump(report, fh, indent=1)
print(json.dumps(report, indent=1))

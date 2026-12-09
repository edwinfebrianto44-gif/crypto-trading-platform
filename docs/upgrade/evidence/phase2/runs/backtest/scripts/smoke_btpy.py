"""Smoke test 2: same signal in backtesting.py 0.6.6 (AGPL-3.0), compared trade-by-trade with numpy.

backtesting.py fills market orders at the NEXT bar open; exit order placed at the close of t+N fills at
open[t+N+1]. One position at a time -> compare with es.non_overlapping(..., exit_mode="open_n1").
spread= is applied per fill (price*(1+spread) on buys, *(1-spread) on sells) = our slip_side.
"""
from __future__ import annotations

import json
import time
import warnings

T0 = time.perf_counter()
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import backtesting  # noqa: E402
from backtesting import Strategy  # noqa: E402
from backtesting.lib import FractionalBacktest  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
warnings.filterwarnings("ignore")
N, FEE, SLIP = 4, 0.001, 0.0005

d = es.load_klines("BTCUSDT", "15m", ["2026-10", "2026-11"])
df = pd.DataFrame({"Open": d["o"], "High": d["h"], "Low": d["l"], "Close": d["c"], "Volume": d["v"]},
                  index=pd.to_datetime(d["t"], unit="ms"))
rsi = es.rsi_wilder(d["c"], 14)
nov = d["t"] >= int(np.datetime64("2026-11-01T00:00", "ms").astype(np.int64))
SIG = es.bullish_engulfing(d["o"], d["c"]) & (rsi < 35) & nov


class EngulfRSI(Strategy):
    def init(self):
        self.sig = self.I(lambda: SIG.astype(float), name="signal", plot=False)
        self.entry_bar = None

    def next(self):
        i = len(self.data) - 1
        if self.position:
            if i - self.entry_bar >= N:
                self.position.close()  # fills at open[i+1]
        elif self.sig[-1] > 0:
            self.buy()  # fills at open[i+1]
            self.entry_bar = i


t1 = time.perf_counter()
bt = FractionalBacktest(df, EngulfRSI, cash=10_000, commission=FEE, spread=SLIP, finalize_trades=True)
stats = bt.run()
t_run = time.perf_counter() - t1
tr = stats["_trades"]

ref = es.outcomes(d, es.non_overlapping(np.flatnonzero(SIG), N), N, es.Costs(FEE, SLIP), exit_mode="open_n1")
bt_entry = tr["EntryPrice"].to_numpy()
bt_ret = tr["ReturnPct"].to_numpy()
same_n = len(tr) == len(ref["idx"])
cmp = {
    "n_trades_btpy": int(len(tr)), "n_trades_numpy": int(len(ref["idx"])), "same_n": bool(same_n),
    "entry_bars_equal": bool(same_n and np.array_equal(tr["EntryBar"].to_numpy(), ref["idx"] + 1)),
    "exit_bars_equal": bool(same_n and np.array_equal(tr["ExitBar"].to_numpy(), ref["idx"] + N + 1)),
    "max_abs_entry_px_diff": float(np.max(np.abs(bt_entry - ref["entry"] * (1 + SLIP)))) if same_n else None,
    "max_abs_return_diff_pp": float(np.max(np.abs(bt_ret - ref["net"] * (1 + FEE))) * 100) if same_n else None,
    # backtesting.py 0.6.6 applies `spread` only to the entry fill (trade.close() fills at the raw open):
    "max_abs_diff_pp_if_exit_unslipped": float(np.max(np.abs(
        bt_ret - ((ref["exit"] / (ref["entry"] * (1 + SLIP))) * (1 - FEE) - (1 + FEE)))) * 100) if same_n else None,
    "arith_mean_return_btpy_pct": float(bt_ret.mean() * 100),
    "win_rate_btpy_pct": float(stats["Win Rate [%]"]), "avg_trade_btpy_pct": float(stats["Avg. Trade [%]"]),
    "numpy_hit_pct": float((ref["net"] > 0).mean() * 100), "numpy_mean_net_pct": float(ref["net"].mean() * 100),
    "return_pct": float(stats["Return [%]"]), "max_dd_pct": float(stats["Max. Drawdown [%]"]),
    "commissions": float(stats.get("Commissions [$]", float("nan"))),
}
report = {"backtesting": backtesting.__version__, "pandas": pd.__version__, "numpy": np.__version__,
          "comparison": cmp,
          "timing_s": {"import": round(T_IMPORT, 3), "run": round(t_run, 3), "total": round(time.perf_counter() - T0, 3)},
          "peak_rss_mib": round(peak_rss_mib(), 1)}
with open(es.ROOT / "outputs" / "smoke_btpy.json", "w") as fh:
    json.dump(report, fh, indent=1)
print(json.dumps(report, indent=1))
print(stats.drop(["_strategy", "_equity_curve", "_trades"]).to_string())

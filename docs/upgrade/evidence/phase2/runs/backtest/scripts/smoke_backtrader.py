"""Smoke test 3: same signal in backtrader 1.9.78.123 (GPL-3.0), stdlib + backtrader only (no numpy).

Reads the raw Binance CSV (no header, microsecond timestamps) with GenericCSVData. Market orders fill at the
next bar open; exit after N bars via self.close() -> open[t+N+1]. Writes outputs/smoke_backtrader.json; the
trade-by-trade comparison with numpy is done by compare_backtrader.py.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
import warnings
import zipfile
from pathlib import Path

T0 = time.perf_counter()
import backtrader as bt  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
N, FEE, SLIP, RSI_MAX = 4, 0.001, 0.0005, 35.0
START = dt.datetime(2026, 11, 1)

csv_path = ROOT / "data" / "extracted" / "BTCUSDT-15m-2026-10_11.csv"
csv_path.parent.mkdir(exist_ok=True)
with open(csv_path, "w") as out:
    for mon in ("2026-10", "2026-11"):
        z = ROOT / f"data/data/spot/monthly/klines/BTCUSDT/15m/BTCUSDT-15m-{mon}.zip"
        with zipfile.ZipFile(z) as zf:
            out.write(zf.read(zf.namelist()[0]).decode())


def us_to_dt(s: str) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(s) / 1_000_000, dt.UTC).replace(tzinfo=None)


class EngulfRSI(bt.Strategy):
    def __init__(self):
        self.rsi = bt.indicators.RSI(self.data.close, period=14, safediv=True)
        self.entry_bar = None
        self.orders, self.signals = [], []

    def next(self):
        i = len(self) - 1
        if self.position:
            if i - self.entry_bar >= N:
                self.close()
            return
        o, c = self.data.open, self.data.close
        eng = c[-1] < o[-1] and c[0] > o[0] and o[0] <= c[-1] and c[0] >= o[-1] and (c[0] - o[0]) > (o[-1] - c[-1])
        if eng and self.rsi[0] < RSI_MAX and self.data.datetime.datetime(0) >= START:
            self.buy(size=0.1)
            self.entry_bar = i
            self.signals.append({"bar": i, "dt": self.data.datetime.datetime(0).isoformat(), "rsi": self.rsi[0]})

    def notify_order(self, order):
        if order.status == order.Completed:
            self.orders.append({"dt": bt.num2date(order.executed.dt).isoformat(), "buy": order.isbuy(),
                                "price": order.executed.price, "size": order.executed.size,
                                "comm": order.executed.comm, "bar": len(self) - 1})


t1 = time.perf_counter()
cerebro = bt.Cerebro(stdstats=False)
data = bt.feeds.GenericCSVData(dataname=str(csv_path), headers=False, dtformat=us_to_dt, datetime=0, open=1, high=2,
                               low=3, close=4, volume=5, openinterest=-1, time=-1,
                               timeframe=bt.TimeFrame.Minutes, compression=15)
cerebro.adddata(data)
cerebro.addstrategy(EngulfRSI)
cerebro.broker.setcash(100_000.0)
cerebro.broker.setcommission(commission=FEE)
cerebro.broker.set_slippage_perc(perc=SLIP, slip_open=True, slip_limit=True, slip_match=True, slip_out=False)
strat = cerebro.run()[0]
t_run = time.perf_counter() - t1

report = {"backtrader": bt.__version__, "python": sys.version.split()[0], "signals": strat.signals,
          "orders": strat.orders, "final_value": cerebro.broker.getvalue(),
          "timing_s": {"import": round(T_IMPORT, 3), "run": round(t_run, 3), "total": round(time.perf_counter() - T0, 3)},
          "peak_rss_mib": round(peak_rss_mib(), 1)}
with open(ROOT / "outputs" / "smoke_backtrader.json", "w") as fh:
    json.dump(report, fh, indent=1)
print(json.dumps({k: report[k] for k in ("backtrader", "python", "final_value", "timing_s", "peak_rss_mib")}))
print("signals", len(strat.signals), "orders", len(strat.orders))

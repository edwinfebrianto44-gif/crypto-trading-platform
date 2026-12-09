"""Smoke test 6: same signals in nautilus_trader 1.231.0 (LGPL-3.0) low-level BacktestEngine with 15m bars.

Bars must be timestamped at their CLOSE (ts_event); a market order submitted in on_bar fills at that bar's
close (bar-based matching). Signals are computed in numpy (same detector) and passed in by close time.
Exit: close after N bars. Fees: instrument taker fee (TestInstrumentProvider.btcusdt_binance, 0.1%).
"""
from __future__ import annotations

import json
import time
import traceback

T0 = time.perf_counter()
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import nautilus_trader  # noqa: E402
from nautilus_trader.backtest.engine import BacktestEngine  # noqa: E402
from nautilus_trader.backtest.models import FillModel  # noqa: E402
from nautilus_trader.config import BacktestEngineConfig, LoggingConfig, StrategyConfig  # noqa: E402
from nautilus_trader.model.currencies import USDT  # noqa: E402
from nautilus_trader.model.data import BarType  # noqa: E402
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide  # noqa: E402
from nautilus_trader.model.identifiers import TraderId, Venue  # noqa: E402
from nautilus_trader.model.objects import Money  # noqa: E402
from nautilus_trader.persistence.wranglers import BarDataWrangler  # noqa: E402
from nautilus_trader.test_kit.providers import TestInstrumentProvider  # noqa: E402
from nautilus_trader.trading.strategy import Strategy  # noqa: E402

import es_core as es  # noqa: E402
from memutil import peak_rss_mib  # noqa: E402

T_IMPORT = time.perf_counter() - T0
N = 4
d = es.load_klines("BTCUSDT", "15m", ["2026-10", "2026-11"])
rsi = es.rsi_wilder(d["c"], 14)
nov = d["t"] >= int(np.datetime64("2026-11-01T00:00", "ms").astype(np.int64))
idx_all = np.flatnonzero(es.bullish_engulfing(d["o"], d["c"]) & (rsi < 35) & nov)
close_ns = (d["t"] + 900_000) * 1_000_000  # bar close time in ns
SIGNAL_TS = set(int(x) for x in close_ns[idx_all])

instrument = TestInstrumentProvider.btcusdt_binance()
bar_type = BarType.from_str(f"{instrument.id}-15-MINUTE-LAST-EXTERNAL")
df = pd.DataFrame({"open": d["o"], "high": d["h"], "low": d["l"], "close": d["c"], "volume": d["v"]},
                  index=pd.to_datetime(close_ns, unit="ns", utc=True))


class Cfg(StrategyConfig, frozen=True):
    n: int = N


class EngulfRSI(Strategy):
    def __init__(self, config: Cfg):
        super().__init__(config)
        self.i = -1
        self.entry_i = None

    def on_start(self):
        self.subscribe_bars(bar_type)

    def on_bar(self, bar):
        self.i += 1
        flat = self.portfolio.is_flat(instrument.id)
        if not flat:
            if self.i - self.entry_i >= self.config.n:
                self.close_all_positions(instrument.id)
        elif bar.ts_event in SIGNAL_TS:
            order = self.order_factory.market(instrument_id=instrument.id, order_side=OrderSide.BUY,
                                              quantity=instrument.make_qty(0.1))
            self.submit_order(order)
            self.entry_i = self.i


report: dict = {"nautilus_trader": nautilus_trader.__version__}
try:
    t1 = time.perf_counter()
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId("BACKTESTER-001"),
                                                        logging=LoggingConfig(log_level="ERROR")))
    engine.add_venue(venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.CASH,
                     base_currency=None, starting_balances=[Money(1_000_000, USDT)],
                     fill_model=FillModel(prob_fill_on_limit=1.0, prob_slippage=0.0, random_seed=42))
    engine.add_instrument(instrument)
    engine.add_data(BarDataWrangler(bar_type, instrument).process(df))
    engine.add_strategy(EngulfRSI(Cfg()))
    engine.run()
    t_run = time.perf_counter() - t1
    fills = engine.trader.generate_order_fills_report()
    report["fills_columns"] = list(map(str, fills.columns))
    report["n_fills"] = int(len(fills))
    px = fills["avg_px"].astype(float).to_numpy()
    side = fills["side"].astype(str).to_numpy()
    buys, sells = px[side == "BUY"], px[side == "SELL"]
    ref_idx = es.non_overlapping(idx_all, N)
    k = min(len(buys), len(sells), len(ref_idx))
    report["n_buys"], report["n_sells"], report["n_ref_trades"] = int(len(buys)), int(len(sells)), int(len(ref_idx))
    if k:
        report["max_abs_buy_vs_close_t"] = float(np.max(np.abs(buys[:k] - d["c"][ref_idx[:k]])))
        report["max_abs_sell_vs_close_t_plus_n"] = float(np.max(np.abs(sells[:k] - d["c"][ref_idx[:k] + N])))
        f = instrument.taker_fee
        net = sells[:k] * (1 - float(f)) / (buys[:k] * (1 + float(f))) - 1
        report["taker_fee"] = str(f)
        report["hit"] = float((net > 0).mean())
        report["mean_net_pct"] = float(net.mean() * 100)
    try:
        commissions = fills["commissions"].astype(str).tolist()[:4] if "commissions" in fills.columns else None
        report["sample_commissions"] = commissions
    except Exception:  # noqa: BLE001
        pass
    report["timing_s"] = {"import": round(T_IMPORT, 3), "run": round(t_run, 3)}
    engine.dispose()
except Exception:  # noqa: BLE001
    report["error"] = traceback.format_exc()[-1500:]
report["total_s"] = round(time.perf_counter() - T0, 3)
report["peak_rss_mib"] = round(peak_rss_mib(), 1)
with open(es.ROOT / "outputs" / f"smoke_nautilus_{__import__('sys').platform}.json", "w") as fh:
    json.dump(report, fh, indent=1)
print(json.dumps(report, indent=1))

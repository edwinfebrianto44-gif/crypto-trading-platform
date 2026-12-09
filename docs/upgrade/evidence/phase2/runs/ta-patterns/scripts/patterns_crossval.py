"""Cross-validate own numpy pattern definitions against TA-Lib (bar by bar) and pandas-ta-classic (inside bar);
count own-only patterns (outside, tweezers); measure how often crypto candles gap (open != previous close);
show the effect of an explicit trend filter on Hammer / Hanging Man. Writes outputs/patterns_crossval.md"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pandas_ta_classic as ptc
import talib

import common
import own_ind as oi
import own_patterns as op

DATASETS = [("BTCUSDT 1h", ["BTCUSDT-1h-2026-10", "BTCUSDT-1h-2026-11"]), ("ETHUSDT 1h", ["ETHUSDT-1h-2026-11"]),
            ("SOLUSDT 1h", ["SOLUSDT-1h-2026-11"]), ("BNBUSDT 1h", ["BNBUSDT-1h-2026-11"]),
            ("XRPUSDT 1h", ["XRPUSDT-1h-2026-11"]), ("BTCUSDT 15m", ["BTCUSDT-15m-2026-11"]),
            ("BTCUSDT 5m", ["BTCUSDT-5m-2026-11"]), ("BTCUSDT 1m", ["BTCUSDT-1m-2026-11"])]
WARM = 12


def main() -> None:
    lines = ["# Own numpy patterns vs TA-Lib 0.8.4 (bars >= 12)", ""]
    for label, names in DATASETS:
        d = common.load(*names)
        o, h, l, c = d["open"], d["high"], d["low"], d["close"]
        own = op.all_patterns(o, h, l, c)
        parts = []
        pairs = [(fn, fn, {}) for fn in ("CDLDOJI", "CDLSPINNINGTOP", "CDLHAMMER", "CDLHANGINGMAN", "CDLSHOOTINGSTAR",
                                          "CDLINVERTEDHAMMER", "CDLENGULFING", "CDLPIERCING", "CDL3BLACKCROWS")]
        pairs += [("CDLMORNINGSTAR", "CDLMORNINGSTAR", {"penetration": 0.3}), ("CDLEVENINGSTAR", "CDLEVENINGSTAR", {"penetration": 0.3}),
                  ("CDLDARKCLOUDCOVER", "CDLDARKCLOUDCOVER", {"penetration": 0.5}),
                  ("3WS_SIMPLIFIED", "CDL3WHITESOLDIERS", {}), ("RF3_SIMPLIFIED", "CDLRISEFALL3METHODS", {})]
        for mine, fn, kw in pairs:
            t = getattr(talib, fn)(o, h, l, c, **kw)
            dis = int(np.count_nonzero(own[mine][WARM:] != t[WARM:]))
            parts.append(f"{mine} talib={int(np.count_nonzero(t))} own={int(np.count_nonzero(own[mine]))} disagree={dis}")
        df = pd.DataFrame({"open": o, "high": h, "low": l, "close": c})
        pin = ptc.cdl_inside(df["open"], df["high"], df["low"], df["close"]).fillna(0).to_numpy()
        dis_in = int(np.count_nonzero((pin != 0) != (own["INSIDE"] != 0)))
        n = len(c)
        gap = np.abs(o[1:] - c[:-1])
        atr = oi.atr(h, l, c, 14)
        rel = gap / atr[:-1]
        trend = op.trend_filter(c, atr)
        ham, hang = own["CDLHAMMER"] != 0, own["CDLHANGINGMAN"] != 0
        lines.append(f"## {label} ({n} bars)")
        lines.append("- " + "; ".join(parts))
        lines.append(f"- inside bar own={int(np.count_nonzero(own['INSIDE']))} vs pandas-ta-classic cdl_inside={int(np.count_nonzero(pin))} disagree={dis_in}")
        lines.append(f"- outside bar own={int(np.count_nonzero(own['OUTSIDE']))}; tweezer bottom={int(np.count_nonzero(own['TWEEZERBOTTOM']))}, "
                     f"tweezer top={int(np.count_nonzero(own['TWEEZERTOP']))} (tol {op.TWEEZER_TOL} x ATR14)")
        lines.append(f"- gaps: open != prev close on {100 * np.mean(gap > 0):.1f}% of bars; |gap| > 0.1 ATR on "
                     f"{100 * np.nanmean(rel > 0.1):.2f}%; median |gap|/ATR = {np.nanmedian(rel):.4f}")
        lines.append(f"- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw={int(ham.sum())}, with prior down={int((ham & (trend == -1)).sum())}; "
                     f"Hanging Man raw={int(hang.sum())}, with prior up={int((hang & (trend == 1)).sum())}; same bar both={int((ham & hang).sum())}")
        lines.append("")
    md = "\n".join(lines)
    (common.OUT / "patterns_crossval.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()

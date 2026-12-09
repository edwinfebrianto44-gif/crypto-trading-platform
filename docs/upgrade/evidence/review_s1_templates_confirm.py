"""Scratch checks for the review of ec36261..67df851 (read-only use of the app package).

1. Price movement messages: is the cross-check (PRICE DIVERGENCE / no source) rendered?
2. confirm_price with the containing higher-timeframe candle: self-confirmation cases.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "backend"))

from app.analysis.detectors import Bar, confirming_candle  # noqa: E402
from app.analysis.gate import confirm_price  # noqa: E402
from app.market.timeframes import MINUTE_MS, Timeframe  # noqa: E402
from app.notifier.messages import NotificationKind, NotificationRequest  # noqa: E402
from app.notifier.templates import render  # noqa: E402

NOW = datetime(2026, 12, 9, 2, 0, tzinfo=UTC)

divergent = {
    "sources": {"okx": {"ts": NOW.isoformat(), "deviation_bps": 82.0, "threshold_bps": 50.0, "divergent": True}},
    "divergent": ["okx"],
    "available": True,
    "downgraded_from": "EXTREME",
}
no_source = {"sources": {}, "divergent": [], "available": False}

for label, cross in (("divergent", divergent), ("no source", no_source)):
    alert = {
        "alert_id": "x",
        "asset": "BTC",
        "direction": "down",
        "severity": "HIGH",
        "metrics": {
            "pair": "BTC/USDT",
            "exchange": "binance",
            "move_pct": -2.35,
            "z": -6.8,
            "sigma_pct": 0.35,
            "prev_close": 47842.68,
            "close": 46718.38,
        },
        "confirmation": {"by": "higher_timeframe", "timeframe": "1h", "same_direction": True, "cross_check": cross},
    }
    data = {
        "timeframe": "15m",
        "candle_open_time": (NOW - timedelta(minutes=15)).isoformat(),
        "severity": "HIGH",
        "alerts": [alert],
    }
    text = render(NotificationRequest(kind=NotificationKind.PRICE_MOVEMENT, data=data), produced_at=NOW)
    print(f"--- price_movement, cross_check={label}")
    print(text)
    print("contains 'DIVERGENCE':", "DIVERGENCE" in text, "| contains 'Cek silang':", "Cek silang" in text)
    vol = dict(alert)
    vol["metrics"] = {"pair": "BTC/USDT", "exchange": "binance", "volume": 500.0, "z": 7.5, "ratio": 9.0, "samples": 200}
    vol["confirmation"] = {"by": "price", "cross_check": cross}
    vdata = {**data, "alerts": [vol]}
    vtext = render(NotificationRequest(kind=NotificationKind.VOLUME_ANOMALY, data=vdata), produced_at=NOW)
    print("volume_anomaly same cross_check contains 'DIVERGENCE':", "DIVERGENCE" in vtext,
          "| 'Cek silang':", "Cek silang" in vtext)

print()
print("=== confirm_price with the containing candle ===")
t15 = 1_796_000_400_000 // (15 * MINUTE_MS) * (15 * MINUTE_MS)
# Case A: 5m candle is the LAST 5m of its 15m candle -> 15m close == 5m close.
last5 = t15 + 10 * MINUTE_MS
tf, open_ = confirming_candle(Timeframe.M5, last5)
print("last 5m of 15m: confirming", tf.value, "open offset min =", (open_ - last5) / MINUTE_MS,
      "closes at the same time:", open_ + tf.duration_ms == last5 + Timeframe.M5.duration_ms)
prev_close, close = 100.0, 101.0  # +1% 5m move (alert 'up')
for higher_open, higher_close, what in (
    (99.0, 101.0, "15m opened lower, close == 5m close"),
    (101.5, 101.0, "15m opened above and closed down, close == 5m close"),
):
    r = confirm_price("up", prev_close, close, Bar(t15, higher_open, higher_close, 1.0), "15m")
    print(f"  {what}: confirmed={r.confirmed} retained={r.details['retained_share']:.2f} same_dir={r.details['same_direction']}")

# Case B: 5m candle is the FIRST 5m of its 15m: 15m open == 5m open ~= prev close.
print("first 5m of 15m (15m open = 100.0, i.e. the base move is inside the 15m candle):")
for higher_close in (100.05, 100.10, 100.30, 99.95):
    r = confirm_price("up", prev_close, close, Bar(t15, 100.0, higher_close, 1.0), "15m")
    print(f"  15m close {higher_close}: retained={r.details['retained_share']:.2f} "
          f"same_dir={r.details['same_direction']} -> confirmed={r.confirmed}")

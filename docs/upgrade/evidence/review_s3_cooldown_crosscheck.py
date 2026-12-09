"""Scratch checks for the review of ec36261..67df851 (repository code imported, not modified).

1. One move, three timeframes: decision times come from confirming_candle(); the gate's cooldown is
   measured between decisions. Does the cooldown hold the later timeframes back?
2. CoinGecko aggregate lag vs a live Binance mid during a fast move: deviation against the 100 bps minimum.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "backend"))

from app.analysis.detectors import confirming_candle  # noqa: E402
from app.analysis.gate import COOLDOWN_S, LastPush, decide  # noqa: E402
from app.market.crosscheck import make_check  # noqa: E402
from app.market.price_checker import COINGECKO_MAX_AGE_S  # noqa: E402
from app.market.timeframes import Timeframe  # noqa: E402

move_open = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)  # the crash starts in the 03:00 candles
ms = int(move_open.timestamp() * 1000)
print("=== one move, three base timeframes (shadow mode, budget not exhausted) ===")
last: LastPush | None = None
for timeframe, severity in ((Timeframe.M5, "EXTREME"), (Timeframe.M15, "EXTREME"), (Timeframe.H1, "HIGH")):
    confirm_tf, confirm_open = confirming_candle(timeframe, ms)
    decided = datetime.fromtimestamp((confirm_open + confirm_tf.duration_ms) / 1000, UTC) + timedelta(seconds=30)
    gate = decide(severity, now=decided, last=last, sent_last_hour=0, max_push_per_hour=6, shadow_mode=True)
    gap = "" if last is None else f", {(decided - last.decided_at).total_seconds() / 60:.0f} min after the previous push (cooldown {COOLDOWN_S[last.severity] / 60:.0f} min)"
    print(f"{timeframe.value:>3} candle 03:00 {severity:<7} decided {decided:%H:%M:%S} -> {gate.status}{gap}")
    if gate.status in ("SENT", "SHADOW"):
        last = LastPush(severity, decided)

print()
print(f"=== CoinGecko lag (accepted up to {COINGECKO_MAX_AGE_S:.0f} s) during a linear move ===")
for move_pct_per_5min in (2.0, 3.0, 4.0):
    for lag_s in (60, 100, 300, 600):
        binance_now = 100.0
        drift = move_pct_per_5min / 100 * lag_s / 300  # price change during the lag
        gecko_then = binance_now * (1 + drift)  # falling market: the stale aggregate is higher
        check = make_check(1, source="coingecko", ts=move_open, price=gecko_then, reference_price=binance_now,
                           typical_spread_bps=0.01)
        print(f"  move {move_pct_per_5min:.0f}%/5min, aggregate {lag_s:>3}s old: deviation {check.deviation_bps:6.1f} bps"
              f" threshold {check.threshold_bps:.0f} -> divergent={check.divergent}")

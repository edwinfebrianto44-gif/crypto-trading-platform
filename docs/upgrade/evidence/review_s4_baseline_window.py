"""Replicates the WHERE/pos filter of app.repositories.alerts.volume_baseline in Python (no database).

Counts how many candles per timeframe enter the baseline and whether the current week is excluded.
"""

from __future__ import annotations

import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "backend"))

from app.analysis.detectors import BASELINE_WEEKS, MIN_BASELINE, baseline_window_ms  # noqa: E402
from app.market.timeframes import WEEK_MS, Timeframe  # noqa: E402

BASE = 1_796_000_000_000 // 3_600_000 * 3_600_000

for tf in (Timeframe.M5, Timeframe.M15, Timeframe.H1):
    AT = BASE  # an open time aligned to every one of these timeframes
    window = baseline_window_ms(tf)
    start, end = AT - BASELINE_WEEKS * WEEK_MS - window, AT - window
    picked = []
    t = AT - 9 * WEEK_MS
    t -= t % tf.duration_ms
    while t <= AT:
        if start <= t < end:
            pos = (AT - t) % WEEK_MS
            if pos <= window or pos >= WEEK_MS - window:
                picked.append(t)
        t += tf.duration_ms
    weeks = sorted({round((AT - p) / WEEK_MS) for p in picked})
    print(f"{tf.value:>3}: {len(picked)} samples (min {MIN_BASELINE}), weeks back {weeks[0]}..{weeks[-1]}, "
          f"newest {(AT - max(picked)) / 3_600_000:.2f} h before the candle")

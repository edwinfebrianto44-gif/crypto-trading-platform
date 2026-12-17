"""Price reaction around a news item (SPEC §B.1 step 6), from Binance 1m candles.

``minutes``: ``(open_time_ms, close, volume)`` per 1m candle. The price at a moment t is the close of the
last candle that closed at or before t (open time + 1 min <= t), at most ``MAX_STALENESS_MIN`` minutes old;
otherwise the value is None. Returns are fractions (0.005 = 0.5 %).
"""

from __future__ import annotations

import statistics
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime

MINUTE_MS = 60_000
MAX_STALENESS_MIN = 5
WINDOW_MIN = 15
BASELINE_WINDOWS = 96  # 15-min windows in the 24 h before t0
MIN_BASELINE_WINDOWS = 48  # complete windows needed for a median
MOVED_BEFORE_MIN_ABS = 0.005  # |r_m15| >= 0.5 %
FALLBACK_ASSET = "BTC"


@dataclass(frozen=True, slots=True)
class Reaction:
    asset: str
    r_m15: float | None
    r_p15: float | None
    r_p1h: float | None
    r_p4h: float | None
    volume_ratio: float | None
    moved_before: bool | None


def reaction_t0(published_at: datetime | None, first_seen_at: datetime) -> datetime:
    """t0 = ``published_at`` when known and not after ``first_seen_at``, else ``first_seen_at``."""
    if published_at is not None and published_at <= first_seen_at:
        return published_at
    return first_seen_at


def reaction_assets(assets: Sequence[str], usdt_markets: Collection[str]) -> tuple[str, ...]:
    """The item's assets that have a Binance USDT market (base symbols), else BTC."""
    chosen = tuple(asset for asset in assets if asset in usdt_markets)
    return chosen or (FALLBACK_ASSET,)


def _price_at(closes: dict[int, float], t_ms: int) -> float | None:
    last_open = (t_ms // MINUTE_MS) * MINUTE_MS - MINUTE_MS
    for step in range(MAX_STALENESS_MIN):
        close = closes.get(last_open - step * MINUTE_MS)
        if close is not None:
            return close
    return None


def _ret(start: float | None, end: float | None) -> float | None:
    if start is None or end is None or start <= 0:
        return None
    return end / start - 1.0


def _window_volume(volumes: dict[int, float], start_ms: int) -> float | None:
    """Volume of the 15 candles opening at ``start_ms`` onwards; None when any is missing."""
    total = 0.0
    for step in range(WINDOW_MIN):
        volume = volumes.get(start_ms + step * MINUTE_MS)
        if volume is None:
            return None
        total += volume
    return total


def price_reaction(asset: str, minutes: Sequence[tuple[int, float, float]], t0_ms: int) -> Reaction:
    closes = {int(open_ms): float(close) for open_ms, close, _ in minutes}
    volumes = {int(open_ms): float(volume) for open_ms, _, volume in minutes}
    p0 = _price_at(closes, t0_ms)
    r_m15 = _ret(_price_at(closes, t0_ms - WINDOW_MIN * MINUTE_MS), p0)
    r_p15 = _ret(p0, _price_at(closes, t0_ms + WINDOW_MIN * MINUTE_MS))
    r_p1h = _ret(p0, _price_at(closes, t0_ms + 60 * MINUTE_MS))
    r_p4h = _ret(p0, _price_at(closes, t0_ms + 240 * MINUTE_MS))

    t0_minute = (t0_ms // MINUTE_MS) * MINUTE_MS
    after = _window_volume(volumes, t0_minute)
    baseline = [
        volume
        for k in range(1, BASELINE_WINDOWS + 1)
        if (volume := _window_volume(volumes, t0_minute - k * WINDOW_MIN * MINUTE_MS)) is not None
    ]
    volume_ratio: float | None = None
    if after is not None and len(baseline) >= MIN_BASELINE_WINDOWS:
        median = statistics.median(baseline)
        volume_ratio = after / median if median > 0 else None

    moved_before: bool | None = None
    if r_m15 is not None and r_p15 is not None:
        moved_before = abs(r_m15) >= MOVED_BEFORE_MIN_ABS and abs(r_m15) > abs(r_p15)
    return Reaction(
        asset=asset,
        r_m15=r_m15,
        r_p15=r_p15,
        r_p1h=r_p1h,
        r_p4h=r_p4h,
        volume_ratio=volume_ratio,
        moved_before=moved_before,
    )

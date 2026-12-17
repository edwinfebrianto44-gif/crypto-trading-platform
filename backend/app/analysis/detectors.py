"""Deterministic detectors for alerts #2 (significant price movement) and #3 (volume anomaly).

Thresholds are relative to the asset's own behaviour (blueprint §1.5, §6A), plus a minimum move so that a
quiet market cannot alert on a small absolute change. All numbers are starting values to be calibrated
from shadow mode data.

Price movement: log return of the closed candle divided by the EWMA volatility (lambda 0.94) of the returns
before it. Volume anomaly: robust z of the *log* volume, ``(ln v - median) / (1.4826 * MAD)``, against
candles at the same time of the week (+-1 hour) over the previous 8 weeks, so normal weekly patterns (quiet
weekends, busy US open) do not look anomalous, plus a minimum ratio to the median. Volume is heavy-tailed:
on raw volume the same rule flagged several candles per hour as "HIGH" (a 30-day replay on 2026-12-08 gave
about 43 pushes per day); on log volume it gives about 1.3.

Every detector returns ``None`` when it has too little data; it never fills in defaults.
"""

from __future__ import annotations

import itertools
import math
import statistics
from dataclasses import dataclass
from typing import Any

from app.market.timeframes import HOUR_MS, WEEK_MS, Timeframe, floor_open_time

# Stored in every alert's metrics. 1 (no field): raw-volume z, until 2026-12-09. 2: log-volume z. 3: price
# moves are confirmed by the first higher-timeframe candle that closes after the base candle (R3).
DETECTOR_VERSION = 3
EWMA_LAMBDA = 0.94
MIN_RETURNS = 200
SEED_RETURNS = 30
MIN_BASELINE = 20
BASELINE_WEEKS = 8
MAD_SCALE = 1.4826

# Base timeframes and the timeframe whose candle confirms a price move (blueprint §7 step 4). 1h is confirmed
# by the next 1h candle, because waiting for the 4h close could take three hours.
CONFIRMING_TIMEFRAME: dict[Timeframe, Timeframe] = {
    Timeframe.M5: Timeframe.M15,
    Timeframe.M15: Timeframe.H1,
    Timeframe.H1: Timeframe.H1,
}
BASE_TIMEFRAMES: tuple[Timeframe, ...] = tuple(CONFIRMING_TIMEFRAME)


def confirming_candle(timeframe: Timeframe, open_time_ms: int) -> tuple[Timeframe, int]:
    """Timeframe and open time of the candle whose close confirms a price move on this candle.

    It is the first higher-timeframe candle that closes strictly after the base candle (R3): the containing
    candle while the base candle is not its last part, otherwise the next one. A containing candle that closes
    together with the base candle closes at the same price and would confirm any move.
    """
    higher = CONFIRMING_TIMEFRAME[timeframe]
    base_close = open_time_ms + timeframe.duration_ms
    open_ = floor_open_time(open_time_ms, higher)
    if open_ + higher.duration_ms <= base_close:
        open_ += higher.duration_ms
    return higher, open_


# Minimum absolute move per base timeframe, in percent.
PRICE_FLOOR_PCT: dict[Timeframe, float] = {Timeframe.M5: 0.75, Timeframe.M15: 1.0, Timeframe.H1: 1.5}
PRICE_Z_LEVELS = (("EXTREME", 6.0), ("HIGH", 4.5), ("MODERATE", 3.0))
VOLUME_Z_LEVELS = (("HIGH", 7.0), ("MODERATE", 4.0))
VOLUME_MIN_RATIO = 3.0
# A volume spike counts as confirmed by price when the same candle moved at least this many sigmas.
PRICE_CONFIRMS_VOLUME_Z = 3.0
VOLUME_PERSISTS_Z = 3.0
RETAINED_SHARE = 0.5


@dataclass(frozen=True, slots=True)
class Bar:
    open_time: int
    open: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class Detection:
    kind: str  # "price_movement" or "volume_anomaly"
    direction: str  # "up" or "down"
    severity: str
    metrics: dict[str, Any]


def _level(z: float, levels: tuple[tuple[str, float], ...]) -> str | None:
    for name, threshold in levels:
        if abs(z) >= threshold:
            return name
    return None


def ewma_sigma(returns: list[float], lam: float = EWMA_LAMBDA) -> float:
    """RiskMetrics EWMA volatility, seeded with the mean square of the first returns."""
    seed = returns[:SEED_RETURNS]
    variance = math.fsum(r * r for r in seed) / len(seed)
    for r in returns[len(seed) :]:
        variance = lam * variance + (1 - lam) * r * r
    return math.sqrt(variance)


def return_z(bars: list[Bar], timeframe: Timeframe) -> dict[str, float] | None:
    """Return statistics of the last bar against the volatility of the bars before it.

    ``bars`` must be consecutive closed candles, oldest first. ``None`` if there are holes or too few bars.
    """
    if len(bars) < MIN_RETURNS + 2:
        return None
    step = timeframe.duration_ms
    if any(b.open_time - a.open_time != step for a, b in itertools.pairwise(bars)):
        return None
    closes = [b.close for b in bars]
    returns = [math.log(b / a) for a, b in itertools.pairwise(closes)]
    sigma = ewma_sigma(returns[:-1])
    if sigma <= 0:
        return None
    last = returns[-1]
    return {
        "z": last / sigma,
        "sigma_pct": sigma * 100,
        "move_pct": (closes[-1] / closes[-2] - 1) * 100,
        "prev_close": closes[-2],
        "close": closes[-1],
        "history_bars": float(len(returns)),
    }


def detect_price_movement(bars: list[Bar], timeframe: Timeframe) -> Detection | None:
    stats = return_z(bars, timeframe)
    if stats is None:
        return None
    severity = _level(stats["z"], PRICE_Z_LEVELS)
    if severity is None or abs(stats["move_pct"]) < PRICE_FLOOR_PCT[timeframe]:
        return None
    return Detection(
        kind="price_movement",
        direction="up" if stats["z"] > 0 else "down",
        severity=severity,
        metrics={**stats, "floor_pct": PRICE_FLOOR_PCT[timeframe], "detector_version": DETECTOR_VERSION},
    )


def baseline_window_ms(timeframe: Timeframe) -> int:
    """Half-width of the same-time-of-week window used for the volume baseline."""
    return max(HOUR_MS, timeframe.duration_ms)


def week_distance_ms(a_ms: int, b_ms: int) -> int:
    """Distance between two moments' positions in the week (0 .. half a week)."""
    diff = (a_ms - b_ms) % WEEK_MS
    return min(diff, WEEK_MS - diff)


def robust_z(value: float, baseline: list[float]) -> dict[str, float | None] | None:
    if len(baseline) < MIN_BASELINE:
        return None
    median = statistics.median(baseline)
    mad = statistics.median(abs(v - median) for v in baseline)
    scale = MAD_SCALE * mad
    if scale <= 0:
        return None
    return {
        "z": (value - median) / scale,
        "median": median,
        "mad": mad,
        "ratio": value / median if median > 0 else None,
        "samples": float(len(baseline)),
    }


def log_volume_z(value: float, baseline: list[float]) -> dict[str, float | None] | None:
    """Robust z of ``ln(value)`` against the log of the baseline volumes (zero volumes are left out).

    ``median`` is reported in volume units (the exponential of the median log volume).
    """
    logs = [math.log(v) for v in baseline if v > 0]
    if value <= 0 or len(logs) < MIN_BASELINE:
        return None
    stats = robust_z(math.log(value), logs)
    if stats is None:
        return None
    median = math.exp(float(stats["median"] or 0.0))
    return {
        "z": stats["z"],
        "median": median,
        "mad_log": stats["mad"],
        "ratio": value / median,
        "samples": stats["samples"],
    }


def detect_volume_anomaly(
    bar: Bar, baseline: list[float], *, price_z: float | None, move_pct: float | None
) -> Detection | None:
    stats = log_volume_z(bar.volume, baseline)
    if stats is None:
        return None
    z = float(stats["z"] or 0.0)
    severity = _level(z, VOLUME_Z_LEVELS)
    # Only unusually high volume is an anomaly worth reporting; a quiet candle is not.
    if severity is None or z <= 0 or float(stats["ratio"] or 0.0) < VOLUME_MIN_RATIO:
        return None
    metrics: dict[str, Any] = {
        **stats,
        "volume": bar.volume,
        "open": bar.open,
        "close": bar.close,
        "detector_version": DETECTOR_VERSION,
    }
    if price_z is not None:
        metrics["price_z"] = price_z
    if move_pct is not None:
        metrics["move_pct"] = move_pct
    return Detection(
        kind="volume_anomaly",
        direction="up" if bar.close >= bar.open else "down",
        severity=severity,
        metrics=metrics,
    )

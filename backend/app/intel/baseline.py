"""Same-hour mention baselines and z-scores (M10, SPEC §B.9).

The baseline of a bucket that starts in clock hour H (UTC; WIB is a whole-hour offset, so the hours are the
same) is the set of buckets that start in hour H on each of the previous ``days`` days: with 15-minute
buckets 4 x 7 = 28 samples, of which at least ``min_samples`` must exist. Missing buckets (no data) are
skipped, never read as zero. Mean and sample standard deviation (n - 1).

``z = (x - mean) / max(std, floor)``: the floor of 1.0 keeps a quiet asset (std below one mention) from
turning one extra mention into a large z. About 7 days of data are needed before any z exists.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from datetime import UTC, datetime


def _utc(moment: datetime, what: str) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware, not {moment.isoformat()}")
    return moment.astimezone(UTC)


def _hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


def same_hour_baseline(
    history: Sequence[tuple[datetime, int]], bucket: datetime, *, days: int = 7, min_samples: int = 20
) -> tuple[float, float] | None:
    """(mean, sample std) of the mentions in ``history`` (bucket start, mentions) that start in the clock
    hour of ``bucket`` on each of the ``days`` previous days; None with fewer than ``min_samples`` of them.

    Rows of other hours, of the bucket's own day and of later days are ignored. Raises ValueError for naive
    datetimes, negative counts, a bucket listed twice, ``days`` below 1 or ``min_samples`` below 2.
    """
    if days < 1:
        raise ValueError(f"days must be at least 1, not {days}")
    if min_samples < 2:
        raise ValueError(
            f"min_samples must be at least 2 (a standard deviation needs two), not {min_samples}"
        )
    hour = _hour(_utc(bucket, "bucket"))
    seen: set[datetime] = set()
    samples: list[int] = []
    for moment, mentions in history:
        start = _utc(moment, "history bucket")
        if start in seen:
            raise ValueError(f"bucket {start.isoformat()} is listed twice")
        seen.add(start)
        if mentions < 0:
            raise ValueError(f"mentions must not be negative: {mentions} at {start.isoformat()}")
        offset = hour - _hour(start)
        if offset.seconds == 0 and offset.microseconds == 0 and 1 <= offset.days <= days:
            samples.append(mentions)
    if len(samples) < min_samples:
        return None
    return statistics.fmean(samples), statistics.stdev(samples)


def z_score(x: float, mean: float, std: float, *, floor: float = 1.0) -> float:
    """``(x - mean) / max(std, floor)``. Raises ValueError for a floor that is not positive, a negative std
    or a value that is not finite."""
    if not (math.isfinite(floor) and floor > 0):
        raise ValueError(f"floor must be positive and finite, not {floor}")
    if not all(math.isfinite(value) for value in (x, mean, std)):
        raise ValueError(f"z_score needs finite values, not x={x}, mean={mean}, std={std}")
    if std < 0:
        raise ValueError(f"std must not be negative, not {std}")
    return (x - mean) / max(std, floor)

"""Same-hour mention baselines and z-scores with the std floor (M10)."""

from __future__ import annotations

import statistics
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.intel.baseline import same_hour_baseline, z_score

BUCKET = datetime(2026, 12, 15, 14, 30, tzinfo=UTC)  # a bucket in clock hour 14 UTC
WIB = timezone(timedelta(hours=7))


def _same_hour_history(days: int = 7) -> list[tuple[datetime, int]]:
    """Four 15-minute buckets of hour 14 on each previous day, mentions 10 + day + quarter."""
    return [
        (datetime(2026, 12, 15, 14, 15 * quarter, tzinfo=UTC) - timedelta(days=day), 10 + day + quarter)
        for day in range(1, days + 1)
        for quarter in range(4)
    ]


def test_baseline_uses_the_same_hour_of_the_previous_seven_days() -> None:
    history = _same_hour_history()
    noise = [
        (datetime(2026, 12, 15, 14, 0, tzinfo=UTC), 1000),  # the bucket's own day
        (datetime(2026, 12, 15, 13, 45, tzinfo=UTC) - timedelta(days=1), 1000),  # another hour
        (datetime(2026, 12, 14, 15, 0, tzinfo=UTC), 1000),
        (datetime(2026, 12, 15, 14, 0, tzinfo=UTC) - timedelta(days=8), 1000),  # 8 days ago
        (datetime(2026, 12, 16, 14, 0, tzinfo=UTC), 1000),  # a later day
    ]
    samples = [mentions for _, mentions in history]
    assert len(samples) == 28
    result = same_hour_baseline(history + noise, BUCKET)
    assert result is not None
    mean, std = result
    assert mean == pytest.approx(statistics.fmean(samples))
    assert std == pytest.approx(statistics.stdev(samples))  # sample std (n - 1)


def test_baseline_needs_twenty_samples() -> None:
    history = _same_hour_history()
    assert same_hour_baseline(history[:19], BUCKET) is None
    assert same_hour_baseline(history[:20], BUCKET) is not None
    assert same_hour_baseline([], BUCKET) is None
    assert same_hour_baseline(history[:8], BUCKET, days=2, min_samples=8) is not None
    assert same_hour_baseline(history, BUCKET, days=2, min_samples=9) is None  # only 8 within 2 days


def test_baseline_any_timezone_and_bucket_minute() -> None:
    history = [(moment.astimezone(WIB), mentions) for moment, mentions in _same_hour_history()]
    expected = same_hour_baseline(_same_hour_history(), BUCKET)
    assert same_hour_baseline(history, datetime(2026, 12, 15, 21, 0, tzinfo=WIB)) == expected
    assert same_hour_baseline(history, BUCKET.replace(minute=45)) == expected


def test_baseline_rejects_bad_input() -> None:
    history = _same_hour_history()
    with pytest.raises(ValueError, match="bucket must be timezone-aware"):
        same_hour_baseline(history, BUCKET.replace(tzinfo=None))
    with pytest.raises(ValueError, match="history bucket must be timezone-aware"):
        same_hour_baseline([(BUCKET.replace(tzinfo=None), 1)], BUCKET)
    with pytest.raises(ValueError, match="listed twice"):
        same_hour_baseline([*history, history[0]], BUCKET)  # a bucket listed twice
    with pytest.raises(ValueError, match="must not be negative"):
        same_hour_baseline([(history[0][0], -1)], BUCKET)
    with pytest.raises(ValueError, match="days must be at least 1"):
        same_hour_baseline(history, BUCKET, days=0)
    with pytest.raises(ValueError, match="min_samples must be at least 2"):
        same_hour_baseline(history, BUCKET, min_samples=1)


@pytest.mark.parametrize(
    ("x", "mean", "std", "floor", "expected"),
    [
        (10, 4.0, 2.0, 1.0, 3.0),
        (5, 2.0, 0.5, 1.0, 3.0),  # std below the floor: divided by 1.0
        (5, 2.0, 0.0, 1.0, 3.0),
        (2, 2.0, 0.0, 1.0, 0.0),
        (0, 3.0, 1.5, 1.0, -2.0),
        (8, 2.0, 1.0, 2.0, 3.0),  # custom floor
    ],
)
def test_z_score_with_floor(x: int, mean: float, std: float, floor: float, expected: float) -> None:
    assert z_score(x, mean, std, floor=floor) == pytest.approx(expected)


def test_z_score_defaults_and_errors() -> None:
    assert z_score(4, 1.0, 0.1) == pytest.approx(3.0)
    for kwargs in ({"floor": 0.0}, {"floor": float("nan")}):
        with pytest.raises(ValueError, match="floor must be positive"):
            z_score(1, 0.0, 1.0, **kwargs)
    with pytest.raises(ValueError, match="std must not be negative"):
        z_score(1, 0.0, -1.0)
    with pytest.raises(ValueError, match="finite values"):
        z_score(1, float("inf"), 1.0)

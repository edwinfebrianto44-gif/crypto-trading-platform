"""Pure parts of the Jetstream runtime (app.intel.stream): duty-cycle schedule, resume cursor, rows."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from app.core.clock import FakeClock
from app.intel import stream
from app.intel.jetstream import Post
from app.intel.mentions import BucketCount, BucketCounter
from app.intel.stream import (
    BUCKET_US,
    FLUSH_GRACE_US,
    MAX_REPLAY_US,
    RESUME_REWIND_US,
    US,
    baseline_min_samples,
    complete_buckets_per_hour,
    duty_window,
    metric_rows,
    next_window_s,
    resume_cursor,
    store_counts,
)
from app.repositories.community import CommunityMetric

HOUR = datetime(2026, 12, 15, 10, tzinfo=UTC)
HOUR_S = HOUR.timestamp()
HOUR_US = int(HOUR_S) * US


class FakeRepository:
    def __init__(self, history: Mapping[str, Sequence[tuple[datetime, int]]] | None = None) -> None:
        self.stored: list[CommunityMetric] = []
        self._history = dict(history or {})
        self.history_calls: list[tuple[datetime, list[str]]] = []
        self.fail = 0

    async def history(
        self, bucket: datetime, assets: Sequence[str]
    ) -> Mapping[str, Sequence[tuple[datetime, int]]]:
        self.history_calls.append((bucket, list(assets)))
        return {asset: self._history[asset] for asset in assets if asset in self._history}

    async def insert(self, rows: Sequence[CommunityMetric]) -> int:
        if self.fail:
            self.fail -= 1
            raise ConnectionError("database down")
        known = {(row.bucket, row.asset_symbol) for row in self.stored}
        new = [row for row in rows if (row.bucket, row.asset_symbol) not in known]
        self.stored.extend(new)
        return len(new)


def same_hour_history(bucket: datetime, values: Sequence[int]) -> list[tuple[datetime, int]]:
    """Same-hour buckets of the 7 previous days, four per day, with the given mentions."""
    hour = bucket.replace(minute=0)
    starts = [hour - timedelta(days=day, minutes=-15 * q) for day in range(1, 8) for q in range(4)]
    return list(zip(starts, values, strict=False))


def post(n: int, time_us: int, text: str, *, did: str | None = None) -> Post:
    author = did or f"did:plc:author{n:04d}"
    return Post(
        did=author, uri=f"at://{author}/app.bsky.feed.post/r{n}", text=text, time_us=time_us, link_only=False
    )


# --- duty cycle ----------------------------------------------------------------------------------------


def test_full_duty_cycle_is_always_connected() -> None:
    for offset in (0, 899, 1800, 3599.9):
        assert duty_window(HOUR_S + offset, 1.0) == (-math.inf, math.inf)


def test_half_duty_cycle_connects_for_the_first_half_hour() -> None:
    assert duty_window(HOUR_S, 0.5) == (HOUR_S, HOUR_S + 1800)
    assert duty_window(HOUR_S + 1799.5, 0.5) == (HOUR_S, HOUR_S + 1800)
    assert duty_window(HOUR_S + 1800, 0.5) is None
    assert duty_window(HOUR_S + 3599, 0.5) is None
    assert next_window_s(HOUR_S + 1800) == HOUR_S + 3600
    assert next_window_s(HOUR_S) == HOUR_S + 3600


@pytest.mark.parametrize("duty", [0.0, -0.1, 1.5])
def test_invalid_duty_cycle(duty: float) -> None:
    with pytest.raises(ValueError, match="duty_cycle"):
        duty_window(HOUR_S, duty)


@pytest.mark.parametrize(
    ("duty", "buckets", "samples"), [(1.0, 4, 20), (0.75, 3, 15), (0.6, 2, 10), (0.25, 1, 5), (0.2, 0, 2)]
)
def test_baseline_samples_follow_the_observed_buckets(duty: float, buckets: int, samples: int) -> None:
    assert complete_buckets_per_hour(duty) == buckets
    assert baseline_min_samples(duty) == samples


# --- resume cursor -------------------------------------------------------------------------------------


def test_reconnect_resumes_a_few_seconds_before_the_last_event() -> None:
    last = HOUR_US + 1234 * US + 567
    assert resume_cursor(last_us=last, stored_us=None, now_us=last + 3 * US) == last - RESUME_REWIND_US
    # The saved cursor only matters for a new counter.
    assert resume_cursor(last_us=last, stored_us=last - 600 * US, now_us=last + 3 * US) == last - 5 * US


def test_reconnect_after_a_long_outage_replays_at_most_thirty_minutes() -> None:
    now = HOUR_US + 7200 * US
    assert resume_cursor(last_us=HOUR_US, stored_us=None, now_us=now) == now - MAX_REPLAY_US


def test_new_counter_restarts_at_the_open_bucket_of_the_saved_cursor() -> None:
    stored = HOUR_US + 1000 * US  # bucket 10:15
    now = stored + 120 * US
    assert resume_cursor(last_us=None, stored_us=stored, now_us=now) == HOUR_US + 900 * US
    # Within the flush grace after a boundary the previous bucket was still open.
    stored = HOUR_US + 900 * US + FLUSH_GRACE_US - 1
    assert resume_cursor(last_us=None, stored_us=stored, now_us=stored + US) == HOUR_US


def test_new_counter_without_a_cursor_starts_at_the_current_bucket() -> None:
    now = HOUR_US + 1000 * US
    assert resume_cursor(last_us=None, stored_us=None, now_us=now) == HOUR_US + 900 * US


def test_new_counter_with_an_old_cursor_replays_whole_buckets_of_at_most_thirty_minutes() -> None:
    now = HOUR_US + 1000 * US  # 10:16:40; now - 30 min = 09:46:40 -> next bucket start 10:00
    cursor = resume_cursor(last_us=None, stored_us=HOUR_US - 86_400 * US, now_us=now)
    assert cursor == HOUR_US
    assert cursor % BUCKET_US == 0
    assert now - cursor <= MAX_REPLAY_US


def test_cursor_never_reaches_back_before_the_duty_cycle_window() -> None:
    window_start = HOUR_US + 3600 * US  # 11:00
    stored = HOUR_US + 1790 * US  # end of the previous window (10:29:50)
    assert (
        resume_cursor(
            last_us=None, stored_us=stored, now_us=window_start + 2 * US, window_start_us=window_start
        )
        == window_start
    )
    last = window_start + 2 * US
    assert (
        resume_cursor(last_us=last, stored_us=None, now_us=last + US, window_start_us=window_start)
        == window_start
    )


# --- rows ----------------------------------------------------------------------------------------------


def test_rows_carry_baseline_and_z_only_with_enough_history() -> None:
    bucket = HOUR + timedelta(minutes=15)
    counts = [
        BucketCount(bucket=bucket, asset="BTC", mentions=30, unique_authors=25, spam_filtered=2),
        BucketCount(bucket=bucket, asset="ETH", mentions=4, unique_authors=4, spam_filtered=0),
    ]
    history = {
        "BTC": same_hour_history(bucket, [10, 12] * 14),  # 28 samples: mean 11, std ~1.018
        "ETH": same_hour_history(bucket, [3] * 19),  # 19 < 20 samples
    }
    btc, eth = metric_rows(counts, history)
    assert (btc.asset_symbol, btc.mentions, btc.unique_authors, btc.spam_filtered) == ("BTC", 30, 25, 2)
    assert btc.baseline_mean == pytest.approx(11.0)
    assert btc.baseline_std == pytest.approx(1.0184, abs=1e-4)
    assert btc.z == pytest.approx((30 - 11) / 1.0184, abs=1e-3)
    assert (eth.baseline_mean, eth.baseline_std, eth.z) == (None, None, None)
    assert btc.source == eth.source == "bluesky"


def test_std_floor_applies_to_a_flat_history() -> None:
    bucket = HOUR
    counts = [BucketCount(bucket=bucket, asset="BTC", mentions=7, unique_authors=7, spam_filtered=0)]
    (row,) = metric_rows(counts, {"BTC": same_hour_history(bucket, [5] * 28)})
    assert (row.baseline_mean, row.baseline_std, row.z) == (5.0, 0.0, 2.0)


def test_duty_cycle_lowers_the_required_samples() -> None:
    bucket = HOUR
    counts = [BucketCount(bucket=bucket, asset="BTC", mentions=7, unique_authors=7, spam_filtered=0)]
    history = {"BTC": same_hour_history(bucket, [5, 6] * 7)}  # 14 samples
    assert metric_rows(counts, history)[0].z is None
    assert metric_rows(counts, history, min_samples=baseline_min_samples(0.5))[0].z is not None


async def test_flush_to_rows_with_a_fake_repository() -> None:
    counter = BucketCounter(assets=["BTC", "ETH"])
    start = HOUR_US
    counter.add(post(1, start + 1 * US, "BTC to the moon"), frozenset({"BTC"}))
    counter.add(post(2, start + 2 * US, "ETH and BTC"), frozenset({"BTC", "ETH"}))
    counter.add(post(2, start + 3 * US, "ETH and BTC"), frozenset({"BTC", "ETH"}))  # replayed URI
    counter.add(post(3, start + 900 * US + 1, "ETH merge"), frozenset({"ETH"}))
    counter.add(post(4, start + 1800 * US + 1, "nothing"), frozenset())
    rows = counter.flush(start + 1800 * US + 1 + FLUSH_GRACE_US)
    assert len(rows) == 4  # two closed buckets x two assets, zeros included
    repository = FakeRepository({"BTC": same_hour_history(HOUR, [1, 3] * 14)})

    assert await store_counts(repository, rows) == 4
    assert [(call[0], call[1]) for call in repository.history_calls] == [
        (HOUR, ["BTC", "ETH"]),
        (HOUR + timedelta(minutes=15), ["BTC", "ETH"]),
    ]
    stored = {(row.bucket.minute, row.asset_symbol): row for row in repository.stored}
    assert {key: row.mentions for key, row in stored.items()} == {
        (0, "BTC"): 2,
        (0, "ETH"): 1,
        (15, "BTC"): 0,
        (15, "ETH"): 1,
    }
    assert stored[(0, "BTC")].z == pytest.approx((2 - 2) / 1.0184, abs=1e-3)
    assert stored[(15, "BTC")].z is not None  # same clock hour, same history
    assert stored[(0, "ETH")].z is None
    # Storing the same counts again inserts nothing (ON CONFLICT DO NOTHING).
    assert await store_counts(repository, rows) == 0


async def test_writer_keeps_rows_until_a_write_succeeds() -> None:
    clock = FakeClock()
    repository = FakeRepository()
    repository.fail = 1
    writer = stream._Writer(repository, clock, min_samples=20)
    rows = [BucketCount(bucket=HOUR, asset="BTC", mentions=1, unique_authors=1, spam_filtered=0)]
    writer.add(rows)
    await writer.write()
    assert repository.stored == []
    await writer.write()  # retry not due yet
    assert repository.stored == []
    clock.advance(stream.WRITE_RETRY_S)
    await writer.write()
    assert [(row.asset_symbol, row.mentions) for row in repository.stored] == [("BTC", 1)]
    await writer.write(force=True)  # nothing pending
    assert len(repository.stored) == 1

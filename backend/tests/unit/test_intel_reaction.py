"""Price reaction around a news item (SPEC §B.1 step 6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.intel.reaction import Reaction, price_reaction, reaction_assets, reaction_t0

MIN = 60_000
T0 = int(datetime(2026, 12, 20, 3, 0, tzinfo=UTC).timestamp() * 1000)


def _series(
    price_of: dict[int, float] | None = None, *, volume: float = 10.0, after_volume: float | None = None
) -> list[tuple[int, float, float]]:
    """1m candles from t0-25h to t0+5h. ``price_of``: minute offset (candle open) -> close from then on."""
    changes = sorted((price_of or {}).items())
    rows = []
    for offset in range(-25 * 60, 5 * 60):
        price = 100.0
        for start, value in changes:
            if offset >= start:
                price = value
        vol = after_volume if after_volume is not None and 0 <= offset < 15 else volume
        rows.append((T0 + offset * MIN, price, vol))
    return rows  # fmt: skip


def test_flat_market() -> None:
    result = price_reaction("BTC", _series(), T0)
    assert result == Reaction("BTC", 0.0, 0.0, 0.0, 0.0, 1.0, False)


def test_returns_use_the_last_closed_candle() -> None:
    # The candle opening at t0-1m closes at t0; closes are 100 until then, 101 at t0+14m (close t0+15m).
    series = _series({-1: 100.0, 14: 101.0, 59: 102.0, 239: 99.0})
    result = price_reaction("ETH", series, T0)
    assert result.r_m15 == pytest.approx(0.0)
    assert result.r_p15 == pytest.approx(0.01)
    assert result.r_p1h == pytest.approx(0.02)
    assert result.r_p4h == pytest.approx(-0.01)
    assert result.moved_before is False


def test_moved_before_the_news() -> None:
    series = _series({-15: 101.0, -1: 102.0, 14: 102.1})
    result = price_reaction("BTC", series, T0)
    assert result.r_m15 == pytest.approx(0.02)
    assert result.moved_before is True


def test_small_move_before_is_not_flagged() -> None:
    series = _series({-1: 100.4, 14: 100.4})
    assert price_reaction("BTC", series, T0).moved_before is False


def test_volume_ratio() -> None:
    result = price_reaction("BTC", _series(volume=10.0, after_volume=30.0), T0)
    assert result.volume_ratio == pytest.approx(3.0)


def test_missing_data_gives_none() -> None:
    series = [row for row in _series() if row[0] < T0 + 30 * MIN]
    result = price_reaction("BTC", series, T0)
    assert result.r_p15 == pytest.approx(0.0)
    assert result.r_p1h is None
    assert result.r_p4h is None
    assert price_reaction("BTC", [], T0) == Reaction("BTC", None, None, None, None, None, None)


def test_short_gap_uses_an_older_close_long_gap_does_not() -> None:
    gap = [row for row in _series() if not T0 + 10 * MIN <= row[0] < T0 + 14 * MIN]
    assert price_reaction("BTC", gap, T0).r_p15 == pytest.approx(0.0)
    long_gap = [row for row in _series() if not T0 + 5 * MIN <= row[0] < T0 + 15 * MIN]
    assert price_reaction("BTC", long_gap, T0).r_p15 is None


def test_thin_baseline_gives_no_volume_ratio() -> None:
    series = [row for row in _series() if row[0] >= T0 - 6 * 60 * MIN]
    assert price_reaction("BTC", series, T0).volume_ratio is None


def test_t0_and_assets() -> None:
    seen = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    assert reaction_t0(seen - timedelta(minutes=7), seen) == seen - timedelta(minutes=7)
    assert reaction_t0(seen + timedelta(minutes=7), seen) == seen
    assert reaction_t0(None, seen) == seen
    assert reaction_assets(["SOL", "PI"], {"BTC", "SOL"}) == ("SOL",)
    assert reaction_assets([], {"BTC"}) == ("BTC",)
    assert reaction_assets(["PI"], {"BTC"}) == ("BTC",)

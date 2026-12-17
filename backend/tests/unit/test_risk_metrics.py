"""Risk metrics (app/risk/metrics.py) on synthetic series with known values (SPEC M4-M11 §B.2)."""

from __future__ import annotations

import math
import random
import statistics
from decimal import Decimal

import pytest

from app.risk.metrics import (
    above,
    annualised_volatility,
    at_least,
    at_most,
    below,
    beta,
    concentration,
    correlation,
    daily_log_returns,
    percentile_of,
    quantile,
    stdev,
)

D = Decimal


def btc_returns(n: int = 40) -> list[float]:
    return [0.01 * math.sin(i) + 0.002 * math.cos(3 * i) for i in range(1, n + 1)]


def test_daily_log_returns_of_consecutive_closes() -> None:
    assert daily_log_returns([100.0, 110.0, 99.0]) == [math.log(1.1), math.log(0.9)]
    assert daily_log_returns([100.0]) == []
    assert daily_log_returns([]) == []


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf])
def test_daily_log_returns_refuses_closes_that_are_not_positive_and_finite(bad: float) -> None:
    with pytest.raises(ValueError, match="positive and finite"):
        daily_log_returns([100.0, bad])


def test_stdev_is_the_sample_standard_deviation() -> None:
    # Population deviation 2, sample deviation sqrt(32 / 7).
    assert stdev([2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]) == pytest.approx(math.sqrt(32 / 7), rel=1e-15)
    assert stdev([0.1, 0.1, 0.1]) == 0.0  # exactly, although the float mean is off in the last bit
    assert stdev([1.0]) is None
    assert stdev([]) is None
    with pytest.raises(ValueError, match="finite"):
        stdev([1.0, math.nan])


def test_annualised_volatility_scales_by_the_square_root_of_365() -> None:
    returns = btc_returns(30)
    deviation = stdev(returns)
    assert deviation is not None
    assert annualised_volatility(returns) == pytest.approx(deviation * math.sqrt(365), rel=1e-15)
    assert annualised_volatility(returns, periods_per_year=252) == pytest.approx(deviation * math.sqrt(252))
    assert annualised_volatility([0.01]) is None
    with pytest.raises(ValueError, match="periods_per_year"):
        annualised_volatility(returns, periods_per_year=0)


def test_beta_of_a_linear_series_is_its_slope() -> None:
    btc = btc_returns()
    asset = [1.5 * r + 0.0002 for r in btc]
    assert beta(asset, btc) == pytest.approx(1.5, abs=1e-12)
    reference = statistics.covariance(asset, btc) / statistics.variance(btc)
    assert beta(asset, btc) == pytest.approx(reference, rel=1e-12)


def test_beta_of_btc_to_itself_is_exactly_one() -> None:
    btc = btc_returns(90)
    assert beta(btc, btc) == 1.0


def test_beta_is_clipped_to_zero_and_three() -> None:
    btc = btc_returns()
    assert beta([5.0 * r for r in btc], btc) == 3.0
    assert beta([-1.0 * r for r in btc], btc) == 0.0
    assert beta([-1.0 * r for r in btc], btc, clip=(-1.0, 10.0)) == pytest.approx(-1.0, abs=1e-12)
    assert beta([5.0 * r for r in btc], btc, clip=(-1.0, 10.0)) == pytest.approx(5.0, abs=1e-12)
    with pytest.raises(ValueError, match="lower bound"):
        beta(btc, btc, clip=(3.0, 0.0))


def test_beta_needs_twenty_pairs_and_moving_btc_returns() -> None:
    btc = btc_returns(19)
    assert beta(btc, btc) is None
    assert beta(btc, btc, min_n=2) == 1.0
    assert beta(btc_returns(20), btc_returns(20)) == 1.0
    assert beta(btc_returns(30), [0.01] * 30) is None
    with pytest.raises(ValueError, match="aligned"):
        beta(btc_returns(30), btc_returns(31))
    with pytest.raises(ValueError, match="finite"):
        beta([*btc_returns(29), math.nan], btc_returns(30))
    with pytest.raises(ValueError, match="min_n"):
        beta(btc, btc, min_n=1)


def test_correlation_of_known_series() -> None:
    b = btc_returns()
    assert correlation([2.0 * r + 1.0 for r in b], b) == pytest.approx(1.0, abs=1e-15)
    assert correlation([-3.0 * r for r in b], b) == pytest.approx(-1.0, abs=1e-15)
    # Each block of four has a product sum of 1 - 1 - 1 + 1 = 0 and both means are 0.
    assert correlation([1.0, -1.0, 1.0, -1.0] * 5, [1.0, 1.0, -1.0, -1.0] * 5) == 0.0


def test_correlation_matches_the_standard_library_on_random_series() -> None:
    rng = random.Random(20261219)
    a = [rng.gauss(0, 0.03) for _ in range(30)]
    b = [0.4 * x + rng.gauss(0, 0.02) for x in a]
    assert correlation(a, b) == pytest.approx(statistics.correlation(a, b), rel=1e-12)


def test_correlation_without_enough_or_with_constant_data() -> None:
    assert correlation(btc_returns(19), btc_returns(19)) is None
    assert correlation(btc_returns(30), [0.0] * 30) is None
    assert correlation([0.0] * 30, btc_returns(30)) is None
    with pytest.raises(ValueError, match="aligned"):
        correlation(btc_returns(20), btc_returns(21))


def test_concentration_is_the_largest_share_of_the_total() -> None:
    assert concentration({"BTC": D("300000"), "ETH": D("200000")}) == ("BTC", 0.6)
    tie = concentration({"SOL": D("1"), "BTC": D("1"), "ETH": D("1")})
    assert tie is not None
    assert tie[0] == "BTC"
    assert tie[1] == pytest.approx(1 / 3)
    assert concentration({"BTC": D("0"), "ETH": D("100")}) == ("ETH", 1.0)
    assert concentration({}) is None
    assert concentration({"BTC": D("0")}) is None
    with pytest.raises(ValueError, match="non-negative"):
        concentration({"BTC": D("-1")})
    with pytest.raises(TypeError, match="Decimal"):  # money is never a float
        concentration({"BTC": 300000.0, "ETH": D("200000")})  # type: ignore[dict-item]


def test_percentile_of_counts_equal_values_half() -> None:
    history = [float(v) for v in range(1, 101)]
    assert percentile_of(history, 95.0) == 94.5
    assert percentile_of(history, 100.5) == 100.0
    assert percentile_of(history, 0.0) == 0.0
    assert percentile_of([5.0, 5.0, 5.0, 5.0], 5.0) == 50.0
    assert percentile_of([], 1.0) is None
    with pytest.raises(ValueError, match="finite"):
        percentile_of(history, math.nan)


def test_percentile_of_marks_the_top_five_of_ninety_days_as_at_least_95() -> None:
    history = [float(v) for v in range(90)]  # today included
    assert percentile_of(history, 85.0) == 95.0  # fifth highest: (85 + 0.5) / 90
    assert percentile_of(history, 84.0) == pytest.approx(93.8889, abs=1e-4)
    assert percentile_of(history, 89.0) == pytest.approx(99.4444, abs=1e-4)


def test_quantile_interpolates_like_numpy() -> None:
    values = [4.0, 1.0, 3.0, 2.0]
    assert quantile(values, 0.1) == pytest.approx(1.3)
    assert quantile(values, 0.5) == 2.5
    assert quantile(values, 0.9) == pytest.approx(3.7)
    assert quantile(values, 0.0) == 1.0
    assert quantile(values, 1.0) == 4.0
    assert quantile([5.0], 0.9) == 5.0
    assert quantile([], 0.5) is None
    with pytest.raises(ValueError, match="within"):
        quantile(values, 1.5)


def test_threshold_comparisons_ignore_binary_rounding() -> None:
    share = 0.7 + 0.1  # 0.7999999999999999
    assert share < 0.8
    assert at_least(share, 0.8)
    difference = -0.03 - (-0.01)  # -0.019999999999999997
    assert difference > -0.02
    assert at_most(difference, -0.02)
    assert not below(share, 0.8)
    assert below(0.54, 0.55)
    assert not above(0.55 + 1e-17, 0.55)
    assert above(0.56, 0.55)
    # Relative to the magnitude: IDR prices around 1e9 are compared to about 1e-3 rupiah.
    assert at_most(1_452_000_000.0000005, 1_452_000_000.0)
    assert not at_most(1_452_000_000.01, 1_452_000_000.0)

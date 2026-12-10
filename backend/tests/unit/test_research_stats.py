"""Statistics against reference values: statsmodels 0.15.0 (Phase 2), Benjamini-Hochberg 1995, exact sums."""

from __future__ import annotations

from fractions import Fraction
from math import comb

import pytest

from app.research.stats import benjamini_hochberg, binomial_greater, summarize, wilson

# docs/upgrade/evidence/phase2/runs/backtest/outputs/check_stats_statsmodels.txt
STATSMODELS_WILSON = [
    (4, 12, 0.1381200910912131, 0.6093779111272004),
    (24, 126, 0.13147331144653385, 0.26779406656625565),
    (9, 39, 0.12645804125142845, 0.38336257228341764),
    (59, 126, 0.38335901902739644, 0.555027378717505),
    (220, 400, 0.5010009985806122, 0.5980477719859582),
    (0, 5, 0.0, 0.43448246478317487),
    (5, 5, 0.5655175352168252, 1.0),
]


@pytest.mark.parametrize(("hits", "n", "lo", "hi"), STATSMODELS_WILSON)
def test_wilson_matches_statsmodels(hits: int, n: int, lo: float, hi: float) -> None:
    interval = wilson(hits, n)
    assert interval is not None
    assert interval[0] == pytest.approx(lo, abs=1e-15)
    assert interval[1] == pytest.approx(hi, abs=1e-15)


def test_wilson_without_observations() -> None:
    assert wilson(0, 0) is None


def exact_tail(hits: int, n: int, p: Fraction) -> float:
    return float(sum(comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(hits, n + 1)))


@pytest.mark.parametrize(
    ("hits", "n", "p0"),
    [
        (9, 10, "1/2"),
        (24, 126, "163566425536801/1000000000000000"),
        (59, 126, "1/2"),
        (120, 400, "1/4"),
        (1, 3, "1/10"),
    ],
)
def test_binomial_tail_is_exact(hits: int, n: int, p0: str) -> None:
    p = Fraction(p0)
    assert binomial_greater(hits, n, float(p)) == pytest.approx(exact_tail(hits, n, p), rel=1e-9)


def test_binomial_textbook_value_and_edges() -> None:
    assert binomial_greater(9, 10, 0.5) == pytest.approx(11 / 1024, rel=1e-12)
    assert binomial_greater(0, 10, 0.3) == 1.0
    assert binomial_greater(3, 0, 0.3) == 1.0
    assert binomial_greater(5, 4, 0.3) == 0.0
    assert binomial_greater(2, 10, 0.0) == 0.0
    assert binomial_greater(2, 10, 1.0) == 1.0


# Benjamini & Hochberg (1995), the 15 p-values of their example; R's p.adjust(p, "BH") gives these q-values.
BH_EXAMPLE = [0.0001, 0.0004, 0.0019, 0.0095, 0.0201, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240, 0.4262, 0.5719,
              0.6528, 0.7590, 1.0000]  # fmt: skip
BH_Q = [0.0015, 0.003, 0.0095, 0.035625, 0.0603, 0.0638571428571, 0.0638571428571, 0.0645, 0.0765, 0.486,
        0.5811818181818, 0.714875, 0.7532307692308, 0.8132142857143, 1.0]  # fmt: skip


def test_benjamini_hochberg_matches_the_1995_example() -> None:
    q_values = benjamini_hochberg(BH_EXAMPLE)
    assert q_values == pytest.approx(BH_Q, abs=1e-12)
    assert sum(q <= 0.05 for q in q_values) == 4  # BH rejects four; Bonferroni would reject three


def test_benjamini_hochberg_keeps_the_input_order_and_handles_ties() -> None:
    shuffled = [BH_EXAMPLE[i] for i in (14, 0, 7, 3, 3)]
    q_values = benjamini_hochberg(shuffled)
    assert q_values[1] == min(q_values)
    assert q_values[3] == q_values[4]
    assert benjamini_hochberg([]) == []


def test_summary_counts_positive_outcomes_as_hits() -> None:
    summary = summarize([0.02, -0.01, 0.0, 0.03])
    assert (summary.n, summary.hits) == (4, 2)
    assert summary.hit_rate == 0.5
    assert summary.mean == pytest.approx(0.01)
    assert summary.median == pytest.approx(0.01)
    assert summary.profit_factor == pytest.approx(5.0)
    assert summarize([0.01]).profit_factor is None
    empty = summarize([])
    assert empty.n == 0
    assert empty.hit_rate is None

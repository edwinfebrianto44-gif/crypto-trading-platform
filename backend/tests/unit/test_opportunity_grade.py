"""Evidence grade of an opportunity (M8, SPEC §B.7): A/B only with a passed claim rule and no live
degradation (app/opportunity/grade.py)."""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest

from app.opportunity.grade import StatRef, grade, stats_data

PASSING = StatRef(
    id=11,
    n_oos=240,
    passes_claim_rule=True,
    hit_rate=0.61,
    wilson_lo=0.55,
    wilson_hi=0.67,
    mean_net=0.004,
    baseline_hit_rate=0.50,
)


def test_no_statistics_is_d() -> None:
    assert grade(None, live_degraded=False) == "D"
    assert grade(None, live_degraded=True) == "D"


def test_a_needs_wilson_lower_bound_above_baseline_plus_two_points() -> None:
    assert grade(PASSING, live_degraded=False) == "A"
    assert grade(replace(PASSING, wilson_lo=0.52), live_degraded=False) == "B"
    assert grade(replace(PASSING, wilson_lo=None), live_degraded=False) == "B"
    assert grade(replace(PASSING, baseline_hit_rate=None), live_degraded=False) == "B"


def test_live_degradation_removes_a_and_b() -> None:
    assert grade(PASSING, live_degraded=True) == "C"
    assert grade(replace(PASSING, wilson_lo=0.52), live_degraded=True) == "C"


def test_failed_claim_rule_is_c_or_d_by_oos_count() -> None:
    failed = replace(PASSING, passes_claim_rule=False)
    assert grade(failed, live_degraded=False) == "C"
    assert grade(replace(failed, n_oos=30), live_degraded=False) == "C"
    assert grade(replace(failed, n_oos=29), live_degraded=False) == "D"


def test_passed_claim_rule_without_positive_mean_net_is_not_a_or_b() -> None:
    assert grade(replace(PASSING, mean_net=0.0), live_degraded=False) == "C"
    assert grade(replace(PASSING, mean_net=None), live_degraded=False) == "C"


@pytest.mark.parametrize(
    ("passes", "degraded", "n_oos", "mean_net", "wilson_lo"),
    list(
        itertools.product(
            [True, False], [True, False], [0, 29, 30, 100, 500], [None, -0.01, 0.01], [0.4, 0.6]
        )
    ),
)
def test_property_a_b_only_with_claim_rule_and_no_degradation(
    passes: bool, degraded: bool, n_oos: int, mean_net: float | None, wilson_lo: float
) -> None:
    stat = replace(PASSING, passes_claim_rule=passes, n_oos=n_oos, mean_net=mean_net, wilson_lo=wilson_lo)
    result = grade(stat, live_degraded=degraded)
    if result in ("A", "B"):
        assert passes
        assert not degraded
    elif result == "C":
        assert n_oos >= 30
    else:
        assert n_oos < 30


def test_stats_data_for_template_a() -> None:
    assert stats_data(None, live_degraded=False) is None
    data = stats_data(PASSING, live_degraded=True)
    assert data is not None
    assert data["stats_id"] == 11
    assert data["passes_claim_rule"] is True
    assert data["live_degraded"] is True
    assert data["n_oos"] == 240
    assert data["wilson_lo"] == 0.55

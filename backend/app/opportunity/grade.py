"""Evidence grade of an opportunity (docs/upgrade/AGENT_DESIGN.md §8, SPEC §B.5 and §B.7).

The grade judges the evidence behind a setup, not its chance of profit. It comes from the latest
out-of-sample ``signal_stats`` row of the setup's name, timeframe and detector version (scope ``ALL``, cost
model ``ajaib_assumed_v1``):

- A: the claim rule passed, mean net > 0 and the Wilson lower bound of the hit rate > baseline + 2 points;
- B: the claim rule passed and mean net > 0;
- C: n out-of-sample >= 30 (not validated);
- D: fewer events or no statistics.

A and B also need live outcomes that are not degraded (SPEC §B.7: "A/B only when passes_claim_rule and not
degraded by live outcomes"); a degraded A or B becomes C. The thresholds mirror ``claim_rule`` in
``app/research/backtest.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Grade = Literal["A", "B", "C", "D"]

GRADE_A_MARGIN = 0.02
GRADE_C_MIN_OOS = 30


@dataclass(frozen=True, slots=True)
class StatRef:
    """The fields of one ``signal_stats`` row the grade needs; ratios as fractions (0.55 = 55%)."""

    id: int
    n_oos: int
    passes_claim_rule: bool
    hit_rate: float | None
    wilson_lo: float | None
    wilson_hi: float | None
    mean_net: float | None
    baseline_hit_rate: float | None


def grade(stat: StatRef | None, *, live_degraded: bool) -> Grade:
    """``live_degraded``: the live outcomes of this setup degraded it (``app/research/outcomes.degraded``)."""
    if stat is None:
        return "D"
    if stat.passes_claim_rule and not live_degraded and stat.mean_net is not None and stat.mean_net > 0:
        strong = (
            stat.wilson_lo is not None
            and stat.baseline_hit_rate is not None
            and stat.wilson_lo > stat.baseline_hit_rate + GRADE_A_MARGIN
        )
        return "A" if strong else "B"
    return "C" if stat.n_oos >= GRADE_C_MIN_OOS else "D"


def stats_data(stat: StatRef | None, *, live_degraded: bool) -> dict[str, Any] | None:
    """``OpportunityData.stats`` for template A: ratios as fractions; numbers are only shown by the template
    when ``passes_claim_rule`` is true ("Statistik historis: belum cukup bukti" otherwise)."""
    if stat is None:
        return None
    return {
        "stats_id": stat.id,
        "passes_claim_rule": stat.passes_claim_rule,
        "live_degraded": live_degraded,
        "n_oos": stat.n_oos,
        "hit_rate": stat.hit_rate,
        "wilson_lo": stat.wilson_lo,
        "wilson_hi": stat.wilson_hi,
        "mean_net": stat.mean_net,
        "baseline_hit_rate": stat.baseline_hit_rate,
    }

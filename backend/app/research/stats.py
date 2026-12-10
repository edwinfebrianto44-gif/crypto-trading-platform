"""Statistics for signal validation: Wilson interval, exact binomial test, Benjamini-Hochberg.

Tests compare them with statsmodels 0.15.0 (Phase 2 reference values), the Benjamini-Hochberg 1995 example
and exact rational arithmetic.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

Z95 = 1.959963984540054


def wilson(hits: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a proportion; None without observations."""
    if n <= 0:
        return None
    p = hits / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return (centre - half, centre + half)


def binomial_greater(hits: int, n: int, p0: float) -> float:
    """Exact one-sided p-value P(X >= hits) for X ~ Binomial(n, p0)."""
    if n <= 0 or hits <= 0:
        return 1.0
    if hits > n:
        return 0.0
    if p0 <= 0.0:
        return 0.0
    if p0 >= 1.0:
        return 1.0
    log_p, log_q = math.log(p0), math.log1p(-p0)
    log_n = math.lgamma(n + 1)
    terms = [
        log_n - math.lgamma(k + 1) - math.lgamma(n - k + 1) + k * log_p + (n - k) * log_q
        for k in range(hits, n + 1)
    ]
    peak = max(terms)
    return min(1.0, math.exp(peak) * math.fsum(math.exp(t - peak) for t in terms))


def benjamini_hochberg(p_values: Sequence[float]) -> list[float]:
    """Benjamini-Hochberg adjusted p-values (q-values), in the order of the input."""
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [1.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        index = order[rank - 1]
        running = min(running, p_values[index] * m / rank)
        adjusted[index] = running
    return adjusted


@dataclass(frozen=True, slots=True)
class Summary:
    n: int
    hits: int  # outcomes above zero
    hit_rate: float | None
    wilson_lo: float | None
    wilson_hi: float | None
    mean: float | None
    median: float | None
    profit_factor: float | None  # sum of gains / sum of losses; None without losses


def summarize(outcomes: Sequence[float]) -> Summary:
    n = len(outcomes)
    if n == 0:
        return Summary(0, 0, None, None, None, None, None, None)
    hits = sum(1 for value in outcomes if value > 0)
    interval = wilson(hits, n)
    gains = math.fsum(value for value in outcomes if value > 0)
    losses = -math.fsum(value for value in outcomes if value < 0)
    return Summary(
        n=n,
        hits=hits,
        hit_rate=hits / n,
        wilson_lo=interval[0] if interval else None,
        wilson_hi=interval[1] if interval else None,
        mean=math.fsum(outcomes) / n,
        median=statistics.median(outcomes),
        profit_factor=gains / losses if losses > 0 else None,
    )

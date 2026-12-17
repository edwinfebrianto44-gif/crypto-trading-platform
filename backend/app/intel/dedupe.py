"""Clustering of near-duplicate headlines (SPEC §B.1 pipeline step 3).

Exact duplicates are handled by the unique ``url_canonical``. Different URLs for the same story join the
cluster of the earliest item whose title token set (``normalize.title_tokens``) has a Jaccard similarity of at
least 0.6 and whose ``first_seen_at`` lies within 6 hours.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

CLUSTER_THRESHOLD = 0.6
CLUSTER_WINDOW = timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class ClusterCandidate:
    item_id: int
    tokens: frozenset[str]
    first_seen_at: datetime


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    """Size of the intersection over size of the union; two empty sets give 0.0 (a title without tokens
    matches nothing)."""
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def find_cluster(
    tokens: frozenset[str],
    first_seen_at: datetime,
    candidates: Sequence[ClusterCandidate],
    *,
    threshold: float = CLUSTER_THRESHOLD,
    window: timedelta = CLUSTER_WINDOW,
) -> int | None:
    """Id of the earliest candidate (``first_seen_at``, then ``item_id``) with ``jaccard >= threshold`` and
    ``|first_seen_at - candidate.first_seen_at| <= window``; None when there is none (the item starts its own
    cluster). The window bound is inclusive."""
    best: ClusterCandidate | None = None
    for candidate in candidates:
        if abs(first_seen_at - candidate.first_seen_at) > window:
            continue
        if jaccard(tokens, candidate.tokens) < threshold:
            continue
        if best is None or (candidate.first_seen_at, candidate.item_id) < (best.first_seen_at, best.item_id):
            best = candidate
    return best.item_id if best is not None else None

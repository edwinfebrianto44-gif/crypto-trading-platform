"""Headline clustering (app/intel/dedupe.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.intel.dedupe import ClusterCandidate, find_cluster, jaccard
from app.intel.normalize import title_tokens

T0 = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)


def _tokens(*words: str) -> frozenset[str]:
    return frozenset(words)


def test_jaccard() -> None:
    assert jaccard(_tokens("a1", "b1"), _tokens("a1", "b1")) == 1.0
    assert jaccard(_tokens("a1", "b1", "c1"), _tokens("a1", "b1", "d1")) == pytest.approx(0.5)
    assert jaccard(_tokens("a1"), _tokens("b1")) == 0.0
    assert jaccard(frozenset(), _tokens("a1")) == 0.0
    assert jaccard(frozenset(), frozenset()) == 0.0


def test_headlines_of_two_publishers_cluster() -> None:
    first = title_tokens("SEC approves spot Bitcoin ETFs")
    second = title_tokens("U.S. SEC approves first spot bitcoin ETFs")
    assert jaccard(first, second) >= 0.6
    candidates = [ClusterCandidate(item_id=11, tokens=first, first_seen_at=T0)]
    assert find_cluster(second, T0 + timedelta(minutes=20), candidates) == 11
    unrelated = title_tokens("Fed holds rates steady as inflation cools")
    assert find_cluster(unrelated, T0 + timedelta(minutes=20), candidates) is None


def test_window_of_six_hours() -> None:
    tokens = _tokens("binance", "halts", "withdrawals")
    candidates = [ClusterCandidate(item_id=5, tokens=tokens, first_seen_at=T0)]
    assert find_cluster(tokens, T0 + timedelta(hours=5, minutes=59), candidates) == 5
    assert find_cluster(tokens, T0 + timedelta(hours=6), candidates) == 5  # inclusive
    assert find_cluster(tokens, T0 + timedelta(hours=6, seconds=1), candidates) is None
    assert find_cluster(tokens, T0 - timedelta(hours=6, seconds=1), candidates) is None
    assert find_cluster(tokens, T0 + timedelta(hours=7), candidates, window=timedelta(hours=8)) == 5


def test_threshold() -> None:
    # 3 shared of 5 = 0.6 joins; 3 shared of 6 = 0.5 does not.
    base = _tokens("aa", "bb", "cc", "dd")
    candidates = [ClusterCandidate(item_id=1, tokens=base, first_seen_at=T0)]
    assert find_cluster(_tokens("aa", "bb", "cc", "ee"), T0, candidates) == 1
    assert find_cluster(_tokens("aa", "bb", "cc", "ee", "ff"), T0, candidates) is None
    assert find_cluster(_tokens("aa", "bb", "cc", "ee", "ff"), T0, candidates, threshold=0.5) == 1


def test_earliest_match_wins() -> None:
    tokens = _tokens("tether", "depeg", "usdt")
    candidates = [
        ClusterCandidate(item_id=30, tokens=tokens, first_seen_at=T0 + timedelta(hours=1)),
        ClusterCandidate(item_id=20, tokens=tokens, first_seen_at=T0),
        ClusterCandidate(item_id=10, tokens=_tokens("other", "story"), first_seen_at=T0 - timedelta(hours=1)),
        ClusterCandidate(item_id=12, tokens=tokens, first_seen_at=T0),  # same time as 20: lower id wins
        ClusterCandidate(item_id=2, tokens=tokens, first_seen_at=T0 - timedelta(hours=9)),  # outside
    ]
    assert find_cluster(tokens, T0 + timedelta(hours=2), candidates) == 12


def test_no_candidates_or_no_tokens() -> None:
    assert find_cluster(_tokens("aa"), T0, []) is None
    candidates = [ClusterCandidate(item_id=1, tokens=frozenset(), first_seen_at=T0)]
    assert find_cluster(frozenset(), T0, candidates) is None

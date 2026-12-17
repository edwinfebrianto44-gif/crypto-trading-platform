"""News routing (SPEC §B.8): every combination of impact, verification, relevant and touches_user."""

from __future__ import annotations

import itertools

import pytest

from app.intel.classify import IMPACTS, VERIFICATIONS
from app.intel.route import (
    CONFIRMED_LABEL,
    ROUTING_VERSION,
    UNCONFIRMED_LABEL,
    NewsRoute,
    group_key,
    route_news,
    touches_user,
)
from app.notifier.messages import NotificationKind, Priority

P0 = NewsRoute(Priority.P0, NotificationKind.NEWS_CRITICAL, CONFIRMED_LABEL, 3)
P2 = NewsRoute(Priority.P2, NotificationKind.NEWS_IMPORTANT, UNCONFIRMED_LABEL, 1)
P3 = NewsRoute(Priority.P3, None, None, 0)


def _expected(impact: str, verification: str, relevant: bool, touches: bool) -> NewsRoute:
    if not (relevant and touches):
        return P3
    very = impact in ("VERY_NEGATIVE", "VERY_POSITIVE")
    if verification in ("official", "confirmed"):
        return P0 if very else P3
    return P2 if very or impact in ("NEGATIVE", "UNCERTAIN") else P3


COMBINATIONS = list(itertools.product(IMPACTS, VERIFICATIONS, (True, False), (True, False)))


def test_routing_version_and_combination_count() -> None:
    assert ROUTING_VERSION == 1
    assert len(COMBINATIONS) == 6 * 3 * 2 * 2


@pytest.mark.parametrize(("impact", "verification", "relevant", "touches"), COMBINATIONS)
def test_every_combination(impact: str, verification: str, relevant: bool, touches: bool) -> None:
    route = route_news(impact=impact, verification=verification, relevant=relevant, touches_user=touches)
    assert route == _expected(impact, verification, relevant, touches)
    if verification == "unverified":
        assert route.priority is not Priority.P0
        assert route.kind is not NotificationKind.NEWS_CRITICAL


def test_p0_only_for_verified_very_items_touching_the_user() -> None:
    p0 = [
        (impact, verification, relevant, touches)
        for impact, verification, relevant, touches in COMBINATIONS
        if route_news(
            impact=impact, verification=verification, relevant=relevant, touches_user=touches
        ).priority
        is Priority.P0
    ]
    assert sorted(p0) == sorted(
        (impact, verification, True, True)
        for impact in ("VERY_NEGATIVE", "VERY_POSITIVE")
        for verification in ("official", "confirmed")
    )


def test_confirmation_escalates_p2_to_p0() -> None:
    before = route_news(impact="VERY_NEGATIVE", verification="unverified", relevant=True, touches_user=True)
    after = route_news(impact="VERY_NEGATIVE", verification="confirmed", relevant=True, touches_user=True)
    assert (before.priority, after.priority) == (Priority.P2, Priority.P0)
    assert after.level_rank > before.level_rank
    assert group_key(42) == "news:42"


def test_unknown_values_are_rejected() -> None:
    with pytest.raises(ValueError, match="impact"):
        route_news(impact="BAD", verification="official", relevant=True, touches_user=True)
    with pytest.raises(ValueError, match="verification"):
        route_news(impact="NEUTRAL", verification="rumour", relevant=True, touches_user=True)


def test_touches_user() -> None:
    def touch(assets: list[str], exchanges: list[str]) -> bool:
        return touches_user(
            assets, exchanges, open_assets={"BTC", "SOL"}, user_exchanges=("Ajaib", "indodax")
        )

    assert touch(["SOL"], [])
    assert touch([], ["ajaib"])
    assert touch(["USDT"], [])
    assert touch([], ["tether"])
    assert not touch(["ETH"], ["binance"])
    assert not touch([], [])

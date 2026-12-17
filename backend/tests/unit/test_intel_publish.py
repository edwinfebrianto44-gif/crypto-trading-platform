"""News routing to the orchestrator (``app.intel.publish``, SPEC §B.8 M9) and the M9 command helpers."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.intel import publish
from app.intel.classify import IMPACTS, VERIFICATIONS
from app.intel.commands import _usage_lines, compare_llm_scores, rule_impact
from app.notifier.contracts import NewsAlertData
from app.notifier.messages import NotificationCategory, NotificationKind, Priority, Severity
from app.repositories.llm import UsageRow

NOW = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
HELD = {"BTC": Decimal("15000000.00"), "SOL": None}
EXCHANGES = frozenset({"ajaib", "indodax"})


def member(
    item_id: int = 1,
    *,
    impact: str = "NEGATIVE",
    verification: str = "unverified",
    assets: tuple[str, ...] = ("BTC",),
    exchanges: tuple[str, ...] = (),
    relevant: bool = True,
    seen: datetime = NOW,
    published: datetime | None = None,
    owner: str = "coindesk",
    llm_assets: tuple[str, ...] = (),
) -> publish.Member:
    return publish.Member(
        id=item_id,
        cluster_id=7,
        title=f"Bitcoin story {item_id}",
        url=f"https://news.test/{item_id}",
        source_code=f"src_{owner}",
        source_name=owner.title(),
        source_kind="rss",
        tier="crypto_media",
        owner_group=owner,
        published_at=published,
        first_seen_at=seen,
        categories=("crypto_asset_specific",),
        assets=assets,
        exchanges=exchanges,
        impact=impact,
        relevant=relevant,
        verification=verification,
        confirmations=1 if verification == "unverified" else 2,
        assessed_by="rules",
        llm_assets=llm_assets,
    )


def plan(members: list[publish.Member], *, now: datetime = NOW, rank: int = 0) -> publish.Publication | None:
    return publish.plan(members, now=now, positions=HELD, user_exchanges=EXCHANGES, published_rank=rank)


def test_event_ids_are_deterministic_per_cluster_and_priority() -> None:
    assert publish.event_id(7, Priority.P2) == publish.event_id(7, Priority.P2)
    ids = {publish.event_id(c, p) for c in (7, 8) for p in (Priority.P0, Priority.P2)}
    assert len(ids) == 4


def test_news_time_is_the_publication_time_only_when_it_is_before_first_sight() -> None:
    assert publish.news_time(member(published=NOW - timedelta(hours=1))) == NOW - timedelta(hours=1)
    assert publish.news_time(member(published=NOW + timedelta(minutes=5))) == NOW
    assert publish.news_time(member(published=None)) == NOW


def test_unverified_negative_news_on_a_held_asset_is_one_p2_request() -> None:
    found = plan([member()])
    assert found is not None
    request = found.request
    assert (request.kind, request.priority, request.severity) == (
        NotificationKind.NEWS_IMPORTANT,
        Priority.P2,
        Severity.WARNING,
    )
    assert (request.dedupe_key, request.group_key, request.level_rank) == ("news:7", "news:7", 1)
    assert request.category is NotificationCategory.NEWS
    assert request.holding_asset == "BTC"
    assert request.shadow is None  # the orchestrator decides: shadow unless NOTIFY_PUSH_KINDS lists it
    assert request.expires_at is None
    assert set(request.data) == set(NewsAlertData.__required_keys__)
    assert request.data["confirmed"] is False
    assert request.data["related_positions"] == [{"asset": "BTC", "cost_basis_idr": "15000000.00"}]
    assert request.data["reason"] == {
        "categories": ["crypto_asset_specific"],
        "verification": "unverified",
        "confirmations": 1,
    }
    assert found.event_id == publish.event_id(7, Priority.P2)


def test_confirmed_very_negative_news_is_p0_with_one_source_per_publisher() -> None:
    members = [
        member(1, impact="VERY_NEGATIVE", verification="confirmed", owner="coindesk"),
        member(
            2,
            impact="VERY_NEGATIVE",
            verification="confirmed",
            owner="decrypt",
            seen=NOW + timedelta(minutes=3),
        ),
        member(
            3,
            impact="VERY_NEGATIVE",
            verification="confirmed",
            owner="coindesk",
            seen=NOW + timedelta(minutes=4),
        ),
    ]
    found = plan(members, now=NOW + timedelta(minutes=5))
    assert found is not None
    assert (found.request.kind, found.request.priority, found.request.level_rank) == (
        NotificationKind.NEWS_CRITICAL,
        Priority.P0,
        3,
    )
    assert found.request.severity is Severity.CRITICAL
    assert found.item_id == 1  # the earliest member carries the story
    assert found.request.data["confirmed"] is True
    assert [s["name"] for s in found.request.data["sources"]] == ["Coindesk", "Decrypt"]


@pytest.mark.parametrize(("impact", "verification"), list(itertools.product(IMPACTS, VERIFICATIONS)))
@pytest.mark.parametrize("touch", ["asset", "exchange", "tether", "none"])
def test_an_unverified_item_is_never_p0_and_p0_needs_very_and_verification(
    impact: str, verification: str, touch: str
) -> None:
    assets = {"asset": ("BTC",), "tether": ("USDT",)}.get(touch, ("ETH",))
    exchanges = ("indodax",) if touch == "exchange" else ()
    found = plan([member(impact=impact, verification=verification, assets=assets, exchanges=exchanges)])
    if found is None:
        return
    assert touch != "none"
    if found.route.priority is Priority.P0:
        assert verification in {"official", "confirmed"}
        assert impact in {"VERY_NEGATIVE", "VERY_POSITIVE"}
    else:
        assert found.route.priority is Priority.P2
        assert verification == "unverified"


def test_irrelevant_or_untouching_items_are_not_published() -> None:
    assert plan([member(relevant=False)]) is None
    assert plan([member(assets=("ETH",))]) is None  # P3
    assert plan([member(impact="POSITIVE")]) is None  # P3


def test_an_asset_gemini_added_never_makes_an_item_p0() -> None:
    added = member(
        impact="VERY_NEGATIVE", verification="confirmed", assets=("ETH", "SOL"), llm_assets=("SOL",)
    )
    assert plan([added]) is None
    by_rules = replace(added, llm_assets=())
    found = plan([by_rules])
    assert found is not None
    assert found.route.priority is Priority.P0


def test_the_publication_window_is_two_hours_for_p2_and_six_for_p0() -> None:
    published = NOW - timedelta(minutes=30)
    p2 = member(seen=NOW, published=published)
    assert plan([p2], now=published + timedelta(hours=2)) is not None
    assert plan([p2], now=published + timedelta(hours=2, seconds=1)) is None
    p0 = replace(p2, impact="VERY_NEGATIVE", verification="confirmed")
    assert plan([p0], now=published + timedelta(hours=6)) is not None
    assert plan([p0], now=published + timedelta(hours=6, seconds=1)) is None


def test_one_request_per_cluster_and_rank_and_escalation_once() -> None:
    p2 = member()
    assert plan([p2], rank=1) is None
    confirmed = replace(p2, impact="VERY_NEGATIVE", verification="confirmed")
    escalated = plan([confirmed], rank=1)
    assert escalated is not None
    assert escalated.route.level_rank == 3
    assert plan([confirmed], rank=3) is None
    assert plan([p2], rank=3) is None  # never back down to P2 after P0


def test_cluster_data_merges_the_assets_of_relevant_members() -> None:
    members = [
        member(1, assets=("BTC",)),
        member(2, assets=("SOL", "BTC"), seen=NOW + timedelta(minutes=1), owner="decrypt"),
        member(3, assets=("DOGE",), relevant=False, seen=NOW + timedelta(minutes=2), owner="x"),
    ]
    found = plan(members)
    assert found is not None
    assert found.request.data["assets"] == ["BTC", "SOL"]
    assert found.request.data["related_positions"] == [
        {"asset": "BTC", "cost_basis_idr": "15000000.00"},
        {"asset": "SOL"},
    ]


def test_rule_impact_and_the_llm_comparison() -> None:
    assert rule_impact("NEGATIVE", "rules") == "NEGATIVE"
    assert rule_impact("NEGATIVE", "rules+llm") == "NEUTRAL"
    labels = [
        {"item_id": "1", "label_impact": "NEGATIVE", "label_relevant": "1"},
        {"item_id": "2", "label_impact": "NEUTRAL", "label_relevant": "1"},
        {"item_id": "3", "label_impact": "POSITIVE", "label_relevant": "1"},
    ]
    stored = {1: ("NEGATIVE", "rules+llm"), 2: ("NEGATIVE", "rules+llm"), 3: ("POSITIVE", "rules")}
    result = compare_llm_scores(labels, stored)
    assert result["llm_items"] == {
        "labelled": 2,
        "impact_changed": 2,
        "rules_correct": 1,
        "rules_llm_correct": 1,
    }
    assert result["rules"]["n"] == result["rules_llm"]["n"] == 3


def test_usage_lines_show_today_and_the_budget_left() -> None:
    rows = [UsageRow(date(2026, 12, 18), "news_batch", "ok", 12, 290, 7000, 9000)]
    lines = _usage_lines(rows, used_today=12, daily_budget=300)
    assert "news_batch" in lines[1]
    assert lines[1].split()[3] == "12"
    assert lines[-1].startswith("today (UTC): 12 of 300 requests used, 288 left")
    assert _usage_lines([], used_today=0, daily_budget=300)[1] == "(no Gemini calls)"

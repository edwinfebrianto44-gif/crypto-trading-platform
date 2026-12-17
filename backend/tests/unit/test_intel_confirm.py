"""Cluster verification (SPEC §B.1 step 5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.intel.confirm import ClusterMember, verification

T0 = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=30)


def _member(owner: str, tier: str = "crypto_media", minutes: float = 0) -> ClusterMember:
    return ClusterMember(owner_group=owner, tier=tier, first_seen_at=T0 + timedelta(minutes=minutes))


def test_single_media_item_is_unverified() -> None:
    assert verification([_member("coindesk")], now=NOW) == ("unverified", 1, None)


def test_empty_cluster() -> None:
    assert verification([], now=NOW) == ("unverified", 0, None)


def test_official_source() -> None:
    members = [_member("coindesk"), _member("us_sec", tier="official", minutes=30)]
    assert verification(members, now=NOW) == ("official", 2, T0 + timedelta(minutes=30))


def test_official_alone() -> None:
    assert verification([_member("us_fed", tier="official", minutes=5)], now=NOW) == (
        "official",
        1,
        T0 + timedelta(minutes=5),
    )


def test_two_owner_groups_confirm_at_the_second() -> None:
    members = [_member("coindesk"), _member("dlnews", minutes=40), _member("protos", minutes=90)]
    assert verification(members, now=NOW) == ("confirmed", 3, T0 + timedelta(minutes=40))


def test_same_owner_group_twice_is_not_confirmed() -> None:
    # CoinDesk's own feed and FeedBurner share the owner group "coindesk".
    members = [_member("coindesk"), _member("coindesk", minutes=10), _member("CoinDesk ", minutes=20)]
    assert verification(members, now=NOW) == ("unverified", 1, None)


def test_window_is_24_hours() -> None:
    members = [_member("coindesk"), _member("dlnews", minutes=24 * 60 + 1)]
    assert verification(members, now=NOW) == ("unverified", 1, None)
    inside = [_member("coindesk"), _member("dlnews", minutes=24 * 60)]
    assert verification(inside, now=NOW)[0] == "confirmed"
    assert verification(members, now=NOW, window=timedelta(hours=25))[0] == "confirmed"


def test_members_after_now_are_ignored() -> None:
    members = [
        _member("coindesk"),
        _member("dlnews", minutes=60),
        _member("us_sec", tier="official", minutes=90),
    ]
    assert verification(members, now=T0 + timedelta(minutes=30)) == ("unverified", 1, None)
    assert verification(members, now=T0 + timedelta(minutes=60)) == (
        "confirmed",
        2,
        T0 + timedelta(minutes=60),
    )


def test_confirmed_before_official_keeps_the_earlier_moment() -> None:
    members = [
        _member("coindesk"),
        _member("dlnews", minutes=10),
        _member("us_sec", tier="official", minutes=50),
    ]
    assert verification(members, now=NOW) == ("official", 3, T0 + timedelta(minutes=10))


def test_exchange_own_announcement_is_official() -> None:
    members = [_member("binance", tier="major", minutes=3)]
    assert verification(members, now=NOW, named_exchanges=("binance",)) == (
        "official",
        1,
        T0 + timedelta(minutes=3),
    )
    assert verification(members, now=NOW)[0] == "unverified"


def test_community_and_blank_owner_groups_do_not_confirm() -> None:
    members = [_member("coindesk"), _member("bluesky", tier="community", minutes=5), _member("  ", minutes=6)]
    assert verification(members, now=NOW) == ("unverified", 1, None)


def test_aggregator_domains_count_as_publishers() -> None:
    members = [_member("reuters.com", tier="aggregator"), _member("coindesk", minutes=15)]
    assert verification(members, now=NOW) == ("confirmed", 2, T0 + timedelta(minutes=15))

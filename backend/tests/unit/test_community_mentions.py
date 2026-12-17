"""Asset matching and 15-minute mention buckets with spam filters (S6, M10)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.intel.jetstream import Post, parse_event
from app.intel.mentions import HOUR_US, AssetMatcher, BucketCount, BucketCounter
from app.schemas.feeds import AliasesFile

DATA = Path(__file__).parent / "data" / "community"
ALIASES = AliasesFile(
    assets={
        "BTC": ["Bitcoin"],
        "ETH": ["Ethereum", "Ether"],
        "SOL": ["Solana"],
        "BCH": ["Bitcoin Cash"],
    }
)
T0 = 1_797_292_800_000_000  # 2026-12-15 00:00 UTC in microseconds
MIN_US = 60_000_000


@pytest.fixture
def matcher() -> AssetMatcher:
    return AssetMatcher.from_aliases(ALIASES, ["BTC", "ETH", "SOL"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$btc $Eth $SOL", {"BTC", "ETH", "SOL"}),  # cashtags in any case
        ("BTC and ETH", {"BTC", "ETH"}),
        ("btc and eth", set()),  # symbols are upper-case only
        ("sol is shining", set()),  # lower-case "sol" is not Solana
        ("Sol y playa", set()),
        ("SOL pumps", {"SOL"}),
        ("BTCUSDT XBTC ETH2", set()),  # whole words only
        ("BTC's dominance", {"BTC"}),
        ("#BTC #bitcoin", {"BTC"}),
        ("BITCOIN, ethereum and SoLaNa", {"BTC", "ETH", "SOL"}),  # names and aliases in any case
        ("ether.js", {"ETH"}),
        ("bitcoiners", set()),
        ("\U0001d401\U0001d413\U0001d402 and \uff25\uff34\uff28", {"BTC", "ETH"}),  # NFKC: bold, fullwidth
        ("\uff04sol", {"SOL"}),  # fullwidth dollar sign
        ("\U0001d5bb\U0001d5c2\U0001d5cd\U0001d5bc\U0001d5c8\U0001d5c2\U0001d5c7", {"BTC"}),  # sans "bitcoin"
        ("", set()),
    ],
)
def test_assets_in(matcher: AssetMatcher, text: str, expected: set[str]) -> None:
    assert matcher.assets_in(text) == expected


def test_longest_name_wins(matcher: AssetMatcher) -> None:
    # BCH is not tracked: "Bitcoin Cash" is still not a Bitcoin mention.
    assert matcher.assets_in("Bitcoin Cash forks again") == frozenset()
    assert matcher.assets_in("bitcoin   cash and Bitcoin") == {"BTC"}
    with_bch = AssetMatcher.from_aliases(ALIASES, ["BTC", "BCH"])
    assert with_bch.assets_in("BITCOIN CASH") == {"BCH"}
    assert with_bch.assets_in("Bitcoin vs Bitcoin Cash") == {"BTC", "BCH"}


def test_matcher_without_aliases_and_direct_construction() -> None:
    bare = AssetMatcher.from_aliases(ALIASES, ["DOGE"])
    assert bare.symbols == {"DOGE"}
    assert bare.assets_in("DOGE $doge dogecoin") == {"DOGE"}
    direct = AssetMatcher(symbols=frozenset({"btc"}), names={"  Bitcoin  ": "btc"})
    assert direct.symbols == {"BTC"}
    assert dict(direct.names) == {"bitcoin": "BTC"}
    assert direct.assets_in("bitcoin") == {"BTC"}


def test_matcher_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="at least one asset"):
        AssetMatcher(symbols=frozenset(), names={})
    with pytest.raises(ValueError, match="2-15 upper-case"):
        AssetMatcher(symbols=frozenset({"B-T"}), names={})
    with pytest.raises(ValueError, match="empty name"):
        AssetMatcher(symbols=frozenset({"BTC"}), names={" ": "BTC"})
    with pytest.raises(ValueError, match="points to both"):
        AssetMatcher(symbols=frozenset({"BTC", "ETH"}), names={"coin": "BTC", "COIN": "ETH"})
    folded = AliasesFile(assets={"BTC": ["bitcoin"], "ETH": ["\uff42\uff49\uff54\uff43\uff4f\uff49\uff4e"]})
    with pytest.raises(ValueError, match="belongs to both"):
        AssetMatcher.from_aliases(folded, ["BTC"])  # same name after NFKC


def _post(n: int, time_us: int, text: str = "", *, did: str = "did:plc:a", link_only: bool = False) -> Post:
    return Post(
        did=did, uri=f"at://{did}/app.bsky.feed.post/{n}", text=text, time_us=time_us, link_only=link_only
    )


def _rows(rows: list[BucketCount]) -> dict[tuple[int, str], tuple[int, int, int]]:
    base = datetime.fromtimestamp(T0 / 1_000_000, tz=UTC)
    return {
        (int((row.bucket - base).total_seconds()) // 60, row.asset): (
            row.mentions,
            row.unique_authors,
            row.spam_filtered,
        )
        for row in rows
    }


BTC = frozenset({"BTC"})


def test_counts_with_zero_rows_and_bucket_times() -> None:
    counter = BucketCounter(assets=["btc", "ETH"])
    counter.add(_post(1, T0 + 1, "BTC one", did="did:plc:a"), BTC)
    counter.add(_post(2, T0 + 2 * MIN_US, "BTC two", did="did:plc:b"), BTC)
    counter.add(_post(3, T0 + 3 * MIN_US, "BTC three", did="did:plc:a"), frozenset({"BTC", "DOGE"}))
    counter.add(_post(4, T0 + 16 * MIN_US, "nothing"), frozenset())  # second bucket: posts, no mentions
    counter.add(_post(5, T0 + 31 * MIN_US, "BTC open bucket"), BTC)
    rows = counter.flush(T0 + 31 * MIN_US)
    assert [row.bucket for row in rows] == [datetime(2026, 12, 15, 0, 0, tzinfo=UTC)] * 2 + [
        datetime(2026, 12, 15, 0, 15, tzinfo=UTC)
    ] * 2
    assert _rows(rows) == {
        (0, "BTC"): (3, 2, 0),
        (0, "ETH"): (0, 0, 0),
        (15, "BTC"): (0, 0, 0),
        (15, "ETH"): (0, 0, 0),
    }
    assert [row.posts for row in rows] == [3, 3, 1, 1]
    assert _rows(counter.flush(T0 + 45 * MIN_US)) == {(30, "BTC"): (1, 1, 0), (30, "ETH"): (0, 0, 0)}


def test_bucket_without_posts_yields_no_rows() -> None:
    counter = BucketCounter(assets=["BTC"])
    counter.add(_post(1, T0, "BTC"), BTC)
    counter.add(_post(2, T0 + 40 * MIN_US, "BTC"), BTC)  # nothing seen in 00:15-00:30: a gap, not zero
    assert sorted(_rows(counter.flush(T0 + 60 * MIN_US))) == [(0, "BTC"), (30, "BTC")]


def test_duplicate_text_within_an_hour_is_spam() -> None:
    counter = BucketCounter(assets=["BTC"], bucket_s=3600)
    counter.add(_post(1, T0, "Buy BTC now", did="did:plc:a"), BTC)
    counter.add(_post(2, T0 + 30 * MIN_US, "Buy  BTC\nnow ", did="did:plc:b"), BTC)  # whitespace collapsed
    counter.add(_post(3, T0 + 59 * MIN_US, "buy btc now BTC", did="did:plc:c"), BTC)  # different text
    assert _rows(counter.flush(T0 + 60 * MIN_US)) == {(0, "BTC"): (2, 2, 1)}
    counter.add(_post(4, T0 + 89 * MIN_US, "Buy BTC now", did="did:plc:d"), BTC)  # 59 min after post 2
    counter.add(_post(5, T0 + 149 * MIN_US, "Buy BTC now", did="did:plc:e"), BTC)  # 60 min after post 4: ok
    assert _rows(counter.flush(T0 + 180 * MIN_US)) == {(60, "BTC"): (0, 0, 1), (120, "BTC"): (1, 1, 0)}


def test_author_hour_cap() -> None:
    counter = BucketCounter(assets=["BTC", "ETH"], bucket_s=3600, author_hour_cap=10)
    for n in range(12):
        counter.add(_post(n, T0 + n * MIN_US, f"BTC post {n}"), BTC)
    counter.add(_post(99, T0 + 20 * MIN_US, "ETH is fine"), frozenset({"ETH"}))  # cap is per asset
    counter.add(_post(50, T0 + 30 * MIN_US, "BTC from someone else", did="did:plc:z"), BTC)
    assert _rows(counter.flush(T0 + 60 * MIN_US)) == {(0, "BTC"): (11, 2, 2), (0, "ETH"): (1, 1, 0)}
    # Sliding hour: minute 61 still sees 10 mentions in (1, 61] (spam), minute 71 only one in (11, 71].
    counter.add(_post(100, T0 + 61 * MIN_US, "BTC later"), BTC)
    counter.add(_post(101, T0 + 71 * MIN_US, "BTC much later"), BTC)
    assert _rows(counter.flush(T0 + 120 * MIN_US))[(60, "BTC")] == (1, 1, 1)


def test_link_only_posts_are_spam() -> None:
    counter = BucketCounter(assets=["BTC"])
    counter.add(_post(1, T0, "$BTC https://example.com/x", link_only=True), BTC)
    counter.add(_post(2, T0 + 1, "BTC is up"), BTC)
    assert _rows(counter.flush(T0 + 15 * MIN_US)) == {(0, "BTC"): (1, 1, 1)}


def test_uri_counts_once_and_late_posts_are_dropped() -> None:
    counter = BucketCounter(assets=["BTC"])
    post = _post(1, T0 + MIN_US, "BTC replayed")
    counter.add(post, BTC)
    counter.add(post, BTC)  # replay after a reconnect with the cursor
    assert counter.replayed == 1
    assert _rows(counter.flush(T0 + 15 * MIN_US)) == {(0, "BTC"): (1, 1, 0)}
    counter.add(post, BTC)  # replay into a bucket that is already reported
    counter.add(_post(2, T0 + 14 * MIN_US, "BTC late"), BTC)
    assert counter.late == 2
    assert counter.flush(T0 + 15 * MIN_US) == []
    assert counter.flush(T0) == []  # flushing backwards does nothing
    assert counter.flush(T0 + 30 * MIN_US) == []  # the late posts opened nothing


def test_fixture_replay_is_not_double_counted() -> None:
    recorded = [
        event
        for line in (DATA / "jetstream_v1.jsonl").read_text(encoding="utf-8").splitlines()
        if isinstance(event := parse_event(line), Post)
    ]
    posts = [replace(post, text=f"BTC post {n}") for n, post in enumerate(recorded)]  # texts are not recorded
    newest = max(post.time_us for post in posts)
    end = newest - newest % 900_000_000 + 900_000_000
    once, replayed = BucketCounter(assets=["BTC"]), BucketCounter(assets=["BTC"])
    for post in posts:
        once.add(post, BTC)
    for post in posts + posts[50:]:  # a reconnect replays the second half
        replayed.add(post, BTC)
    rows = replayed.flush(end)
    assert rows == once.flush(end)
    assert sum(row.posts for row in rows) == len({post.uri for post in posts}) == 100
    assert sum(row.mentions + row.spam_filtered for row in rows) == 100
    assert replayed.replayed == 50


def test_counter_rejects_bad_parameters() -> None:
    with pytest.raises(ValueError, match="must divide an hour"):
        BucketCounter(assets=["BTC"], bucket_s=700)  # does not divide an hour
    with pytest.raises(ValueError, match="from 60 to 3600"):
        BucketCounter(assets=["BTC"], bucket_s=30)
    with pytest.raises(ValueError, match="author_hour_cap must be at least 1"):
        BucketCounter(assets=["BTC"], author_hour_cap=0)
    with pytest.raises(ValueError, match="at least one asset"):
        BucketCounter(assets=[])
    with pytest.raises(ValueError, match="before_us must be"):
        BucketCounter(assets=["BTC"]).flush(-1)
    assert HOUR_US == 3_600_000_000

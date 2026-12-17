"""Dynamic watchlist plan (M8, SPEC §B.7): precedence user > holding > seed > universe, protected and
pinned rows never deactivated (app/universe/watchlist.py)."""

from __future__ import annotations

import random

import pytest

from app.universe.watchlist import (
    SOURCE_PRECEDENCE,
    WatchEntry,
    WatchPlan,
    desired_source,
    plan_watchlist,
    remove_user_entry,
    watchlist_digest,
)

NONE: frozenset[str] = frozenset()


def _row(asset: str, source: str, *, pinned: bool = False, active: bool = True) -> WatchEntry:
    return WatchEntry(asset=asset, source=source, pinned=pinned, active=active)


def _plan(
    current: list[WatchEntry],
    *,
    universe: tuple[str, ...] = (),
    holdings: frozenset[str] = NONE,
    seed: frozenset[str] = NONE,
    protected: frozenset[str] = NONE,
) -> WatchPlan:
    return plan_watchlist(current, universe=universe, holdings=holdings, seed=seed, protected=protected)


def _apply(current: list[WatchEntry], plan: WatchPlan) -> dict[str, WatchEntry]:
    rows = {row.asset: row for row in current}
    for entry in (*plan.activate, *plan.update_source):
        rows[entry.asset] = entry
    for asset in plan.deactivate:
        old = rows[asset]
        rows[asset] = WatchEntry(asset=asset, source=old.source, pinned=old.pinned, active=False)
    return rows


def test_source_precedence() -> None:
    assert SOURCE_PRECEDENCE == ("user", "holding", "seed", "universe")
    every = {"holdings": {"A"}, "seed": {"A"}, "protected": {"A"}, "universe": {"A"}}
    assert desired_source("A", user=True, **every) == "user"
    assert desired_source("A", user=False, **every) == "holding"
    assert desired_source("A", user=False, **{**every, "holdings": set()}) == "seed"
    assert desired_source("A", user=False, holdings=(), seed=(), protected={"A"}, universe={"A"}) == "seed"
    assert desired_source("A", user=False, holdings=(), seed=(), protected=(), universe={"A"}) == "universe"
    assert desired_source("A", user=False, holdings=(), seed=(), protected=(), universe=()) is None


def test_new_universe_asset_is_activated_and_dropped_one_deactivated() -> None:
    plan = _plan([_row("OLD", "universe"), _row("KEEP", "universe")], universe=("KEEP", "NEW"))
    assert plan.activate == (_row("NEW", "universe"),)
    assert plan.deactivate == ("OLD",)
    assert plan.update_source == ()
    assert plan.changed


def test_unchanged_watchlist_gives_empty_plan() -> None:
    plan = _plan([_row("BTC", "seed"), _row("SOL", "universe")], universe=("SOL",), seed=frozenset({"BTC"}))
    assert not plan.changed


def test_rows_change_source_with_their_reasons() -> None:
    current = [_row("SOL", "universe"), _row("ADA", "holding"), _row("BTC", "seed")]
    plan = _plan(
        current, universe=("ADA", "BTC"), holdings=frozenset({"SOL", "BTC"}), seed=frozenset({"BTC"})
    )
    assert plan.update_source == (_row("ADA", "universe"), _row("BTC", "holding"), _row("SOL", "holding"))
    assert plan.deactivate == ()


def test_closed_position_without_other_reason_is_deactivated() -> None:
    assert _plan([_row("ADA", "holding")]).deactivate == ("ADA",)


def test_user_entries_stay_and_keep_their_source() -> None:
    current = [_row("SOL", "user", pinned=True), _row("ADA", "user", pinned=True)]
    plan = _plan(current, universe=("SOL",), holdings=frozenset({"ADA"}), seed=frozenset({"ADA"}))
    assert not plan.changed


def test_pinned_row_is_not_deactivated() -> None:
    assert _plan([_row("DOT", "universe", pinned=True)]).deactivate == ()


def test_seed_rows_are_never_deactivated_or_downgraded() -> None:
    # Seeding is insert-only: a seed row stays when its asset left config/watchlist.yaml.
    current = [_row("BTC", "seed"), _row("LEGACY", "seed")]
    plan = _plan(current, universe=("BTC", "LEGACY"), seed=frozenset({"BTC"}))
    assert not plan.changed
    assert not _plan(current).changed


def test_protected_assets_are_watched_and_never_removed() -> None:
    current = [_row("XRP", "universe"), _row("DOGE", "user", active=False)]
    plan = _plan(current, protected=frozenset({"XRP", "DOGE", "LINK"}))
    assert plan.deactivate == ()
    assert plan.update_source == (_row("XRP", "seed"),)
    assert plan.activate == (_row("DOGE", "seed"), _row("LINK", "seed"))


def test_removed_user_entry_returns_only_with_another_reason() -> None:
    removed = _row("SOL", "user", active=False)
    assert _plan([removed], universe=("SOL",)).activate == (_row("SOL", "universe"),)
    assert not _plan([removed]).changed
    # An old pin does not come back with a re-activated row.
    old_pin = _row("SOL", "universe", pinned=True, active=False)
    assert _plan([old_pin], holdings=frozenset({"SOL"})).activate == (_row("SOL", "holding"),)


def test_duplicate_rows_raise() -> None:
    with pytest.raises(ValueError, match="more than one"):
        _plan([_row("BTC", "seed"), _row("BTC", "universe")])


def test_invalid_source_raises() -> None:
    with pytest.raises(ValueError, match="source"):
        _row("BTC", "paper")


def test_remove_user_entry_falls_back_to_next_reason() -> None:
    entry = _row("SOL", "user", pinned=True)
    kwargs: dict[str, frozenset[str]] = {"universe": NONE, "holdings": NONE, "seed": NONE, "protected": NONE}
    assert remove_user_entry(entry, **{**kwargs, "holdings": frozenset({"SOL"})}) == _row("SOL", "holding")
    assert remove_user_entry(entry, **{**kwargs, "protected": frozenset({"SOL"})}) == _row("SOL", "seed")
    assert remove_user_entry(entry, **{**kwargs, "universe": frozenset({"SOL"})}) == _row("SOL", "universe")
    assert remove_user_entry(entry, **kwargs) == _row("SOL", "user", active=False)
    with pytest.raises(ValueError, match="no user entry"):
        remove_user_entry(_row("BTC", "seed"), **kwargs)
    with pytest.raises(ValueError, match="no user entry"):
        remove_user_entry(_row("SOL", "user", active=False), **kwargs)


def test_property_reasons_are_watched_with_the_first_source() -> None:
    rng = random.Random(8)
    assets = [f"A{i}" for i in range(12)]
    for _ in range(500):

        def pick() -> frozenset[str]:
            return frozenset(a for a in assets if rng.random() < 0.25)

        current = [
            _row(
                a,
                rng.choice(SOURCE_PRECEDENCE),
                pinned=rng.random() < 0.2,
                active=rng.random() < 0.7,
            )
            for a in assets
            if rng.random() < 0.6
        ]
        universe, holdings, seed, protected = pick(), pick(), pick(), pick()
        plan = _plan(current, universe=tuple(universe), holdings=holdings, seed=seed, protected=protected)
        after = _apply(current, plan)
        before = {row.asset: row for row in current}
        for asset in universe | holdings | seed | protected:
            assert after[asset].active
        for asset in protected:
            assert after[asset].source in ("user", "holding", "seed")
        for asset, row in before.items():
            kept = row.active and (row.pinned or row.source in ("user", "seed") or asset in protected)
            if kept:
                assert after[asset].active
            if row.active and row.source == "user":
                assert after[asset] == row
        users = {asset for asset, row in before.items() if row.active and row.source == "user"}
        for asset in holdings - users:
            assert after[asset].source == "holding"
        for asset in (seed | protected) - users - holdings:
            assert after[asset].source == "seed"
        assert set(plan.deactivate).isdisjoint(protected | holdings | seed | universe | users)


def test_watchlist_digest() -> None:
    markets = [(2, "ETHUSDT"), (1, "BTCUSDT"), (3, "BTCIDR")]
    digest = watchlist_digest(markets)
    assert len(digest) == 64
    assert watchlist_digest(reversed(markets)) == digest
    assert watchlist_digest([*markets, (1, "BTCUSDT")]) == digest
    assert watchlist_digest([*markets, (4, "SOLUSDT")]) != digest
    assert watchlist_digest([]) != digest

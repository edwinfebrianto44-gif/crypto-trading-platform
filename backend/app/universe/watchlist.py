"""Dynamic watchlist (M8, SPEC §B.7): which assets are watched, and why.

One row per asset. Its ``source`` is the first reason in ``SOURCE_PRECEDENCE`` that holds:

- ``user``: added with ``/watchlist tambah`` (the row is also ``pinned``); only the user removes it;
- ``holding``: an open position;
- ``seed``: in ``config/watchlist.yaml``, an active row stored with source ``seed`` (seeding is
  insert-only, and migration 0018 gives every existing row this source), or an asset of the active paper run
  (``protected``; the source CHECK has no own value for it);
- ``universe``: in the discovered top N.

``plan_watchlist`` turns the stored rows and the current reasons into one plan: watch every asset with a
reason, give each row the source of its first reason, and stop watching active rows without any reason unless
they are pinned or protected (SPEC: universe rows that dropped out are deactivated unless pinned, held, seed
or paper-run asset). Universe and holding rows thus come and go with their reason; user rows, seed rows,
pinned rows and paper-run assets are never deactivated by the plan.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

SOURCE_PRECEDENCE = ("user", "holding", "seed", "universe")


@dataclass(frozen=True, slots=True)
class WatchEntry:
    asset: str
    source: str
    pinned: bool
    active: bool

    def __post_init__(self) -> None:
        if self.source not in SOURCE_PRECEDENCE:
            raise ValueError(f"source must be one of {', '.join(SOURCE_PRECEDENCE)}, not {self.source!r}")


@dataclass(frozen=True, slots=True)
class WatchPlan:
    """``activate``: new rows and inactive rows to (re)activate, with their source; ``deactivate``: assets to
    switch off (``removed_at``); ``update_source``: active rows whose source changes. Sorted by asset."""

    activate: tuple[WatchEntry, ...]
    deactivate: tuple[str, ...]
    update_source: tuple[WatchEntry, ...]

    @property
    def changed(self) -> bool:
        return bool(self.activate or self.deactivate or self.update_source)


def desired_source(
    asset: str,
    *,
    user: bool,
    holdings: Collection[str],
    seed: Collection[str],
    protected: Collection[str],
    universe: Collection[str],
) -> str | None:
    """The first reason in ``SOURCE_PRECEDENCE`` order to watch ``asset``, or None without any."""
    if user:
        return "user"
    if asset in holdings:
        return "holding"
    if asset in seed or asset in protected:
        return "seed"
    if asset in universe:
        return "universe"
    return None


def plan_watchlist(
    current: Sequence[WatchEntry],
    *,
    universe: Sequence[str],
    holdings: frozenset[str],
    seed: frozenset[str],
    protected: frozenset[str],
) -> WatchPlan:
    """The changes that make ``current`` (every stored row, active or not) match the reasons.

    ``universe``: included assets of the latest discovery; ``holdings``: assets with an open position;
    ``seed``: assets of ``config/watchlist.yaml``; ``protected``: assets of the active paper run.
    A user entry is an active row with source ``user``; an inactive one was removed by the user. An active
    row with source ``seed`` stays a seed row even when its asset left ``config/watchlist.yaml``.
    """
    counts = Counter(entry.asset for entry in current)
    duplicates = sorted(asset for asset, count in counts.items() if count > 1)
    if duplicates:
        raise ValueError(f"more than one watchlist row for {', '.join(duplicates)}")
    rows = {entry.asset: entry for entry in current}
    listed = frozenset(universe)
    seeded = seed | {entry.asset for entry in current if entry.active and entry.source == "seed"}
    assets = set(rows) | listed | holdings | seed | protected
    activate: list[WatchEntry] = []
    deactivate: list[str] = []
    update: list[WatchEntry] = []
    for asset in sorted(assets):
        row = rows.get(asset)
        user = row is not None and row.active and row.source == "user"
        source = desired_source(
            asset, user=user, holdings=holdings, seed=seeded, protected=protected, universe=listed
        )
        if row is None or not row.active:
            if source is not None:
                # A re-activated row is no user entry, so an old pin does not carry over.
                activate.append(WatchEntry(asset=asset, source=source, pinned=False, active=True))
        elif source is None:
            if not row.pinned and asset not in protected:
                deactivate.append(asset)
        elif source != row.source:
            update.append(WatchEntry(asset=asset, source=source, pinned=row.pinned, active=True))
    return WatchPlan(activate=tuple(activate), deactivate=tuple(deactivate), update_source=tuple(update))


def remove_user_entry(
    entry: WatchEntry,
    *,
    universe: Collection[str],
    holdings: Collection[str],
    seed: Collection[str],
    protected: Collection[str],
) -> WatchEntry:
    """The row after ``/watchlist hapus``: it falls back to its next reason, or is switched off without one.

    Raises ``ValueError`` for anything but an active user entry (only those can be removed).
    """
    if not (entry.active and entry.source == "user"):
        raise ValueError(f"{entry.asset} is no user entry")
    source = desired_source(
        entry.asset, user=False, holdings=holdings, seed=seed, protected=protected, universe=universe
    )
    if source is None:
        return WatchEntry(asset=entry.asset, source="user", pinned=False, active=False)
    return WatchEntry(asset=entry.asset, source=source, pinned=False, active=True)


def watchlist_digest(markets: Iterable[tuple[int, str]]) -> str:
    """SHA-256 (hex) of the sorted active ``(market_id, exchange_symbol)`` list (SPEC "reload <= 60 s").

    Ingestor and analysis compare it every ``UNIVERSE_RELOAD_INTERVAL_S`` to notice a watchlist change, so
    both must compute it with this function.
    """
    lines = "\n".join(f"{market_id}:{symbol}" for market_id, symbol in sorted(set(markets)))
    return hashlib.sha256(lines.encode()).hexdigest()

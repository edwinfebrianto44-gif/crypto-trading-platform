"""Verification of a news cluster (SPEC §B.1 step 5).

``official``: a member comes from an official source, or from the named exchange's own announcements (its
owner group is the exchange id). ``confirmed``: members from at least two distinct owner groups within 24 h.
Quotation between publishers is not detected, so two outlets repeating one report count as two.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

# Community posts are not independent publishers; they never confirm an item.
NON_CONFIRMING_TIERS: frozenset[str] = frozenset({"community"})
MIN_OWNER_GROUPS = 2


@dataclass(frozen=True, slots=True)
class ClusterMember:
    owner_group: str
    tier: str
    first_seen_at: datetime


def verification(
    members: Sequence[ClusterMember],
    *,
    now: datetime,
    window: timedelta = timedelta(hours=24),
    named_exchanges: Collection[str] = (),
) -> tuple[str, int, datetime | None]:
    """Return ``(verification, confirmations, confirmed_at)`` as of ``now``.

    ``confirmations``: the largest number of distinct owner groups seen within one ``window``.
    ``confirmed_at``: the first moment the item became official or confirmed, else None. Members first seen
    after ``now`` are ignored.
    """
    seen = sorted((m for m in members if m.first_seen_at <= now), key=lambda m: m.first_seen_at)
    exchanges = {code.lower() for code in named_exchanges}
    official_at = next(
        (m.first_seen_at for m in seen if m.tier == "official" or m.owner_group.lower() in exchanges), None
    )

    counted = [m for m in seen if m.owner_group.strip() and m.tier not in NON_CONFIRMING_TIERS]
    confirmations = 0
    confirmed_at: datetime | None = None
    for end in counted:
        groups = {
            m.owner_group.strip().lower()
            for m in counted
            if end.first_seen_at - window <= m.first_seen_at <= end.first_seen_at
        }
        confirmations = max(confirmations, len(groups))
        if confirmed_at is None and len(groups) >= MIN_OWNER_GROUPS:
            confirmed_at = end.first_seen_at

    if official_at is not None:
        first = official_at if confirmed_at is None else min(official_at, confirmed_at)
        return "official", confirmations, first
    if confirmed_at is not None:
        return "confirmed", confirmations, confirmed_at
    return "unverified", confirmations, None

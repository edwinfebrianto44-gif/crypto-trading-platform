"""Which news cluster is published to the orchestrator, when, and as what (SPEC §B.8 M9). Pure.

A cluster is routed as a whole: every relevant member gets ``route_news`` (touching the user = its assets ∩
open positions of ``utama``, its exchanges ∩ ``INTEL_USER_EXCHANGES``, or USDT/tether named) and the
strongest route wins; ties go to the earliest member, whose news time is the age of the story. The request
carries ``dedupe_key = group_key = news:<cluster_id>`` and ``level_rank`` P2 = 1 / P0 = 3, so a confirmed
cluster escalates its unconfirmed P2 once. Rules on top of ``route_news``:

- one request per cluster and rank: nothing when a request of this rank or higher was already published;
- never P0 for an unverified member (``route_news`` never does it; checked again here);
- never for a story older than ``PUBLISH_WINDOW`` of its priority (the orchestrator expiry of the kind:
  ``news_critical`` 6 h, ``news_important`` 2 h), measured from its news time to now.

The event ID is derived from cluster and priority, so a request published twice (restart) is delivered once.
Shadow is left unset: the orchestrator stores both kinds as shadow unless ``NOTIFY_PUSH_KINDS`` lists them.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from app.intel.route import VERIFIED, VERY_IMPACTS, NewsRoute, group_key, route_news, touches_user
from app.notifier.contracts import NewsAlertData
from app.notifier.messages import NotificationCategory, NotificationRequest, Priority, Severity

PRODUCER: Final = "news"
NAMESPACE: Final = uuid.UUID("5f0d2c8e-7b9a-4e61-a3c4-9d1e8b2f6a70")
PUBLISH_WINDOW: Final[Mapping[Priority, timedelta]] = {
    Priority.P0: timedelta(hours=6),
    Priority.P2: timedelta(hours=2),
}
SEVERITY: Final[Mapping[Priority, Severity]] = {Priority.P0: Severity.CRITICAL, Priority.P2: Severity.WARNING}
MAX_SOURCES: Final = 8  # distinct publishers listed in the data (the template shows 4)
_HOLDING = re.compile(r"[A-Z0-9]{2,15}")


@dataclass(frozen=True, slots=True)
class Member:
    """A cluster member as stored, with its source (GDELT: ``owner_group`` is the article's publisher)."""

    id: int
    cluster_id: int
    title: str
    url: str
    source_code: str
    source_name: str
    source_kind: str
    tier: str
    owner_group: str
    published_at: datetime | None
    first_seen_at: datetime
    categories: tuple[str, ...]
    assets: tuple[str, ...]
    exchanges: tuple[str, ...]
    impact: str
    relevant: bool
    verification: str
    confirmations: int
    assessed_by: str
    llm_assets: tuple[str, ...] = ()  # assets Gemini added: never make an item P0


@dataclass(frozen=True, slots=True)
class Publication:
    item_id: int  # the representative member
    cluster_id: int
    route: NewsRoute
    event_id: uuid.UUID
    request: NotificationRequest


def event_id(cluster_id: int, priority: Priority) -> uuid.UUID:
    """Deterministic outbox event ID of a cluster's request at ``priority``."""
    return uuid.uuid5(NAMESPACE, f"news:{cluster_id}:{priority.value}")


def news_time(member: Member) -> datetime:
    """When the story appeared: the publication time when known and before first sight, else first sight."""
    if member.published_at is not None and member.published_at < member.first_seen_at:
        return member.published_at
    return member.first_seen_at


def route_item(
    *,
    impact: str,
    verification: str,
    relevant: bool,
    assets: Collection[str],
    exchanges: Collection[str],
    llm_assets: Collection[str],
    open_assets: Collection[str],
    user_exchanges: Collection[str],
) -> NewsRoute:
    """``route_news`` of one item. For a VERY_* impact only the rule assets count as touching the user, so
    an asset Gemini added can never make an item P0."""
    counted = [a for a in assets if a not in llm_assets] if impact in VERY_IMPACTS else list(assets)
    return route_news(
        impact=impact,
        verification=verification,
        relevant=relevant,
        touches_user=touches_user(counted, exchanges, open_assets=open_assets, user_exchanges=user_exchanges),
    )


def member_route(
    member: Member, *, open_assets: Collection[str], user_exchanges: Collection[str]
) -> NewsRoute:
    return route_item(
        impact=member.impact,
        verification=member.verification,
        relevant=member.relevant,
        assets=member.assets,
        exchanges=member.exchanges,
        llm_assets=member.llm_assets,
        open_assets=open_assets,
        user_exchanges=user_exchanges,
    )


def best_route(
    members: Sequence[Member], *, open_assets: Collection[str], user_exchanges: Collection[str]
) -> tuple[Member, NewsRoute] | None:
    """The strongest route of the relevant members (earliest member on ties); None without one."""
    best: tuple[Member, NewsRoute] | None = None
    for member in sorted(members, key=lambda m: (m.first_seen_at, m.id)):
        if not member.relevant:
            continue
        route = member_route(member, open_assets=open_assets, user_exchanges=user_exchanges)
        if best is None or route.level_rank > best[1].level_rank:
            best = (member, route)
    return best


def in_window(member: Member, priority: Priority, *, now: datetime) -> bool:
    window = PUBLISH_WINDOW.get(priority)
    return window is not None and now - news_time(member) <= window


def plan(
    members: Sequence[Member],
    *,
    now: datetime,
    positions: Mapping[str, Decimal | None],
    user_exchanges: Collection[str],
    published_rank: int = 0,
) -> Publication | None:
    """The request to publish for one cluster now, or None (see the module docstring). ``positions``: open
    positions of ``utama`` (asset -> cost basis IDR, None when unknown); ``published_rank``: the highest
    ``level_rank`` already published for the cluster (0: none)."""
    found = best_route(members, open_assets=positions.keys(), user_exchanges=user_exchanges)
    if found is None:
        return None
    rep, route = found
    if route.kind is None or route.level_rank <= published_rank:
        return None
    if route.priority is Priority.P0 and rep.verification not in VERIFIED:
        return None
    if not in_window(rep, route.priority, now=now):
        return None
    request = build_request(rep, members, route, positions=positions)
    return Publication(rep.id, rep.cluster_id, route, event_id(rep.cluster_id, route.priority), request)


def build_request(
    rep: Member,
    members: Sequence[Member],
    route: NewsRoute,
    *,
    positions: Mapping[str, Decimal | None],
) -> NotificationRequest:
    """``NewsAlertData`` of the cluster around its representative ``rep``."""
    if route.kind is None:
        raise ValueError("a P3 route is never published")
    ordered = sorted(members, key=lambda m: (m.first_seen_at, m.id))
    relevant = [rep, *(m for m in ordered if m.relevant and m.id != rep.id)]
    assets = _unique(a for m in relevant for a in m.assets)
    exchanges = _unique(e for m in relevant for e in m.exchanges)
    held = [a for a in assets if a in positions]
    data: NewsAlertData = {
        "item_id": rep.id,
        "cluster_id": rep.cluster_id,
        "title": rep.title,
        "url": rep.url,
        "sources": _sources(ordered),
        "published_at": rep.published_at.isoformat() if rep.published_at is not None else None,
        "first_seen_at": rep.first_seen_at.isoformat(),
        "assets": list(assets),
        "exchanges": list(exchanges),
        "impact": rep.impact,
        "reason": {
            "categories": list(_unique(c for m in relevant for c in m.categories)),
            "verification": rep.verification,
            "confirmations": rep.confirmations,
        },
        "confirmed": rep.verification in VERIFIED,
        "reaction": None,  # computed 4-6 h after first sight, long after the request
        "related_positions": [_position(asset, positions[asset]) for asset in held],
        "assessed_by": rep.assessed_by,
    }
    holding = next((a for a in held if _HOLDING.fullmatch(a)), None)
    return NotificationRequest(
        kind=route.kind,
        severity=SEVERITY[route.priority],
        data=dict(data),
        category=NotificationCategory.NEWS,
        priority=route.priority,
        dedupe_key=group_key(rep.cluster_id),
        group_key=group_key(rep.cluster_id),
        level_rank=route.level_rank,
        holding_asset=holding,
    )


def _sources(members: Sequence[Member]) -> list[dict[str, object]]:
    """One entry per publisher (owner group), earliest first."""
    seen: dict[str, dict[str, object]] = {}
    for member in members:
        owner = member.owner_group.strip().lower()
        if not owner or owner in seen:
            continue
        name = member.owner_group if member.source_kind == "gdelt" else member.source_name
        seen[owner] = {
            "name": name,
            "code": member.source_code,
            "tier": member.tier,
            "first_seen_at": member.first_seen_at.isoformat(),
        }
    return list(seen.values())[:MAX_SOURCES]


def _position(asset: str, cost_basis: Decimal | None) -> dict[str, str]:
    return {"asset": asset} if cost_basis is None else {"asset": asset, "cost_basis_idr": str(cost_basis)}


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(v for v in values if v))

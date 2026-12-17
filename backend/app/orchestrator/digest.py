"""Release plans for held rows (SPEC M4 §B.3 release loop): group merges, P1 catch-up and the digest.

``plan_release`` gets the queued rows that are due (``deliver_after <= now``) and returns the messages to
send, in lane order P0 -> P1 -> P2 (command replies are never queued). The caller applies each plan:

- ``members`` empty: nothing to send, only mark ``expired``;
- ``composite`` (``digest``, ``p1_catchup``): insert one new row with ``kind``, ``priority``, ``silent`` and
  ``data``, send it, and mark every member ``aggregated`` into it;
- otherwise ``members[0]`` (the leader) is sent with ``data`` and the other members are aggregated into it.

Members whose content went out also get ``sent_at`` (see ``state.Row.delivered``). ``expired`` rows of every
plan become ``expired``. ``HeldItem.data`` is the row's data merged with the rows aggregated into it
(``merge_member_data``), so siblings that joined a queued row reach the message.

Rules: rows past ``expires_at`` expire; P3 rows are never sent (they expire). P0 groups go out at once. P1
groups share the budget ``p1_max_per_hour - sent_p1_last_hour``: when budget-held rows wait or more groups are
due than slots, the last slot becomes one ``p1_catchup`` listing at most ``CATCHUP_LISTED`` rows (the rest
counted); with no slot nothing P1 is sent. Outside quiet hours, a scheduled P2 (report C) goes out as its own
message and all other due P2 rows form one silent digest: the first ``p2_max_per_hour`` entries in full,
the next ``DIGEST_SHORT_MAX`` as one line each, the rest counted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, cast

from app.notifier.contracts import CatchupData, DigestData, HeldEntry
from app.notifier.messages import NotificationKind, Priority
from app.orchestrator.decide import Reason
from app.orchestrator.policy import COMPOSITE_KINDS, PRIORITY_RANK, Route, policy_for
from app.orchestrator.quiet import in_quiet_hours, require_aware

if TYPE_CHECKING:
    import uuid

    from app.orchestrator.state import OrchestratorConfig

CATCHUP_LISTED: Final = 10
DIGEST_SHORT_MAX: Final = 20
# Digest sections in the order of the skeleton: risk, opportunities, unconfirmed news, other market moves.
DIGEST_KIND_ORDER: Final = (
    NotificationKind.RISK_LEVEL_CHANGED,
    NotificationKind.RISK_REMINDER,
    NotificationKind.OPPORTUNITY_REPORT,
    NotificationKind.NEWS_IMPORTANT,
    NotificationKind.MARKET_MOVE,
)


@dataclass(frozen=True, slots=True)
class HeldItem:
    id: uuid.UUID
    kind: NotificationKind
    priority: Priority
    reason: str  # hold reason (decide.Reason)
    requested_at: datetime
    expires_at: datetime | None
    group_key: str | None
    level_rank: int | None
    data: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ReleasePlan:
    kind: NotificationKind
    priority: Priority
    silent: bool
    members: tuple[uuid.UUID, ...]
    expired: tuple[uuid.UUID, ...]
    data: dict[str, Any]

    @property
    def composite(self) -> bool:
        """A new message built from the members (digest, catch-up) rather than the leader row itself."""
        return self.kind in COMPOSITE_KINDS

    @property
    def leader(self) -> uuid.UUID | None:
        """The member row that is sent with ``data`` (non-composite plans)."""
        return None if self.composite or not self.members else self.members[0]


def merge_member_data(datas: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Data of one message built from several rows of a group: the first (leader) row's data with ``members``
    = the ``members`` lists of all rows joined (``MarketMoveData``); a row without such a list adds its
    own data as one member. One row keeps its data unchanged."""
    if not datas:
        return {}
    merged = dict(datas[0])
    if len(datas) == 1:
        return merged
    members: list[Any] = []
    for data in datas:
        nested = data.get("members")
        if isinstance(nested, list):
            members.extend(nested)
        else:
            members.append({key: value for key, value in data.items() if key != "members"})
    merged["members"] = members
    return merged


def plan_release(
    items: Sequence[HeldItem], *, now: datetime, sent_p1_last_hour: int, config: OrchestratorConfig
) -> list[ReleasePlan]:
    """Plans for the due queued rows ``items``. ``sent_p1_last_hour``: orchestrated P1 messages (catch-ups
    included, direct system P1 not) sent within the hour before ``now``."""
    require_aware(now, "now")
    live = [item for item in items if not _expired(item, now) and item.priority != Priority.P3]
    live_ids = {item.id for item in live}
    gone = [item for item in items if item.id not in live_ids]
    by_priority = {priority: [i for i in live if i.priority == priority] for priority in Priority}

    p0 = [_group_plan(group) for group in _groups(by_priority[Priority.P0])]
    available = max(0, config.p1_max_per_hour - sent_p1_last_hour)
    p1 = _p1_plans(by_priority[Priority.P1], available=available, config=config)
    p2: list[ReleasePlan] = []
    if by_priority[Priority.P2] and not in_quiet_hours(now, config.quiet):
        due = by_priority[Priority.P2]
        scheduled = [item for item in due if policy_for(item.kind).route == Route.SCHEDULED]
        p2 = [_group_plan([item]) for item in scheduled]
        scheduled_ids = {item.id for item in scheduled}
        rest = [item for item in due if item.id not in scheduled_ids]
        if rest:
            p2.append(_digest_plan(rest, now=now, config=config))

    plans: list[ReleasePlan] = []
    for lane, priorities, fallback in (
        (p0, (Priority.P0,), None),
        (p1, (Priority.P1,), NotificationKind.P1_CATCHUP),
        (p2, (Priority.P2, Priority.P3), NotificationKind.DIGEST),
    ):
        expired = [item for item in gone if item.priority in priorities]
        plans.extend(_with_expired(lane, expired, fallback))
    return plans


# --- helpers ---------------------------------------------------------------------------------------------


def _expired(item: HeldItem, now: datetime) -> bool:
    return item.expires_at is not None and now > item.expires_at


def _leader_key(item: HeldItem) -> tuple[int, int, datetime]:
    return (
        PRIORITY_RANK[item.priority],
        -1 if item.level_rank is None else item.level_rank,
        item.requested_at,
    )


def _groups(items: Sequence[HeldItem]) -> list[list[HeldItem]]:
    """Items by ``group_key`` (no key: alone), leader first, groups oldest first."""
    keyed: dict[str, list[HeldItem]] = {}
    groups: list[list[HeldItem]] = []
    for item in sorted(items, key=lambda i: (i.requested_at, str(i.id))):
        if item.group_key is None:
            groups.append([item])
        elif item.group_key in keyed:
            keyed[item.group_key].append(item)
        else:
            keyed[item.group_key] = [item]
            groups.append(keyed[item.group_key])
    return [sorted(group, key=_leader_key, reverse=True) for group in groups]


def _oldest(group: Sequence[HeldItem]) -> datetime:
    return min(item.requested_at for item in group)


def _group_plan(group: Sequence[HeldItem]) -> ReleasePlan:
    leader = group[0]
    return ReleasePlan(
        kind=leader.kind,
        priority=leader.priority,
        silent=False,
        members=tuple(item.id for item in group),
        expired=(),
        data=merge_member_data([item.data for item in group]),
    )


def _p1_plans(items: Sequence[HeldItem], *, available: int, config: OrchestratorConfig) -> list[ReleasePlan]:
    if not items or available <= 0:
        return []
    waiting = [item for item in items if item.reason == Reason.BUDGET]
    groups = _groups([item for item in items if item.reason != Reason.BUDGET])
    if not waiting and len(groups) <= available:
        return [_group_plan(group) for group in groups]
    # The last slot carries everything that does not fit, budget-held rows first in time.
    alone = groups[: available - 1]
    rest = [*waiting, *(item for group in groups[available - 1 :] for item in group)]
    plans = [(_oldest(group), _group_plan(group)) for group in alone]
    plans.append((_oldest(rest), _catchup_plan(rest, config=config)))
    return [plan for _, plan in sorted(plans, key=lambda pair: pair[0])]


def _entry(group: Sequence[HeldItem]) -> dict[str, Any]:
    leader = group[0]
    return {
        "id": str(leader.id),
        "kind": str(leader.kind),
        "priority": str(leader.priority),
        "requested_at": leader.requested_at.isoformat(),
        "level_rank": leader.level_rank,
        "group_key": leader.group_key,
        "data": merge_member_data([item.data for item in group]),
    }


def _catchup_plan(items: Sequence[HeldItem], *, config: OrchestratorConfig) -> ReleasePlan:
    """``CatchupData``: one entry per held P1 row, oldest first, at most ``CATCHUP_LISTED`` (the rest only
    counted in ``remaining``), and the hourly budget ``max_per_hour``."""
    ordered = sorted(items, key=lambda i: (i.requested_at, str(i.id)))
    # The entries carry the ``HeldEntry`` keys plus ``id``, ``priority``, ``level_rank`` and ``group_key``,
    # as in the digest.
    entries = [_entry([item]) for item in ordered]
    data = CatchupData(
        items=cast("list[HeldEntry]", entries[:CATCHUP_LISTED]),
        remaining=max(0, len(entries) - CATCHUP_LISTED),
        max_per_hour=config.p1_max_per_hour,
    )
    return ReleasePlan(
        kind=NotificationKind.P1_CATCHUP,
        priority=Priority.P1,
        silent=False,
        members=tuple(item.id for item in ordered),
        expired=(),
        data=dict(data),
    )


def _section(kind: NotificationKind) -> int:
    return DIGEST_KIND_ORDER.index(kind) if kind in DIGEST_KIND_ORDER else len(DIGEST_KIND_ORDER)


def _digest_plan(items: Sequence[HeldItem], *, now: datetime, config: OrchestratorConfig) -> ReleasePlan:
    groups = sorted(
        _groups(items),
        key=lambda g: (_section(g[0].kind), -(g[0].level_rank or 0), g[0].requested_at, str(g[0].id)),
    )
    entries = [_entry(group) for group in groups]
    full = entries[: config.p2_max_per_hour]
    short = entries[config.p2_max_per_hour : config.p2_max_per_hour + DIGEST_SHORT_MAX]
    data = DigestData(
        since=min(item.requested_at for item in items).isoformat(),
        until=now.isoformat(),
        full=full,
        short=short,
        remaining=len(entries) - len(full) - len(short),
    )
    return ReleasePlan(
        kind=NotificationKind.DIGEST,
        priority=Priority.P2,
        silent=True,
        members=tuple(item.id for group in groups for item in group),
        expired=(),
        data=dict(data),
    )


def _with_expired(
    plans: list[ReleasePlan], expired: Sequence[HeldItem], fallback: NotificationKind | None
) -> list[ReleasePlan]:
    """Expired rows ride on the first plan of their lane, or on a plan without members."""
    if not expired:
        return plans
    ids = tuple(item.id for item in sorted(expired, key=lambda i: (i.requested_at, str(i.id))))
    if plans:
        return [replace(plans[0], expired=plans[0].expired + ids), *plans[1:]]
    first = expired[0]
    kind = fallback or first.kind
    priority = Priority.P2 if first.priority == Priority.P3 else first.priority
    silent = kind == NotificationKind.DIGEST
    return [ReleasePlan(kind=kind, priority=priority, silent=silent, members=(), expired=ids, data={})]

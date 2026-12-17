"""Kind policies of the notification orchestrator (SPEC M4 §B.3 kind tables, AGENT_DESIGN §10).

Every ``NotificationKind`` has exactly one ``KindPolicy``. The 32 kinds that existed before M4 are ``legacy``
and routed ``direct``: delivered exactly as before (at once, FIFO, ``NOTIFY_MAX_MESSAGE_AGE_S``, same Telegram
options); the orchestrator only records category, priority, dedupe key and template. Command replies are
direct too, old and new ones (reply lane: never shadow, never held). Every other new kind is ``orchestrated``
(report C ``scheduled``) and stored as shadow unless listed in ``NOTIFY_PUSH_KINDS``.

A dedupe window of zero means "event identity only": the key is ``event:<outbox_event_id>`` and the unique
outbox event ID already makes delivery exactly-once. ``expiry`` is the lifetime counted from the request when
the producer sets no ``expires_at``; ``None`` keeps the pre-M4 rule (``NOTIFY_MAX_MESSAGE_AGE_S``).

``has_renderer`` is False for kinds without a renderer in ``app.notifier.templates`` (``NO_RENDERER_KINDS``:
``community_spike`` M10, ``reply_chart`` M11). ``decide`` suppresses them first (reason ``no_renderer``), so
they are never rendered, sent, queued or aggregated; set it to True when the renderer is merged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from app.notifier.messages import NotificationCategory, NotificationKind, Priority


class Lane(StrEnum):
    """Send lanes in queue order (AGENT_DESIGN §10 rule 8): P0, command replies, P1, P2; P3 is never sent."""

    P0 = "p0"
    REPLY = "reply"
    P1 = "p1"
    P2 = "p2"
    P3 = "p3"


class Route(StrEnum):
    DIRECT = "direct"  # pre-M4 delivery, decisions only recorded
    ORCHESTRATED = "orchestrated"  # shadow, dedupe, correlation, quiet hours, budget, digest
    SCHEDULED = "scheduled"  # orchestrated, but a P2 at a fixed time is its own message, never in the digest


class LevelScale(StrEnum):
    """``level_rank`` scales; ranks are only compared inside one ``group_key``, so the scales never mix."""

    MARKET = "market"  # market alert severities
    RISK = "risk"  # portfolio risk levels (risk_rules v1)


LANE_ORDER: Final = (Lane.P0, Lane.REPLY, Lane.P1, Lane.P2, Lane.P3)
# Higher is more urgent.
PRIORITY_RANK: Final[Mapping[str, int]] = MappingProxyType(
    {Priority.P0: 3, Priority.P1: 2, Priority.P2: 1, Priority.P3: 0}
)
MARKET_LEVEL_RANK: Final[Mapping[str, int]] = MappingProxyType({"MODERATE": 1, "HIGH": 2, "EXTREME": 3})
# INSUFFICIENT has no rank: it is stored, never sent.
RISK_LEVEL_RANK: Final[Mapping[str, int]] = MappingProxyType(
    {"NORMAL": 0, "WATCH": 1, "ELEVATED": 2, "HIGH": 3, "CRITICAL": 4}
)
_LEVEL_RANKS: Final = {LevelScale.MARKET: MARKET_LEVEL_RANK, LevelScale.RISK: RISK_LEVEL_RANK}
# Market moves of a held asset (open position of portfolio utama) are raised P2 -> P1.
HOLDING_UPGRADE_KINDS: Final = frozenset({NotificationKind.MARKET_MOVE, NotificationKind.PRICE_MOVEMENT})
# Messages built by the release loop from held rows.
COMPOSITE_KINDS: Final = frozenset({NotificationKind.DIGEST, NotificationKind.P1_CATCHUP})


@dataclass(frozen=True, slots=True)
class KindPolicy:
    kind: NotificationKind
    category: NotificationCategory
    priority: Priority | None  # default when the request sets none; None only for replies
    route: Route
    dedupe_window: timedelta
    expiry: timedelta | None
    template: str
    legacy: bool
    # Values for kinds whose priority varies per request (market_move, risk_level_changed).
    dedupe_by_priority: tuple[tuple[Priority, timedelta], ...] = ()
    expiry_by_priority: tuple[tuple[Priority, timedelta], ...] = ()
    # False: no renderer exists yet; the kind is stored as suppressed/no_renderer and never rendered or sent.
    has_renderer: bool = True

    def dedupe_window_for(self, priority: Priority | None) -> timedelta:
        return next((window for p, window in self.dedupe_by_priority if p == priority), self.dedupe_window)

    def expiry_for(self, priority: Priority | None) -> timedelta | None:
        return next((expiry for p, expiry in self.expiry_by_priority if p == priority), self.expiry)


_K = NotificationKind
_C = NotificationCategory
_P = Priority
_MIN = timedelta(minutes=1)
_HOUR = timedelta(hours=1)
_EVENT_ONLY = timedelta(0)
_REPLY_EXPIRY = 15 * _MIN
# Templates A-E of TELEGRAM_COMMAND_DESIGN §8 are named by letter; every other template by its kind.
_LETTERS: Final = {
    _K.OPPORTUNITY_REPORT: "A",
    _K.RISK_LEVEL_CHANGED: "B",
    _K.REPORT_PORTFOLIO_DAILY: "C",
    _K.NEWS_CRITICAL: "D",
    _K.SYSTEM_HEALTH_REPORT: "E",
}


def _legacy(kind: NotificationKind, category: NotificationCategory, priority: Priority | None) -> KindPolicy:
    return KindPolicy(
        kind=kind,
        category=category,
        priority=priority,
        route=Route.DIRECT,
        dedupe_window=_EVENT_ONLY,
        expiry=None,
        template=_LETTERS.get(kind, kind.value),
        legacy=True,
    )


def _new(
    kind: NotificationKind,
    category: NotificationCategory,
    priority: Priority | None,
    *,
    dedupe: timedelta,
    expiry: timedelta,
    route: Route = Route.ORCHESTRATED,
    dedupe_by_priority: tuple[tuple[Priority, timedelta], ...] = (),
    expiry_by_priority: tuple[tuple[Priority, timedelta], ...] = (),
    has_renderer: bool = True,
) -> KindPolicy:
    return KindPolicy(
        kind=kind,
        category=category,
        priority=priority,
        route=route,
        dedupe_window=dedupe,
        expiry=expiry,
        template=_LETTERS.get(kind, kind.value),
        legacy=False,
        dedupe_by_priority=dedupe_by_priority,
        expiry_by_priority=expiry_by_priority,
        has_renderer=has_renderer,
    )


_SYSTEM_P1 = (
    _K.SERVICE_DOWN,
    _K.DATA_SOURCE_DOWN,
    _K.DATABASE_DOWN,
    _K.BACKUP_FAILED,
    _K.BOT_POLLING_BLOCKED,
    _K.PAPER_INCIDENT,
)
# Recoveries stay pushed (E2-3); E is the health report.
_SYSTEM_P3 = (
    _K.SYSTEM_ONLINE,
    _K.SERVICE_RECOVERED,
    _K.DATA_SOURCE_RECOVERED,
    _K.DATABASE_RECOVERED,
    _K.BACKUP_RECOVERED,
    _K.BOT_POLLING_RESUMED,
    _K.SYSTEM_HEALTH_REPORT,
    _K.TEST,
)
# The paper service keeps its own quiet hours, deterministic IDs and expiries.
_PAPER = (_K.PAPER_STARTED, _K.PAPER_TRADE, _K.PAPER_DAILY, _K.PAPER_WEEKLY, _K.PAPER_CLOSED)
_LEGACY_REPLIES = (
    _K.REPLY_HELP,
    _K.REPLY_STATUS,
    _K.REPLY_NOTICE,
    _K.REPLY_PORTFOLIO_RECORDED,
    _K.REPLY_PORTFOLIO_CONFIRM,
    _K.REPLY_PORTFOLIO_DONE,
    _K.REPLY_PORTFOLIO_PROBLEM,
    _K.REPLY_PORTFOLIO_HISTORY,
    _K.REPLY_PORTFOLIO_POSITIONS,
    _K.REPLY_PAPER,
)

_TABLE: Final = (
    *(_legacy(kind, _C.SYSTEM, _P.P1) for kind in _SYSTEM_P1),
    *(_legacy(kind, _C.SYSTEM, _P.P3) for kind in _SYSTEM_P3),
    # P1 when the asset is held (decide.classify); replaced by market_move with ALERT_ORCHESTRATOR_MODE=on.
    _legacy(_K.PRICE_MOVEMENT, _C.ANALYSIS, _P.P2),
    # Report C only with NOTIFY_VOLUME_TO_DIGEST=true.
    _legacy(_K.VOLUME_ANOMALY, _C.ANALYSIS, _P.P3),
    _legacy(_K.NEWS_DIGEST, _C.NEWS, _P.P2),
    *(_legacy(kind, _C.ANALYSIS, _P.P2) for kind in _PAPER),
    *(_legacy(kind, _C.REPLY, None) for kind in _LEGACY_REPLIES),
    # Containers built by the release loop from held rows.
    _new(_K.DIGEST, _C.ANALYSIS, _P.P2, dedupe=_EVENT_ONLY, expiry=2 * _HOUR),
    _new(_K.P1_CATCHUP, _C.ANALYSIS, _P.P1, dedupe=_EVENT_ONLY, expiry=2 * _HOUR),
    # Report C at NOTIFY_PORTFOLIO_REPORT_TIME_WIB, dedupe key report_c:<date>.
    _new(
        _K.REPORT_PORTFOLIO_DAILY,
        _C.PORTFOLIO,
        _P.P2,
        dedupe=24 * _HOUR,
        expiry=6 * _HOUR,
        route=Route.SCHEDULED,
    ),
    _new(_K.REPLY_SAMPLES, _C.REPLY, None, dedupe=_EVENT_ONLY, expiry=_REPLY_EXPIRY, route=Route.DIRECT),
    # dedupe alert:<id>, group move:<asset>:<up|down> plus the candle span.
    _new(
        _K.MARKET_MOVE,
        _C.ANALYSIS,
        _P.P2,
        dedupe=2 * _HOUR,
        expiry=2 * _HOUR,
        expiry_by_priority=((_P.P1, 30 * _MIN),),
    ),
    # CRITICAL P0, HIGH P1, WATCH/ELEVATED P2 (set by the producer); group risk:<asset>.
    _new(
        _K.RISK_LEVEL_CHANGED,
        _C.PORTFOLIO,
        _P.P2,
        dedupe=2 * _HOUR,
        expiry=2 * _HOUR,
        dedupe_by_priority=((_P.P0, 6 * _HOUR), (_P.P1, 30 * _MIN)),
        expiry_by_priority=((_P.P0, 30 * _MIN), (_P.P1, 30 * _MIN)),
    ),
    # dedupe remind:<asset>:<date>, group risk:<asset>.
    _new(_K.RISK_REMINDER, _C.PORTFOLIO, _P.P2, dedupe=24 * _HOUR, expiry=2 * _HOUR),
    # dedupe opp:<id>, group opp:<asset>; the producer sets expires_at = opportunities.expires_at.
    _new(_K.OPPORTUNITY_REPORT, _C.ANALYSIS, _P.P2, dedupe=2 * _HOUR, expiry=2 * _HOUR),
    _new(_K.REPLY_WATCHLIST, _C.REPLY, None, dedupe=_EVENT_ONLY, expiry=_REPLY_EXPIRY, route=Route.DIRECT),
    # dedupe and group news:<cluster_id>; level_rank P2 = 1, P0 = 3 so a confirmation escalates once.
    _new(_K.NEWS_CRITICAL, _C.NEWS, _P.P0, dedupe=6 * _HOUR, expiry=6 * _HOUR),
    _new(_K.NEWS_IMPORTANT, _C.NEWS, _P.P2, dedupe=2 * _HOUR, expiry=2 * _HOUR),
    # Never pushed (P3 whatever the producer sets: report C counts only); group community:<asset>.
    # No renderer yet (WP-TPL §5).
    _new(_K.COMMUNITY_SPIKE, _C.NEWS, _P.P3, dedupe=24 * _HOUR, expiry=24 * _HOUR, has_renderer=False),
    # M11 (optional, not in the SPEC table): a reply like the others. No renderer yet (WP-TPL §5).
    _new(
        _K.REPLY_CHART,
        _C.REPLY,
        None,
        dedupe=_EVENT_ONLY,
        expiry=_REPLY_EXPIRY,
        route=Route.DIRECT,
        has_renderer=False,
    ),
)

POLICIES: Final[Mapping[NotificationKind, KindPolicy]] = MappingProxyType({p.kind: p for p in _TABLE})
LEGACY_KINDS: Final = frozenset(kind for kind, policy in POLICIES.items() if policy.legacy)
NO_RENDERER_KINDS: Final = frozenset(kind for kind, policy in POLICIES.items() if not policy.has_renderer)


def policy_for(kind: NotificationKind) -> KindPolicy:
    try:
        return POLICIES[kind]
    except KeyError:
        raise KeyError(f"no orchestrator policy for notification kind {kind!r}") from None


def level_rank(value: str, *, scale: LevelScale = LevelScale.MARKET) -> int:
    """Rank of a level for escalation: market MODERATE 1, HIGH 2, EXTREME 3; risk NORMAL 0 ... CRITICAL 4.

    ``HIGH`` exists on both scales with different ranks, so risk producers pass ``scale=LevelScale.RISK``.
    """
    ranks = _LEVEL_RANKS[scale]
    try:
        return ranks[value.strip().upper()]
    except KeyError:
        expected = ", ".join(ranks)
        raise ValueError(f"unknown {scale.value} level {value!r}: expected one of {expected}") from None


def lane_for(category: NotificationCategory, priority: Priority | None) -> Lane:
    if category == NotificationCategory.REPLY:
        return Lane.REPLY
    if priority is None:
        raise ValueError(f"category {category.value} needs a priority")
    return Lane(priority.lower())


def higher_priority(first: Priority, second: Priority) -> Priority:
    """The more urgent of two priorities."""
    return first if PRIORITY_RANK[first] >= PRIORITY_RANK[second] else second

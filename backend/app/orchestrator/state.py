"""Inputs of ``decide``: the classified request, recent ``notifications`` rows and the configuration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from app.notifier.messages import NotificationCategory, NotificationKind, Priority
from app.orchestrator.quiet import DEFAULT_DIGEST_INTERVAL

if TYPE_CHECKING:
    import uuid
    from datetime import datetime, time

    from app.core.config import NotifierSettings
    from app.orchestrator.policy import Lane, Route


class RowStatus(StrEnum):
    """``notifications.status`` after migration 0014."""

    PENDING = "pending"
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"
    EXPIRED = "expired"
    SUPPRESSED = "suppressed"
    AGGREGATED = "aggregated"


@dataclass(frozen=True, slots=True)
class Classified:
    """A request mapped onto its kind policy (``decide.classify``)."""

    event_id: uuid.UUID
    kind: NotificationKind
    category: NotificationCategory
    priority: Priority | None  # None only in the reply lane
    lane: Lane
    route: Route
    dedupe_key: str
    group_key: str | None
    span: tuple[datetime, datetime] | None
    level_rank: int | None
    requested_at: datetime
    expires_at: datetime | None
    holding_asset: str | None
    held: bool
    shadow: bool | None
    silent: bool
    # True when the producer set expires_at (opportunity validity, risk recompute): holds never extend it.
    producer_expiry: bool = False


@dataclass(frozen=True, slots=True)
class Row:
    """One ``notifications`` row as ``decide`` sees it.

    ``status`` and ``priority`` may be plain strings from the database. For ``queued`` rows
    ``suppressed_reason`` holds the hold reason. ``sent_at`` is also set on rows aggregated into a message
    that was sent (digest, catch-up, merged group): their content reached the user.
    """

    id: uuid.UUID
    kind: str
    priority: Priority | None
    status: str
    suppressed_reason: str | None
    dedupe_key: str | None
    group_key: str | None
    span: tuple[datetime, datetime] | None
    level_rank: int | None
    requested_at: datetime
    sent_at: datetime | None
    deliver_after: datetime | None
    legacy: bool

    @property
    def delivered(self) -> bool:
        """The content reached the user, alone or inside a sent message."""
        return self.status == RowStatus.SENT or (
            self.status == RowStatus.AGGREGATED and self.sent_at is not None
        )


@dataclass(frozen=True, slots=True)
class OrchestratorState:
    # Rows of the last 24 h with a dedupe or group key, newest first, without the row of the item decided.
    recent: tuple[Row, ...]
    # Open positions of portfolio utama (asset symbols).
    holdings: frozenset[str]


@dataclass(frozen=True, slots=True)
class OrchestratorConfig:
    quiet: tuple[time, time]
    p1_max_per_hour: int
    p2_max_per_hour: int
    push_kinds: frozenset[NotificationKind]
    settle: timedelta
    correlation: Mapping[Priority, timedelta]
    volume_to_digest: bool
    # Kill switch (NOTIFY_ORCHESTRATOR_ENABLED): false -> legacy kinds and replies direct, new kinds
    # suppressed.
    enabled: bool = True
    digest_interval: timedelta = DEFAULT_DIGEST_INTERVAL

    @classmethod
    def from_settings(cls, settings: NotifierSettings) -> OrchestratorConfig:
        return cls(
            quiet=settings.quiet_window,
            p1_max_per_hour=settings.p1_max_per_hour,
            p2_max_per_hour=settings.p2_max_per_hour,
            push_kinds=settings.push_kind_set,
            settle=timedelta(seconds=settings.settle_s),
            correlation=MappingProxyType(
                {
                    Priority.P1: timedelta(seconds=settings.p1_correlation_s),
                    Priority.P2: timedelta(seconds=settings.p2_correlation_s),
                }
            ),
            volume_to_digest=settings.volume_to_digest,
            enabled=settings.orchestrator_enabled,
            digest_interval=timedelta(seconds=settings.digest_interval_s),
        )

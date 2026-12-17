"""Outbox message contract and publishing helper.

Producers put a ``NotificationRequest`` on ``alerts.outbox``; the notifier renders and delivers it. The
request carries structured data, not text, so all wording and escaping lives in ``templates.py``.

Version 2 fields (all optional, docs/upgrade/DATA_FLOW.md §2): ``category``, ``reply_to_message_id``,
``expires_at`` and ``buttons``, used by command replies and paper messages, plus the orchestrator fields in
``ORCHESTRATOR_FIELDS`` (M4). Orchestrator fields are left out of the payload while unset, so requests without
them serialise exactly as before; when any is set, ``request_notification`` marks the envelope
``schema_version=2``. Older producers keep sending version 1 requests.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.core.events import EventEnvelope, EventTypes, Streams

if TYPE_CHECKING:
    from uuid import UUID

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock

ORCHESTRATOR_FIELDS: Final = (
    "priority",
    "dedupe_key",
    "group_key",
    "span_start",
    "span_end",
    "level_rank",
    "holding_asset",
    "shadow",
    "template_version",
)
ORCHESTRATOR_SCHEMA_VERSION: Final = 2


class NotificationKind(StrEnum):
    SYSTEM_ONLINE = "system_online"
    SERVICE_DOWN = "service_down"
    SERVICE_RECOVERED = "service_recovered"
    DATA_SOURCE_DOWN = "data_source_down"
    DATA_SOURCE_RECOVERED = "data_source_recovered"
    SYSTEM_HEALTH_REPORT = "system_health_report"
    PRICE_MOVEMENT = "price_movement"
    VOLUME_ANOMALY = "volume_anomaly"
    TEST = "test"
    DATABASE_DOWN = "database_down"
    DATABASE_RECOVERED = "database_recovered"
    BACKUP_FAILED = "backup_failed"
    BACKUP_RECOVERED = "backup_recovered"
    NEWS_DIGEST = "news_digest"
    REPLY_HELP = "reply_help"
    REPLY_STATUS = "reply_status"
    REPLY_NOTICE = "reply_notice"
    BOT_POLLING_BLOCKED = "bot_polling_blocked"
    BOT_POLLING_RESUMED = "bot_polling_resumed"
    REPLY_PORTFOLIO_RECORDED = "reply_portfolio_recorded"
    REPLY_PORTFOLIO_CONFIRM = "reply_portfolio_confirm"
    REPLY_PORTFOLIO_DONE = "reply_portfolio_done"
    REPLY_PORTFOLIO_PROBLEM = "reply_portfolio_problem"
    REPLY_PORTFOLIO_HISTORY = "reply_portfolio_history"
    REPLY_PORTFOLIO_POSITIONS = "reply_portfolio_positions"
    # Paper trading with virtual money (docs/paper-trading/BLUEPRINT.md §11).
    PAPER_STARTED = "paper_started"
    PAPER_TRADE = "paper_trade"
    PAPER_DAILY = "paper_daily"
    PAPER_WEEKLY = "paper_weekly"
    PAPER_INCIDENT = "paper_incident"
    PAPER_CLOSED = "paper_closed"
    REPLY_PAPER = "reply_paper"
    # Orchestrator and agents (M4-M11). Not produced yet; the orchestrator stores them as shadow unless
    # listed in NOTIFY_PUSH_KINDS.
    DIGEST = "digest"
    P1_CATCHUP = "p1_catchup"
    REPORT_PORTFOLIO_DAILY = "report_portfolio_daily"
    REPLY_SAMPLES = "reply_samples"
    MARKET_MOVE = "market_move"
    RISK_LEVEL_CHANGED = "risk_level_changed"
    RISK_REMINDER = "risk_reminder"
    OPPORTUNITY_REPORT = "opportunity_report"
    REPLY_WATCHLIST = "reply_watchlist"
    NEWS_CRITICAL = "news_critical"
    NEWS_IMPORTANT = "news_important"
    COMMUNITY_SPIKE = "community_spike"
    REPLY_CHART = "reply_chart"  # M11, optional


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class Priority(StrEnum):
    """Delivery priority (docs/upgrade/AGENT_DESIGN.md §10). Command replies have none."""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class NotificationCategory(StrEnum):
    REPLY = "reply"
    PORTFOLIO = "portfolio"
    ANALYSIS = "analysis"
    NEWS = "news"
    SYSTEM = "system"


class InlineButton(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1, max_length=64)
    # Telegram allows 1-64 bytes of callback data.
    data: str = Field(min_length=1, max_length=64)


def _is_none(value: object) -> bool:
    return value is None


def _is_first_version(value: object) -> bool:
    return value == 1


class NotificationRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: NotificationKind
    severity: Severity = Severity.INFO
    data: dict[str, Any] = Field(default_factory=dict)
    silent: bool = False
    category: NotificationCategory | None = None
    # The user's message that this one answers (command replies).
    reply_to_message_id: int | None = None
    # Not delivered after this moment (status "expired").
    expires_at: AwareDatetime | None = None
    # Inline keyboard rows (portfolio replies: Batalkan, Konfirmasi, ...).
    buttons: list[list[InlineButton]] = Field(default_factory=list)

    # Orchestrator fields (ORCHESTRATOR_FIELDS); exclude_if keeps unset ones out of the payload.
    # None: the priority of the kind policy.
    priority: Priority | None = Field(default=None, exclude_if=_is_none)
    dedupe_key: str | None = Field(default=None, max_length=200, exclude_if=_is_none)
    group_key: str | None = Field(default=None, max_length=200, exclude_if=_is_none)
    # Correlation span (candle or event): both or neither, start <= end.
    span_start: AwareDatetime | None = Field(default=None, exclude_if=_is_none)
    span_end: AwareDatetime | None = Field(default=None, exclude_if=_is_none)
    level_rank: int | None = Field(default=None, ge=0, le=9, exclude_if=_is_none)
    holding_asset: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2,15}$", exclude_if=_is_none)
    # Producer-declared shadow (AGENT_DESIGN §10 rule 1). None: shadow unless the kind is listed in
    # NOTIFY_PUSH_KINDS.
    shadow: bool | None = Field(default=None, exclude_if=_is_none)
    template_version: int = Field(default=1, ge=1, exclude_if=_is_first_version)

    @model_validator(mode="after")
    def _span_is_complete(self) -> NotificationRequest:
        if (self.span_start is None) != (self.span_end is None):
            raise ValueError("span_start and span_end must be set together")
        if self.span_start is not None and self.span_end is not None and self.span_start > self.span_end:
            raise ValueError("span_start must not be after span_end")
        return self

    @property
    def has_orchestrator_fields(self) -> bool:
        """True when any orchestrator field is set, i.e. appears in the payload."""
        return bool(self.model_dump(include=set(ORCHESTRATOR_FIELDS)))


async def request_notification(
    publisher: StreamPublisher,
    clock: Clock,
    *,
    producer: str,
    request: NotificationRequest,
    correlation_id: UUID | None = None,
    event_id: UUID | None = None,
) -> EventEnvelope:
    """``event_id``: pass a deterministic ID when the same request may be published again (redelivered
    command); the notifier then delivers it at most once."""
    envelope = EventEnvelope.create(
        type=EventTypes.NOTIFICATION_REQUESTED,
        producer=producer,
        clock=clock,
        payload=request.model_dump(mode="json"),
        correlation_id=correlation_id,
        event_id=event_id,
    )
    if request.has_orchestrator_fields:
        # The envelope is frozen and create() always writes version 1.
        envelope = envelope.model_copy(update={"schema_version": ORCHESTRATOR_SCHEMA_VERSION})
    await publisher.publish(Streams.ALERTS_OUTBOX, envelope)
    return envelope

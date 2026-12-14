"""Outbox message contract and publishing helper.

Producers put a ``NotificationRequest`` on ``alerts.outbox``; the notifier renders and delivers it. The
request carries structured data, not text, so all wording and escaping lives in ``templates.py``.

Version 2 fields (all optional, docs/upgrade/DATA_FLOW.md §2): ``category``, ``reply_to_message_id`` and
``expires_at``. Command replies use them; older producers keep sending version 1 requests.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.core.events import EventEnvelope, EventTypes, Streams

if TYPE_CHECKING:
    from uuid import UUID

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock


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


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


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
    await publisher.publish(Streams.ALERTS_OUTBOX, envelope)
    return envelope

"""Outbox message contract and publishing helper.

Producers put a ``NotificationRequest`` on ``alerts.outbox``; the notifier renders and delivers it. The
request carries structured data, not text, so all wording and escaping lives in ``templates.py``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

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


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class NotificationRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: NotificationKind
    severity: Severity = Severity.INFO
    data: dict[str, Any] = Field(default_factory=dict)
    silent: bool = False


async def request_notification(
    publisher: StreamPublisher,
    clock: Clock,
    *,
    producer: str,
    request: NotificationRequest,
    correlation_id: UUID | None = None,
) -> EventEnvelope:
    envelope = EventEnvelope.create(
        type=EventTypes.NOTIFICATION_REQUESTED,
        producer=producer,
        clock=clock,
        payload=request.model_dump(mode="json"),
        correlation_id=correlation_id,
    )
    await publisher.publish(Streams.ALERTS_OUTBOX, envelope)
    return envelope

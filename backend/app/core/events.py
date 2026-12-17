"""Event envelope used on every Redis stream, plus stream and event-type names.

Every message carries its producer, production time and a correlation ID, so an alert can be traced back
to the candle or article that started it.
"""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from app.core.clock import Clock


class Streams:
    SYSTEM_HEALTH: Final = "system.health"
    ALERTS_OUTBOX: Final = "alerts.outbox"
    MD_KLINE_CLOSED: Final = "md.kline.closed"


class EventTypes:
    SERVICE_STARTED: Final = "system.service_started"
    SERVICE_STOPPED: Final = "system.service_stopped"
    NOTIFICATION_REQUESTED: Final = "notify.requested"
    # On stream md.kline.closed. Payload: market_id, symbol, timeframe, open_time (ms), close, volume, and the
    # optional ``repaired`` (bool): true when the REST gap repair stored the candle instead of the live stream
    # (R14). A missing key means false; stream events carry none.
    KLINE_CLOSED: Final = "md.kline_closed"


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: UUID = Field(default_factory=uuid4)
    type: str = Field(min_length=3, max_length=100, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
    schema_version: int = Field(default=1, ge=1)
    produced_at: AwareDatetime
    producer: str = Field(min_length=1, max_length=64)
    correlation_id: UUID | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("produced_at")
    @classmethod
    def _to_utc(cls, value: AwareDatetime) -> AwareDatetime:
        return value.astimezone(UTC)

    @property
    def trace_id(self) -> UUID:
        """Correlation ID if this event belongs to a chain, otherwise the event's own ID."""
        return self.correlation_id or self.event_id

    @classmethod
    def create(
        cls,
        *,
        type: str,  # noqa: A002  # mirrors the field name
        producer: str,
        clock: Clock,
        payload: dict[str, Any] | None = None,
        correlation_id: UUID | None = None,
        event_id: UUID | None = None,
    ) -> EventEnvelope:
        """``event_id``: a deterministic ID makes a re-published event a duplicate that consumers skip."""
        return cls(
            event_id=event_id or uuid4(),
            type=type,
            producer=producer,
            produced_at=clock.now(),
            payload=payload or {},
            correlation_id=correlation_id,
        )

"""NotificationRequest orchestrator fields (SPEC M4-M11 §D.2) and the envelope schema version."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app.core.clock import FakeClock
from app.core.events import EventEnvelope, EventTypes, Streams
from app.notifier.messages import (
    ORCHESTRATOR_FIELDS,
    InlineButton,
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Priority,
    request_notification,
)

NOW = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)
WIB = timezone(timedelta(hours=7))

# The 32 kinds before M4, in their original order. Their values are stored in notifications.kind.
LEGACY_KINDS = [
    "system_online",
    "service_down",
    "service_recovered",
    "data_source_down",
    "data_source_recovered",
    "system_health_report",
    "price_movement",
    "volume_anomaly",
    "test",
    "database_down",
    "database_recovered",
    "backup_failed",
    "backup_recovered",
    "news_digest",
    "reply_help",
    "reply_status",
    "reply_notice",
    "bot_polling_blocked",
    "bot_polling_resumed",
    "reply_portfolio_recorded",
    "reply_portfolio_confirm",
    "reply_portfolio_done",
    "reply_portfolio_problem",
    "reply_portfolio_history",
    "reply_portfolio_positions",
    "paper_started",
    "paper_trade",
    "paper_daily",
    "paper_weekly",
    "paper_incident",
    "paper_closed",
    "reply_paper",
]
NEW_KINDS = {
    "digest",
    "p1_catchup",
    "report_portfolio_daily",
    "reply_samples",
    "market_move",
    "risk_level_changed",
    "risk_reminder",
    "opportunity_report",
    "reply_watchlist",
    "news_critical",
    "news_important",
    "community_spike",
    "reply_chart",
}
# Payload keys of every request published before the orchestrator fields existed.
V1_KEYS = {"kind", "severity", "data", "silent", "category", "reply_to_message_id", "expires_at", "buttons"}
SAMPLE_VALUES: dict[str, Any] = {
    "priority": Priority.P1,
    "dedupe_key": "alert:7b2f",
    "group_key": "move:BTC:down",
    "level_rank": 0,
    "holding_asset": "BTC",
    "shadow": False,
    "template_version": 2,
}


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, EventEnvelope]] = []

    async def publish(self, stream: str, envelope: EventEnvelope, *, maxlen: int | None = None) -> str:
        self.events.append((stream, envelope))
        return f"{len(self.events)}-0"


def full_request() -> NotificationRequest:
    return NotificationRequest(
        kind=NotificationKind.MARKET_MOVE,
        data={"asset": "BTC", "direction": "down", "held": True, "members": []},
        category=NotificationCategory.ANALYSIS,
        expires_at=NOW + timedelta(hours=2),
        priority=Priority.P2,
        dedupe_key="alert:7b2f",
        group_key="move:BTC:down",
        span_start=NOW - timedelta(hours=1),
        span_end=NOW,
        level_rank=2,
        holding_asset="BTC",
        shadow=True,
        template_version=3,
    )


async def publish(request: NotificationRequest, **kwargs: Any) -> tuple[EventEnvelope, RecordingPublisher]:
    publisher = RecordingPublisher()
    envelope = await request_notification(
        cast("Any", publisher), FakeClock(NOW), producer="tests", request=request, **kwargs
    )
    return envelope, publisher


def test_existing_kind_values_are_unchanged_and_new_ones_are_appended() -> None:
    values = [kind.value for kind in NotificationKind]
    assert values[: len(LEGACY_KINDS)] == LEGACY_KINDS
    assert set(values[len(LEGACY_KINDS) :]) == NEW_KINDS
    assert len(values) == len(LEGACY_KINDS) + len(NEW_KINDS) == 45
    assert all(value.islower() and value.replace("_", "").isalnum() for value in values)


def test_priorities() -> None:
    assert [priority.value for priority in Priority] == ["P0", "P1", "P2", "P3"]


def test_requests_without_orchestrator_fields_serialise_as_before() -> None:
    request = NotificationRequest(
        kind=NotificationKind.REPLY_PORTFOLIO_CONFIRM,
        data={"action": "record"},
        category=NotificationCategory.REPLY,
        reply_to_message_id=42,
        expires_at=NOW,
        buttons=[[InlineButton(text="Batalkan", data="cancel:1")]],
        template_version=1,  # the default counts as unset
    )
    assert set(request.model_dump(mode="json")) == V1_KEYS
    assert set(request.model_dump()) == V1_KEYS
    assert not request.has_orchestrator_fields


@pytest.mark.parametrize("field", sorted(SAMPLE_VALUES))
def test_each_orchestrator_field_appears_in_the_payload_only_when_set(field: str) -> None:
    request = NotificationRequest(kind=NotificationKind.TEST, **{field: SAMPLE_VALUES[field]})
    assert set(request.model_dump(mode="json")) == V1_KEYS | {field}
    assert request.has_orchestrator_fields


def test_span_appears_in_the_payload_as_iso_8601_with_zone() -> None:
    request = NotificationRequest(
        kind=NotificationKind.TEST, span_start=datetime(2026, 12, 19, 7, 0, tzinfo=WIB), span_end=NOW
    )
    payload = request.model_dump(mode="json")
    assert set(payload) == V1_KEYS | {"span_start", "span_end"}
    assert payload["span_start"] == "2026-12-19T07:00:00+07:00"
    assert payload["span_end"] == "2026-12-19T00:00:00Z"
    assert datetime.fromisoformat(payload["span_start"]) == datetime.fromisoformat(payload["span_end"])
    assert request.has_orchestrator_fields


def test_orchestrator_field_list_matches_the_model() -> None:
    assert set(ORCHESTRATOR_FIELDS) == set(NotificationRequest.model_fields) - V1_KEYS
    assert set(full_request().model_dump(mode="json")) == V1_KEYS | set(ORCHESTRATOR_FIELDS)


def test_payload_round_trips_through_the_notifier_validation() -> None:
    request = full_request()
    assert NotificationRequest.model_validate(request.model_dump(mode="json")) == request


def test_recorded_version_1_payload_still_validates() -> None:
    recorded = {
        "kind": "price_movement",
        "severity": "WARNING",
        "data": {"timeframe": "15m"},
        "silent": False,
        "category": None,
        "reply_to_message_id": None,
        "expires_at": None,
        "buttons": [],
    }
    request = NotificationRequest.model_validate(recorded)
    assert request.priority is None
    assert request.shadow is None
    assert request.template_version == 1
    assert not request.has_orchestrator_fields


def test_unknown_fields_are_still_rejected() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        NotificationRequest.model_validate({"kind": "test", "lane": "p1"})


@pytest.mark.parametrize(
    "fields",
    [
        {"priority": "P4"},
        {"dedupe_key": "x" * 201},
        {"group_key": "x" * 201},
        {"level_rank": -1},
        {"level_rank": 10},
        {"holding_asset": "btc"},
        {"holding_asset": "B"},
        {"holding_asset": "BTC-USD"},
        {"template_version": 0},
        {"span_start": datetime(2026, 12, 19), "span_end": datetime(2026, 12, 19)},  # naive
        {"span_start": NOW},
        {"span_end": NOW},
        {"span_start": NOW, "span_end": NOW - timedelta(seconds=1)},
    ],
)
def test_invalid_orchestrator_fields_are_rejected(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NotificationRequest(kind=NotificationKind.TEST, **fields)


def test_limits_are_inclusive() -> None:
    request = NotificationRequest(
        kind=NotificationKind.TEST,
        dedupe_key="x" * 200,
        group_key="y" * 200,
        level_rank=9,
        holding_asset="A1B2C3D4E5F6G7H",
        span_start=NOW,
        span_end=NOW,
    )
    assert request.level_rank == 9


async def test_version_1_request_keeps_envelope_version_1() -> None:
    request = NotificationRequest(kind=NotificationKind.PAPER_DAILY, category=NotificationCategory.ANALYSIS)
    envelope, publisher = await publish(request)
    assert envelope.schema_version == 1
    assert publisher.events == [(Streams.ALERTS_OUTBOX, envelope)]
    assert envelope.payload == request.model_dump(mode="json")
    assert envelope.type == EventTypes.NOTIFICATION_REQUESTED


async def test_orchestrator_fields_mark_the_envelope_version_2() -> None:
    event_id = uuid.uuid5(uuid.NAMESPACE_URL, "alert:7b2f")
    correlation_id = uuid.uuid4()
    request = full_request()
    envelope, publisher = await publish(request, event_id=event_id, correlation_id=correlation_id)
    assert envelope.schema_version == 2
    assert publisher.events == [(Streams.ALERTS_OUTBOX, envelope)]
    assert envelope.event_id == event_id
    assert envelope.correlation_id == correlation_id
    assert envelope.produced_at == NOW
    assert envelope.producer == "tests"
    assert envelope.type == EventTypes.NOTIFICATION_REQUESTED
    assert NotificationRequest.model_validate(envelope.payload) == request
    # The published envelope survives the stream's JSON round trip with its version.
    assert EventEnvelope.model_validate_json(envelope.model_dump_json()).schema_version == 2


async def test_a_single_false_shadow_flag_is_a_version_2_request() -> None:
    envelope, _ = await publish(NotificationRequest(kind=NotificationKind.MARKET_MOVE, shadow=False))
    assert envelope.schema_version == 2
    assert envelope.payload["shadow"] is False

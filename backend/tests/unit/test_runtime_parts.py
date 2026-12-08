"""Watchdog, heartbeat file, event envelope, bus response parsing, healthcheck command."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.cli import main as cli_main
from app.core.bus import _parse_autoclaim, _parse_read
from app.core.clock import FakeClock
from app.core.events import EventEnvelope
from app.core.heartbeat import heartbeat_is_fresh, read_heartbeat_file, write_heartbeat_file
from app.core.resilience.watchdog import Watchdog


def test_watchdog_reports_only_silent_loops(clock: FakeClock) -> None:
    watchdog = Watchdog(clock)
    watchdog.register("fast", max_silence_s=10)
    watchdog.register("slow", max_silence_s=100)
    clock.advance(11)
    watchdog.beat("slow")
    assert [s.name for s in watchdog.stalled()] == ["fast"]
    watchdog.beat("fast")
    assert watchdog.stalled() == []


def test_watchdog_rejects_unknown_loop(clock: FakeClock) -> None:
    with pytest.raises(KeyError, match="not registered"):
        Watchdog(clock).beat("missing")


def test_heartbeat_file_roundtrip_and_freshness(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    assert not heartbeat_is_fresh(path, 60, time.time())
    write_heartbeat_file(path, 1000.0)
    assert read_heartbeat_file(path) == 1000.0
    assert heartbeat_is_fresh(path, 60, 1059.0)
    assert not heartbeat_is_fresh(path, 60, 1061.0)
    path.write_text("garbage", encoding="ascii")
    assert not heartbeat_is_fresh(path, 60, 1000.0)


def test_healthcheck_command_exit_codes(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    assert cli_main(["healthcheck", "--file", str(path)]) == 1
    write_heartbeat_file(path, time.time())
    assert cli_main(["healthcheck", "--file", str(path), "--max-age", "60"]) == 0


def test_envelope_normalises_time_to_utc_and_roundtrips(clock: FakeClock) -> None:
    jakarta = timezone(timedelta(hours=7))
    envelope = EventEnvelope(
        type="system.service_started",
        producer="ingestor",
        produced_at=datetime(2026, 12, 8, 14, 0, tzinfo=jakarta),
        payload={"level": "INFO"},
    )
    assert envelope.produced_at == datetime(2026, 12, 8, 7, 0, tzinfo=UTC)
    assert envelope.trace_id == envelope.event_id
    assert EventEnvelope.model_validate_json(envelope.model_dump_json()) == envelope

    child = EventEnvelope.create(
        type="md.kline.closed", producer="ingestor", clock=clock, correlation_id=envelope.event_id
    )
    assert child.trace_id == envelope.event_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"produced_at": datetime(2026, 1, 1)},  # naive timestamp
        {"type": "NoDots"},
        {"unexpected": True},
    ],
)
def test_envelope_rejects_invalid_input(overrides: dict[str, object]) -> None:
    data: dict[str, object] = {
        "type": "system.service_started",
        "producer": "x",
        "produced_at": datetime(2026, 1, 1, tzinfo=UTC),
        **overrides,
    }
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(data)


def test_bus_parses_resp2_and_resp3_read_shapes() -> None:
    message_id = "1-0"
    resp2 = [["system.health", [(message_id, {"e": "{}"})]]]
    resp3 = {"system.health": [[(message_id, {"e": "{}"})]]}
    assert _parse_read(resp2) == [(message_id, {"e": "{}"})]
    assert _parse_read(resp3) == [(message_id, {"e": "{}"})]
    assert _parse_read(None) == []


def test_bus_parses_autoclaim_with_trimmed_entries() -> None:
    next_start, messages = _parse_autoclaim(["0-0", [("2-0", ["e", "{}"]), ("3-0", None)], []])
    assert next_start == "0-0"
    assert messages == [("2-0", {"e": "{}"}), ("3-0", None)]


def test_envelope_ids_are_unique() -> None:
    assert len({uuid4() for _ in range(100)}) == 100

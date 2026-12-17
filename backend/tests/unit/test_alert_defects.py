"""Market-alert defects of review ec36261..67df851 (SPEC §C) and the M4b publisher, without I/O.

R3 confirming candle and retained share (review s1), R4 covering push and R8 escalation label (s3), R11 group
event IDs, the ``market_move`` request, publishing per ``ALERT_ORCHESTRATOR_MODE`` (repository functions
replaced by in-memory fakes) and the R14 repaired-candle events. The SQL behind R1, R4, R7 and R11 is tested
in ``tests/integration/test_market_alerts_flow.py``, the R14 sync path in ``test_repaired_events.py``.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

import app.analysis.engine as engine_mod
from app.analysis.detectors import (
    DETECTOR_VERSION,
    Bar,
    confirming_candle,
    detect_volume_anomaly,
)
from app.analysis.engine import (
    ALERT_GROUP_NAMESPACE,
    MOVE_PUBLISH_WINDOW,
    SETTLE_S,
    AlertEngine,
    group_event_id,
    market_move_request,
    move_event_id,
    notification_data,
)
from app.analysis.gate import (
    COVERED_REASON,
    GATE_VERSION,
    RATE_LIMIT_REASONS,
    LastPush,
    confirm_price,
    decide,
)
from app.core.clock import FakeClock
from app.core.config import AnalysisSettings, IngestorSettings
from app.core.events import EventEnvelope, EventTypes, Streams
from app.market import sync as sync_module
from app.market.candles import Candle
from app.market.sync import CandleSync, SyncResult
from app.market.timeframes import HOUR_MS, MINUTE_MS, Timeframe, close_time_for
from app.models import Alert
from app.notifier.messages import NotificationKind, Priority, Severity
from app.repositories.market import MarketRef
from app.services import ingestor
from app.services.ingestor import IngestorService

M5 = 5 * MINUTE_MS
M15 = 15 * MINUTE_MS
T0 = 1_796_000_000_000 // (4 * HOUR_MS) * (4 * HOUR_MS)  # aligned to every base and confirming timeframe
NOW = datetime(2026, 12, 9, 4, 0, 30, tzinfo=UTC)
CANDLE = datetime(2026, 12, 9, 2, 0, tzinfo=UTC)
MARKET = MarketRef(market_id=1, asset="BTC", exchange_symbol="BTCUSDT")


# --- R3: the confirming candle closes after the base candle --------------------------------------------


@pytest.mark.parametrize(
    ("timeframe", "offset_ms", "expected"),
    [
        (Timeframe.M5, 0, (Timeframe.M15, T0)),  # first 5m of the 15m: the containing 15m
        (Timeframe.M5, M5, (Timeframe.M15, T0)),
        (Timeframe.M5, 2 * M5, (Timeframe.M15, T0 + M15)),  # last 5m closes with its 15m: the next 15m
        (Timeframe.M15, 0, (Timeframe.H1, T0)),
        (Timeframe.M15, 2 * M15, (Timeframe.H1, T0)),
        (Timeframe.M15, 3 * M15, (Timeframe.H1, T0 + HOUR_MS)),  # last quarter: the next hour
        (Timeframe.H1, 0, (Timeframe.H1, T0 + HOUR_MS)),  # 1h keeps the next 1h
    ],
)
def test_confirming_candle_table(
    timeframe: Timeframe, offset_ms: int, expected: tuple[Timeframe, int]
) -> None:
    assert confirming_candle(timeframe, T0 + offset_ms) == expected


@pytest.mark.parametrize("timeframe", [Timeframe.M5, Timeframe.M15, Timeframe.H1])
def test_confirming_candle_is_the_first_higher_candle_closing_after_the_base(timeframe: Timeframe) -> None:
    for i in range(48):
        base_close = T0 + (i + 1) * timeframe.duration_ms
        higher, open_time = confirming_candle(timeframe, T0 + i * timeframe.duration_ms)
        close = open_time + higher.duration_ms
        assert close > base_close
        assert open_time <= base_close  # the higher candle before it closed at or before the base close
        assert open_time % higher.duration_ms == 0


def test_last_5m_of_a_15m_no_longer_confirms_itself() -> None:
    """Review s1: the containing 15m closed together with the 5m candle, so ``retained`` was 1.0 whatever
    happened, and the candidate was always confirmed."""
    last_5m = T0 + 2 * M5
    higher_tf, higher_open = confirming_candle(Timeframe.M5, last_5m)
    assert (higher_tf, higher_open) == (Timeframe.M15, T0 + M15)
    # +1% (100 -> 101) on the 5m; the next 15m gives most of it back.
    result = confirm_price("up", 100.0, 101.0, Bar(higher_open, 101.0, 100.3, 1.0), "15m")
    assert result.confirmed is False
    assert result.details["retained_share"] == pytest.approx(0.3)
    assert result.details["higher_open_time"] == datetime.fromtimestamp(higher_open / 1000, UTC).isoformat()
    assert result.details["min_retained_share"] == 0.5


@pytest.mark.parametrize(
    ("higher_close", "retained", "confirmed"),
    [
        (100.05, 0.05, False),
        (100.10, 0.10, False),
        (100.30, 0.30, False),
        (100.49, 0.49, False),
        (100.50, 0.50, True),
        (101.40, 1.40, True),
    ],
)
def test_closing_in_the_alert_direction_no_longer_confirms_on_its_own(
    higher_close: float, retained: float, confirmed: bool
) -> None:
    """Review s1: first 5m of a 15m, the 15m opens where the move started. A +1% move that fell back to
    +0.05% by the 15m close was confirmed because the 15m still closed up."""
    result = confirm_price("up", 100.0, 101.0, Bar(T0, 100.0, higher_close, 1.0), "15m")
    assert result.details["same_direction"] is True  # still recorded for the message wording
    assert result.details["retained_share"] == pytest.approx(retained)
    assert result.confirmed is confirmed


def test_down_moves_and_zero_moves() -> None:
    assert confirm_price("down", 100.0, 99.0, Bar(T0, 100.0, 99.4, 1.0), "15m").confirmed is True  # 60%
    assert confirm_price("down", 100.0, 99.0, Bar(T0, 100.0, 99.6, 1.0), "15m").confirmed is False  # 40%
    assert confirm_price("up", 100.0, 100.0, Bar(T0, 100.0, 101.0, 1.0), "15m").confirmed is False


def test_detector_and_gate_versions() -> None:
    assert (DETECTOR_VERSION, GATE_VERSION) == (3, 2)
    baseline = [100.0 * math.exp(0.5 * (2 * i / 199 - 1)) for i in range(200)]
    volume = detect_volume_anomaly(Bar(T0, 100, 101, 1500.0), baseline, price_z=None, move_pct=None)
    assert volume is not None
    assert volume.metrics["detector_version"] == 3


# --- R4 covering push, R8 escalation label ---------------------------------------------------------------


def gate(
    severity: str,
    *,
    last: LastPush | None = None,
    covered: LastPush | None = None,
    sent: int = 0,
    shadow: bool = True,
) -> Any:
    return decide(
        severity,
        now=NOW,
        last=last,
        covered=covered,
        sent_last_hour=sent,
        max_push_per_hour=6,
        shadow_mode=shadow,
    )


def push(severity: str, minutes_ago: float, status: str = "SENT") -> LastPush:
    return LastPush(severity, NOW - timedelta(minutes=minutes_ago), status)


@pytest.mark.parametrize(
    ("severity", "covering"), [("HIGH", "HIGH"), ("MODERATE", "HIGH"), ("EXTREME", "EXTREME")]
)
@pytest.mark.parametrize("status", ["SENT", "SHADOW"])
def test_a_move_pushed_on_a_lower_timeframe_suppresses_the_higher_one(
    severity: str, covering: str, status: str
) -> None:
    # 45 minutes later the HIGH and EXTREME cooldowns are over; only the covering push holds it back.
    earlier = push(covering, 45, status)
    result = gate(severity, last=earlier, covered=earlier, shadow=False)
    assert (result.status, result.reason) == ("SUPPRESSED", COVERED_REASON)
    assert result.reason.startswith(RATE_LIMIT_REASONS)


def test_a_stronger_higher_timeframe_move_passes_as_an_escalation() -> None:
    covered = push("HIGH", 45)
    result = gate("EXTREME", last=covered, covered=covered)
    assert (result.status, result.escalation, result.escalated_from) == ("SENT", True, "HIGH")
    shadow_moderate = push("MODERATE", 45, "SHADOW")
    result = gate("HIGH", last=shadow_moderate, covered=shadow_moderate)
    assert (result.status, result.escalation, result.escalated_from) == ("SENT", True, None)


def test_one_move_on_5m_15m_and_1h_notifies_once() -> None:
    """Review s3: 5m, 15m and 1h candidates of one move are decided 15 min, 1 h and 2 h after it started;
    the 10 and 30 minute cooldowns are over by then, so each timeframe notified."""
    move_ms = int(datetime(2026, 12, 9, 3, 0, tzinfo=UTC).timestamp() * 1000)
    start = datetime.fromtimestamp(move_ms / 1000, UTC)

    def run(*, with_covering: bool) -> list[str]:
        pushes: list[tuple[Timeframe, LastPush]] = []
        statuses = []
        for timeframe, severity in (
            (Timeframe.M5, "EXTREME"),
            (Timeframe.M15, "EXTREME"),
            (Timeframe.H1, "HIGH"),
        ):
            confirm_tf, confirm_open = confirming_candle(timeframe, move_ms)
            decided = datetime.fromtimestamp((confirm_open + confirm_tf.duration_ms) / 1000 + 30, UTC)
            end = start + timedelta(milliseconds=timeframe.duration_ms)
            inside = [
                p
                for tf, p in pushes
                if p.candle_open_time is not None
                and p.candle_open_time >= start
                and p.candle_open_time + timedelta(milliseconds=tf.duration_ms) <= end
            ]
            covered = max(inside, key=lambda p: p.decided_at) if with_covering and inside else None
            result = decide(
                severity,
                now=decided,
                last=pushes[-1][1] if pushes else None,
                covered=covered,
                sent_last_hour=0,
                max_push_per_hour=6,
                shadow_mode=True,
            )
            statuses.append(result.status)
            if result.status in ("SENT", "SHADOW"):
                pushes.append((timeframe, LastPush(severity, decided, result.status, start)))
        return statuses

    assert run(with_covering=False) == ["SENT", "SENT", "SENT"]  # the defect: three messages
    assert run(with_covering=True) == ["SENT", "SUPPRESSED", "SUPPRESSED"]


def test_escalation_after_a_shadow_push_is_not_labelled() -> None:
    """Review s3 wording: "UPDATE: naik dari MODERATE" named a MODERATE the user never received."""
    shadow_moderate = push("MODERATE", 60, "SHADOW")
    result = gate("HIGH", last=shadow_moderate)
    assert (result.status, result.escalation, result.escalated_from) == ("SENT", True, None)
    assert gate("MODERATE", last=shadow_moderate).status == "SUPPRESSED"  # SHADOW still starts the cooldown
    assert gate("HIGH", last=push("MODERATE", 60), shadow=False).escalated_from == "MODERATE"
    assert LastPush("HIGH", NOW).status == "SENT"  # the default of callers that do not know the status


def test_the_label_names_the_newest_sent_push_that_was_passed() -> None:
    covered = push("HIGH", 50)  # the sent lower-timeframe push of this move
    newer_shadow = push("MODERATE", 20, "SHADOW")  # newer, never received
    assert gate("EXTREME", last=newer_shadow, covered=covered).escalated_from == "HIGH"
    assert gate("EXTREME", last=push("MODERATE", 5), covered=covered).escalated_from == "MODERATE"


def test_budget_and_shadow_floor_still_apply_after_the_covering_check() -> None:
    covered = push("MODERATE", 45)
    assert gate("HIGH", covered=covered, sent=6).status == "SUPPRESSED"
    assert (gate("HIGH", covered=covered, sent=6).reason or "").startswith("hourly budget of 6")
    assert gate("MODERATE", covered=push("MODERATE", 45, "SHADOW")).reason == COVERED_REASON


# --- R11 event IDs ---------------------------------------------------------------------------------------


IDS = [uuid.UUID(int=i) for i in (3, 1, 2)]


def test_group_event_id_depends_on_the_key_and_the_member_set() -> None:
    first = group_event_id("price_movement", "5m", CANDLE, IDS)
    members = ",".join(sorted(str(i) for i in IDS))
    assert first == uuid.uuid5(ALERT_GROUP_NAMESPACE, f"price_movement:5m:{CANDLE.isoformat()}:{members}")
    assert group_event_id("price_movement", "5m", CANDLE, reversed(IDS)) == first
    wib = timezone(timedelta(hours=7))
    assert group_event_id("price_movement", "5m", CANDLE.astimezone(wib), IDS) == first
    assert group_event_id("price_movement", "5m", CANDLE, IDS[:2]) != first  # another set: a new message
    assert group_event_id("volume_anomaly", "5m", CANDLE, IDS) != first
    assert group_event_id("price_movement", "15m", CANDLE, IDS) != first
    assert group_event_id("price_movement", "5m", CANDLE + timedelta(minutes=5), IDS) != first


def test_market_move_event_ids_are_per_alert_and_stable() -> None:
    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    assert move_event_id(a) == move_event_id(a) != move_event_id(b)
    assert move_event_id(a) != group_event_id("price_movement", "5m", CANDLE, [a])


# --- M4b market_move requests -----------------------------------------------------------------------------


def make_alert(n: int = 7, **overrides: Any) -> Alert:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=n),
        "kind": "price_movement",
        "market_id": 1,
        "asset": "BTC",
        "timeframe": "15m",
        "candle_open_time": CANDLE,
        "direction": "down",
        "severity": "HIGH",
        "status": "SENT",
        "suppression_reason": None,
        "metrics": {"pair": "BTC/USDT", "exchange": "binance", "move_pct": -2.4, "z": -5.1},
        "confirmation": {
            "by": "higher_timeframe",
            "timeframe": "1h",
            "gate_version": 2,
            "escalated_from": "MODERATE",
            "cross_check": {"sources": {}, "divergent": [], "available": False},
        },
        "decided_at": CANDLE + timedelta(minutes=60, seconds=10),
        "published_at": None,
        "notification_event_id": None,
    }
    return Alert(**(values | overrides))


def test_market_move_request_of_a_price_alert() -> None:
    alert = make_alert()
    request = market_move_request(alert, shadow=True)
    assert (request.kind, request.severity, request.priority) == (
        NotificationKind.MARKET_MOVE,
        Severity.CRITICAL,
        None,  # the kind policy decides: P2, P1 when held
    )
    assert (request.dedupe_key, request.group_key) == (f"alert:{alert.id}", "move:BTC:down")
    assert (request.span_start, request.span_end) == (CANDLE, CANDLE + timedelta(minutes=15))
    assert (request.level_rank, request.holding_asset, request.shadow) == (2, "BTC", True)
    assert request.has_orchestrator_fields
    data = request.data
    assert (data["asset"], data["direction"], data["held"]) == ("BTC", "down", False)
    [member] = data["members"]
    assert member["alert_id"] == str(alert.id)
    assert (member["kind"], member["timeframe"], member["severity"]) == ("price_movement", "15m", "HIGH")
    assert member["candle_open_time"] == CANDLE.isoformat()
    assert member["metrics"] == alert.metrics
    # The legacy gate's escalation stays out: the orchestrator decides it on this path.
    assert "escalated_from" not in member["confirmation"]
    assert member["confirmation"]["gate_version"] == 2
    assert alert.confirmation is not None
    assert alert.confirmation["escalated_from"] == "MODERATE"  # the row itself is unchanged


def test_market_move_request_of_a_volume_alert_is_p3_evidence_in_the_same_group() -> None:
    alert = make_alert(kind="volume_anomaly", severity="MODERATE", direction="up", timeframe="5m")
    request = market_move_request(alert, shadow=False)
    assert (request.priority, request.group_key, request.level_rank) == (Priority.P3, "move:BTC:up", 1)
    assert (request.severity, request.shadow) == (Severity.WARNING, False)
    assert request.span_start is not None
    assert request.span_end is not None
    assert request.span_end - request.span_start == timedelta(minutes=5)
    assert market_move_request(make_alert(asset="1000sats"), shadow=True).holding_asset is None


def test_market_move_envelope() -> None:
    alert = make_alert()
    engine = AlertEngine(sessions=FakeSession, clock=FakeClock(NOW), settings=AnalysisSettings())  # type: ignore[arg-type]
    envelope = engine._move_envelope(alert, producer="analysis", shadow=True)
    assert envelope is not None
    assert (envelope.event_id, envelope.correlation_id) == (move_event_id(alert.id), alert.id)
    assert (envelope.type, envelope.schema_version) == (EventTypes.NOTIFICATION_REQUESTED, 2)
    assert envelope.produced_at == alert.decided_at
    assert envelope.payload == market_move_request(alert, shadow=True).model_dump(mode="json")


# --- publishing per ALERT_ORCHESTRATOR_MODE (repository functions faked) ----------------------------------


class FakeSession:
    """Stands in for both ``sessions()`` and ``session.begin()``."""

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self


class FakePublisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, EventEnvelope]] = []

    async def publish(self, stream: str, envelope: EventEnvelope, *, maxlen: int | None = None) -> str:
        self.published.append((stream, envelope))
        return "1-0"

    def envelopes(self, kind: str | None = None) -> list[EventEnvelope]:
        return [e for _, e in self.published if kind is None or e.payload["kind"] == kind]


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> list[Alert]:
    """In-memory ``alerts`` rows behind the publishing queries of the engine."""
    rows: list[Alert] = []

    async def unpublished_groups(
        _session: object, *, settled_before: datetime, limit: int = 100
    ) -> dict[tuple[str, str, datetime], list[Alert]]:
        groups: dict[tuple[str, str, datetime], list[Alert]] = {}
        for alert in sorted(rows, key=lambda a: (a.decided_at, str(a.id))):
            if alert.status == "SENT" and alert.published_at is None:
                groups.setdefault((alert.kind, alert.timeframe, alert.candle_open_time), []).append(alert)
        return {k: v for k, v in groups.items() if v[0].decided_at and v[0].decided_at <= settled_before}

    async def unpublished_confirmed(
        _session: object, *, statuses: tuple[str, ...], decided_since: datetime, limit: int = 100
    ) -> list[Alert]:
        def wanted(alert: Alert) -> bool:
            limited = alert.status == "SUPPRESSED" and (alert.suppression_reason or "").startswith(
                RATE_LIMIT_REASONS
            )
            return alert.status in statuses or limited

        return [
            a
            for a in sorted(rows, key=lambda a: (a.decided_at, str(a.id)))
            if a.published_at is None
            and a.decided_at is not None
            and a.decided_at >= decided_since
            and wanted(a)
        ]

    async def assign_event_id(_session: object, alert_ids: list[uuid.UUID], event_id: uuid.UUID) -> None:
        for alert in rows:
            if alert.id in alert_ids:
                alert.notification_event_id = event_id

    async def mark_published(
        _session: object, alert_ids: list[uuid.UUID], *, at: datetime, event_id: uuid.UUID | None = None
    ) -> None:
        for alert in rows:
            if alert.id in alert_ids:
                alert.published_at = at
                if event_id is not None:
                    alert.notification_event_id = event_id

    monkeypatch.setattr(engine_mod, "unpublished_groups", unpublished_groups)
    monkeypatch.setattr(engine_mod, "unpublished_confirmed", unpublished_confirmed)
    monkeypatch.setattr(engine_mod, "assign_event_id", assign_event_id)
    monkeypatch.setattr(engine_mod, "mark_published", mark_published)
    return rows


DECIDED = CANDLE + timedelta(minutes=5, seconds=10)


def decided_alerts() -> list[Alert]:
    """Two sent pairs on one candle, a shadow alert, three suppressed ones (two by rate rules)."""

    def one(n: int, asset: str, status: str, reason: str | None = None) -> Alert:
        return make_alert(
            n,
            asset=asset,
            status=status,
            suppression_reason=reason,
            timeframe="5m",
            decided_at=DECIDED + timedelta(seconds=n),
            metrics={"pair": f"{asset}/USDT", "exchange": "binance"},
        )

    return [
        one(1, "BTC", "SENT"),
        one(2, "ETH", "SENT"),
        one(3, "SOL", "SHADOW"),
        one(4, "BNB", "SUPPRESSED", "cooldown after HIGH alert"),
        one(5, "XRP", "SUPPRESSED", COVERED_REASON),
        one(6, "ADA", "SUPPRESSED", "not confirmed"),
    ]


def engine_for(mode: str, clock: FakeClock) -> AlertEngine:
    return AlertEngine(sessions=FakeSession, clock=clock, settings=AnalysisSettings(orchestrator_mode=mode))  # type: ignore[arg-type]


async def test_mode_off_publishes_the_legacy_message_only(table: list[Alert]) -> None:
    table.extend(decided_alerts())
    publisher = FakePublisher()
    clock = FakeClock(DECIDED + timedelta(seconds=SETTLE_S + 10))
    assert await engine_for("off", clock).publish_decided(publisher, producer="analysis") == 1  # type: ignore[arg-type]
    [envelope] = publisher.envelopes()
    assert envelope.payload["kind"] == "price_movement"
    assert [a["asset"] for a in envelope.payload["data"]["alerts"]] == ["BTC", "ETH"]
    assert envelope.event_id == group_event_id(
        "price_movement", "5m", CANDLE, [uuid.UUID(int=1), uuid.UUID(int=2)]
    )
    assert [a.published_at is not None for a in table] == [True, True, False, False, False, False]
    assert {a.notification_event_id for a in table[:2]} == {envelope.event_id}


async def test_mode_shadow_adds_shadow_market_moves_for_confirmed_alerts(table: list[Alert]) -> None:
    table.extend(decided_alerts())
    publisher = FakePublisher()
    clock = FakeClock(DECIDED + timedelta(seconds=SETTLE_S + 10))
    engine = engine_for("shadow", clock)
    assert await engine.publish_decided(publisher, producer="analysis") == 1  # type: ignore[arg-type]
    kinds = [e.payload["kind"] for e in publisher.envelopes()]
    assert kinds == ["price_movement", *["market_move"] * 5]  # legacy first, then its members, then the rest
    moves = publisher.envelopes("market_move")
    assert [m.payload["data"]["asset"] for m in moves] == ["BTC", "ETH", "SOL", "BNB", "XRP"]  # not ADA
    assert all(m.payload["shadow"] is True for m in moves)
    assert all(m.event_id == move_event_id(m.correlation_id) for m in moves if m.correlation_id)
    assert all(stream == Streams.ALERTS_OUTBOX for stream, _ in publisher.published)
    assert [a.published_at is not None for a in table] == [True, True, True, True, True, False]
    # Rows published alone carry the event ID of their market_move request.
    assert table[2].notification_event_id == move_event_id(table[2].id)
    assert await engine.publish_decided(publisher, producer="analysis") == 0  # type: ignore[arg-type]
    assert len(publisher.published) == 6


async def test_mode_shadow_sends_exactly_the_legacy_messages_of_mode_off(table: list[Alert]) -> None:
    clock = FakeClock(DECIDED + timedelta(seconds=SETTLE_S + 10))
    legacy: dict[str, list[dict[str, Any]]] = {}
    for mode in ("off", "shadow"):
        table.clear()
        table.extend(decided_alerts())
        publisher = FakePublisher()
        await engine_for(mode, clock).publish_decided(publisher, producer="analysis")  # type: ignore[arg-type]
        legacy[mode] = [e.model_dump() for e in publisher.envelopes() if e.payload["kind"] != "market_move"]
    assert legacy["shadow"] == legacy["off"]
    assert [e["schema_version"] for e in legacy["off"]] == [1]


async def test_mode_off_publishes_the_pre_m4_message(table: list[Alert]) -> None:
    """Golden: the envelope and payload the pre-M4 publisher produced for a two-pair group (strongest first,
    v1 fields only); only the event ID now comes from the member set (R11)."""
    btc, eth, *_ = decided_alerts()
    eth.severity = "EXTREME"
    table.extend([btc, eth])
    publisher = FakePublisher()
    clock = FakeClock(DECIDED + timedelta(seconds=SETTLE_S + 10))
    assert await engine_for("off", clock).publish_decided(publisher, producer="analysis") == 1  # type: ignore[arg-type]
    [(stream, envelope)] = publisher.published
    confirmation = {
        "by": "higher_timeframe",
        "timeframe": "1h",
        "gate_version": 2,
        "escalated_from": "MODERATE",
        "cross_check": {"sources": {}, "divergent": [], "available": False},
    }
    assert envelope.payload == {
        "kind": "price_movement",
        "severity": "CRITICAL",
        "data": {
            "timeframe": "5m",
            "candle_open_time": "2026-12-09T02:00:00+00:00",
            "severity": "EXTREME",
            "alerts": [
                {
                    "alert_id": "00000000-0000-0000-0000-000000000002",
                    "asset": "ETH",
                    "direction": "down",
                    "severity": "EXTREME",
                    "metrics": {"pair": "ETH/USDT", "exchange": "binance"},
                    "confirmation": confirmation,
                },
                {
                    "alert_id": "00000000-0000-0000-0000-000000000001",
                    "asset": "BTC",
                    "direction": "down",
                    "severity": "HIGH",
                    "metrics": {"pair": "BTC/USDT", "exchange": "binance"},
                    "confirmation": confirmation,
                },
            ],
        },
        "silent": False,
        "category": None,
        "reply_to_message_id": None,
        "expires_at": None,
        "buttons": [],
    }
    assert stream == Streams.ALERTS_OUTBOX
    assert (envelope.type, envelope.schema_version, envelope.producer) == (
        EventTypes.NOTIFICATION_REQUESTED,
        1,
        "analysis",
    )
    assert (envelope.produced_at, envelope.correlation_id) == (btc.decided_at, btc.id)
    assert envelope.event_id == group_event_id("price_movement", "5m", CANDLE, [btc.id, eth.id])


async def test_mode_on_publishes_market_moves_only(table: list[Alert]) -> None:
    table.extend(decided_alerts())
    publisher = FakePublisher()
    clock = FakeClock(DECIDED + timedelta(seconds=1))  # no settle wait: the orchestrator groups and settles
    assert await engine_for("on", clock).publish_decided(publisher, producer="analysis") == 5  # type: ignore[arg-type]
    moves = publisher.envelopes()
    assert {m.payload["kind"] for m in moves} == {"market_move"}
    shadow = {m.payload["data"]["asset"]: m.payload["shadow"] for m in moves}
    assert shadow == {"BTC": False, "ETH": False, "SOL": True, "BNB": True, "XRP": True}
    assert table[0].notification_event_id == move_event_id(table[0].id)


async def test_market_moves_are_published_only_for_recent_decisions(table: list[Alert]) -> None:
    table.extend(decided_alerts())
    publisher = FakePublisher()
    late = FakeClock(DECIDED + MOVE_PUBLISH_WINDOW + timedelta(minutes=1))
    await engine_for("shadow", late).publish_decided(publisher, producer="analysis")  # type: ignore[arg-type]
    # The legacy message still goes out (the notifier expires it); old shadow records are not replayed.
    assert [e.payload["kind"] for e in publisher.envelopes()] == [
        "price_movement",
        "market_move",
        "market_move",
    ]


async def test_a_broken_market_move_never_holds_back_the_legacy_message(
    table: list[Alert], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(alert: Alert, *, shadow: bool) -> None:
        raise ValueError("bad record")

    monkeypatch.setattr(engine_mod, "market_move_request", broken)
    table.extend(decided_alerts())
    publisher = FakePublisher()
    clock = FakeClock(DECIDED + timedelta(seconds=SETTLE_S + 10))
    assert await engine_for("shadow", clock).publish_decided(publisher, producer="analysis") == 1  # type: ignore[arg-type]
    assert [e.payload["kind"] for e in publisher.envelopes()] == ["price_movement"]
    assert all(a.published_at is not None for a in table[:5])  # marked, so nothing is retried every 5 s


async def test_a_group_republished_after_a_failed_mark_keeps_its_event_id(
    table: list[Alert], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11: the same members give the same event ID (the notifier skips it); a member that joined in between
    makes a new message with every member (the old code reused the leader's ID and the joiner vanished)."""
    btc, eth, *_ = decided_alerts()
    table.append(btc)
    failing = engine_mod.mark_published
    calls = 0

    async def mark_once_failing(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("database went away")
        await failing(*args, **kwargs)

    monkeypatch.setattr(engine_mod, "mark_published", mark_once_failing)
    publisher = FakePublisher()
    clock = FakeClock(DECIDED + timedelta(seconds=SETTLE_S + 10))
    engine = engine_for("off", clock)
    with pytest.raises(ConnectionError):
        await engine.publish_decided(publisher, producer="analysis")  # type: ignore[arg-type]
    await engine.publish_decided(publisher, producer="analysis")  # type: ignore[arg-type]
    first, again = publisher.envelopes()
    assert first.event_id == again.event_id == group_event_id("price_movement", "5m", CANDLE, [btc.id])

    # Again from the start: BTC alone is published, marking it fails, and ETH joins before the retry.
    btc.published_at = None
    calls = 0
    publisher = FakePublisher()
    with pytest.raises(ConnectionError):
        await engine.publish_decided(publisher, producer="analysis")  # type: ignore[arg-type]
    table.append(eth)
    assert await engine.publish_decided(publisher, producer="analysis") == 1  # type: ignore[arg-type]
    first, grown = publisher.envelopes()
    assert [a["asset"] for a in first.payload["data"]["alerts"]] == ["BTC"]
    assert [a["asset"] for a in grown.payload["data"]["alerts"]] == ["BTC", "ETH"]  # BTC repeats, ETH is kept
    assert (
        grown.event_id == group_event_id("price_movement", "5m", CANDLE, [btc.id, eth.id]) != first.event_id
    )
    assert notification_data([btc, eth]) == grown.payload["data"]
    assert btc.notification_event_id == eth.notification_event_id == grown.event_id
    assert btc.published_at is not None
    assert eth.published_at is not None


# --- R14 repaired candles ---------------------------------------------------------------------------------


R14_NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
R14_NOW_MS = int(R14_NOW.timestamp() * 1000)


def kline(timeframe: Timeframe, open_time: int, close: float = 100.5) -> Candle:
    return Candle(
        symbol="BTCUSDT",
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time_for(open_time, timeframe),
        open=100.0,
        high=101.0,
        low=99.0,
        close=close,
        volume=10.0,
        quote_volume=1000.0,
        trades=5,
        taker_buy_base=4.0,
        taker_buy_quote=400.0,
    )


class RecordingPublisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, EventEnvelope, int | None]] = []

    async def publish(self, stream: str, envelope: EventEnvelope, *, maxlen: int | None = None) -> str:
        self.published.append((stream, envelope, maxlen))
        return "1-0"


async def test_repaired_candles_are_published_while_recent() -> None:
    ctx = SimpleNamespace(clock=FakeClock(R14_NOW), publisher=RecordingPublisher(), service_name="ingestor")
    hook = IngestorService(IngestorSettings(repaired_event_max_age_s=3600))._repaired_event_hook(ctx)  # type: ignore[arg-type]
    assert hook is not None
    too_old = kline(Timeframe.M5, R14_NOW_MS - HOUR_MS - 2 * M5)  # closed 65 min ago
    oldest_kept = kline(Timeframe.M5, R14_NOW_MS - HOUR_MS - M5)  # closed exactly 60 min ago
    newest = kline(Timeframe.M5, R14_NOW_MS - M5, close=101.25)  # closed just now
    await hook(MARKET, Timeframe.M5, [too_old, oldest_kept, newest])
    assert [e.payload["open_time"] for _, e, _ in ctx.publisher.published] == [
        oldest_kept.open_time,
        newest.open_time,
    ]
    stream, envelope, maxlen = ctx.publisher.published[-1]
    assert (stream, maxlen) == (Streams.MD_KLINE_CLOSED, ingestor._KLINE_EVENTS_MAXLEN)
    assert (envelope.type, envelope.producer) == (EventTypes.KLINE_CLOSED, "ingestor")
    assert envelope.payload == {
        "market_id": 1,
        "symbol": "BTCUSDT",
        "timeframe": "5m",
        "open_time": newest.open_time,
        "close": 101.25,
        "volume": 10.0,
        "repaired": True,
    }


def test_repaired_events_can_be_turned_off() -> None:
    service = IngestorService(IngestorSettings(repaired_events=False))
    assert service._repaired_event_hook(SimpleNamespace()) is None  # type: ignore[arg-type]


class PagedSource:
    """``klines`` like Binance REST: candles in range, at most ``page`` per request."""

    def __init__(self, candles: list[Candle], page: int) -> None:
        self.candles = candles
        self.page = page

    async def klines(self, symbol: str, timeframe: Timeframe, *, start_ms: int, end_ms: int) -> list[Candle]:
        return [c for c in self.candles if start_ms <= c.open_time <= end_ms][: self.page]


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[list[int]]:
    """Replaces the database write; returns the open times of each upsert."""
    batches: list[list[int]] = []

    async def fake_upsert(session: object, market_id: int, items: list[Candle], *, source: str) -> int:
        assert source == "rest"
        batches.append([c.open_time for c in items])
        return len(items)

    monkeypatch.setattr(sync_module, "upsert_candles", fake_upsert)
    return batches


def make_sync(on_stored: Any) -> CandleSync:
    candles = [kline(Timeframe.M5, T0 + i * M5) for i in range(6)]
    return CandleSync(
        rest=PagedSource(candles, page=4),
        sessions=FakeSession,  # type: ignore[arg-type]
        clock=FakeClock(R14_NOW),
        on_stored=on_stored,
    )


async def test_sync_announces_only_the_candles_it_filled_in(stored: list[list[int]]) -> None:
    announced: list[list[int]] = []

    async def hook(market: MarketRef, timeframe: Timeframe, filled: list[Candle]) -> None:
        assert (market, timeframe) == (MARKET, Timeframe.M5)
        announced.append([c.open_time for c in filled])

    sync = make_sync(hook)
    holes = {T0 + M5, T0 + 4 * M5}
    await sync._fetch_range(MARKET, Timeframe.M5, T0, T0 + 5 * M5, SyncResult(), missing=holes)
    assert stored == [[T0 + i * M5 for i in range(4)], [T0 + 4 * M5, T0 + 5 * M5]]  # two pages
    assert announced == [[T0 + M5], [T0 + 4 * M5]]  # one notice per committed page, holes only
    announced.clear()
    await sync._fetch_range(MARKET, Timeframe.M5, T0, T0 + 5 * M5, SyncResult())  # backfill: all were missing
    assert announced == [[T0 + i * M5 for i in range(4)], [T0 + 4 * M5, T0 + 5 * M5]]


async def test_a_failing_hook_never_stops_the_sync(stored: list[list[int]]) -> None:
    async def broken(market: MarketRef, timeframe: Timeframe, filled: list[Candle]) -> None:
        raise ConnectionError("redis is down")

    result = SyncResult()
    fetched = await make_sync(broken)._fetch_range(MARKET, Timeframe.M5, T0, T0 + 5 * M5, result)
    assert fetched == {T0 + i * M5 for i in range(6)}
    assert (result.fetched, result.requests) == (6, 2)

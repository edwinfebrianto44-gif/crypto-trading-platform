"""Unit tests of the risk runner's pure parts (app/risk/runner.py) and the analysis service loops."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.config import ResearchSettings, RiskSettings
from app.notifier.contracts import RiskAlertData
from app.notifier.messages import NotificationCategory, NotificationKind, Priority
from app.risk import commands, runner
from app.risk.checklist import CheckAnswer
from app.risk.gate import GateResult
from app.risk.levels import HysteresisState, RiskLevel
from app.risk.runner import (
    RiskEvaluation,
    StoredState,
    alert_kind,
    alert_priority,
    dedupe_key,
    risk_request,
    stable_id,
)
from app.services import analysis
from app.ta.frame import CandleRow
from app.ta.levels import Level, LevelSet

NOW = datetime(2026, 12, 16, 7, 30, tzinfo=UTC)
CANDLE = 1_797_400_800_000


def state(level: RiskLevel, **changes: Any) -> StoredState:
    values: dict[str, Any] = {"hysteresis": HysteresisState(level, 0, NOW - timedelta(hours=3))}
    return StoredState(**(values | changes))


def evaluation(
    level: RiskLevel,
    previous: StoredState | None,
    *,
    full: bool = True,
    below: bool = False,
    near: bool = False,
) -> RiskEvaluation:
    since = previous.hysteresis.since if previous and previous.hysteresis.level is level else NOW
    after = StoredState(
        HysteresisState(level, 0, since), candle_1h=CANDLE, below_bearish=below, near_bearish=near
    )
    return RiskEvaluation(
        portfolio="utama",
        asset="BTC",
        evaluated_at=NOW,
        full=full,
        gate=GateResult(ok=True, primary=None, missing=()),
        answers=(),
        computed=level,
        previous=previous,
        state=after,
        below_bearish=below,
        near_bearish=near,
        data=cast("RiskAlertData", {}),
        price_refs={},
        technical=None,
        scenario_set=None,
    )


def test_stored_state_round_trip_and_rejects_other_versions() -> None:
    stored = StoredState(
        HysteresisState(RiskLevel.HIGH, 1, NOW),
        high_since=NOW - timedelta(hours=2),
        candle_1h=CANDLE,
        position_updated_at=NOW.isoformat(),
        below_bearish=True,
        levels_idr={"s1": "1520000", "bearish": "1512000"},
        reminded_on="2026-12-16",
    )
    value = stored.to_json()
    assert value["rules_version"] == 1
    assert StoredState.from_json(value) == stored
    assert StoredState.from_json(value | {"rules_version": 2}) is None
    assert StoredState.from_json(value | {"level": "PANIC"}) is None
    assert StoredState.from_json(value | {"since": "2026-12-16T07:30:00"}) is None  # no time zone
    assert StoredState.from_json(None) is None


def test_first_evaluation_and_level_changes_are_recorded() -> None:
    assert runner._trigger(evaluation(RiskLevel.NORMAL, None)) == "level"
    assert runner._trigger(evaluation(RiskLevel.HIGH, state(RiskLevel.NORMAL))) == "level"
    assert runner._trigger(evaluation(RiskLevel.NORMAL, state(RiskLevel.NORMAL))) is None


def test_bearish_break_only_on_a_full_evaluation_and_once() -> None:
    previous = state(RiskLevel.HIGH)
    assert runner._trigger(evaluation(RiskLevel.HIGH, previous, below=True)) == "bearish_break"
    assert runner._trigger(evaluation(RiskLevel.HIGH, previous, below=True, full=False)) is None
    already = state(RiskLevel.HIGH, below_bearish=True)
    assert runner._trigger(evaluation(RiskLevel.HIGH, already, below=True)) is None


def test_near_bearish_only_while_elevated() -> None:
    assert (
        runner._trigger(evaluation(RiskLevel.ELEVATED, state(RiskLevel.ELEVATED), near=True))
        == "near_bearish"
    )
    assert runner._trigger(evaluation(RiskLevel.WATCH, state(RiskLevel.WATCH), near=True)) is None
    near = state(RiskLevel.ELEVATED, near_bearish=True)
    assert runner._trigger(evaluation(RiskLevel.ELEVATED, near, near=True)) is None


@pytest.mark.parametrize(
    ("level", "priority", "kind"),
    [
        (RiskLevel.CRITICAL, Priority.P0, "risk_level"),
        (RiskLevel.HIGH, Priority.P1, "risk_level"),
        (RiskLevel.ELEVATED, Priority.P2, "risk_level"),
        (RiskLevel.WATCH, Priority.P2, "risk_level"),
        (RiskLevel.NORMAL, None, "risk_level"),
        (RiskLevel.INSUFFICIENT, None, "data_gap"),
    ],
)
def test_routing_per_level(level: RiskLevel, priority: Priority | None, kind: str) -> None:
    assert alert_priority("level", level) is priority
    assert alert_kind("level", level) == kind
    assert alert_kind("bearish_break", level) == "scenario_level"


def test_near_bearish_is_high_priority() -> None:
    assert alert_priority("near_bearish", RiskLevel.ELEVATED) is Priority.P1


def test_dedupe_keys_and_ids_are_stable() -> None:
    changed = evaluation(RiskLevel.HIGH, state(RiskLevel.NORMAL))
    assert dedupe_key(changed, "level") == f"risk:utama:BTC:level:HIGH:{NOW.isoformat()}"
    broken = evaluation(RiskLevel.HIGH, state(RiskLevel.HIGH), below=True)
    assert dedupe_key(broken, "bearish_break") == f"risk:utama:BTC:bearish_break:{CANDLE}"
    assert stable_id("a") == stable_id("a") != stable_id("b")


def test_requests_carry_the_orchestrator_fields() -> None:
    critical = risk_request(
        NotificationKind.RISK_LEVEL_CHANGED,
        {"asset": "BTC"},
        priority=Priority.P0,
        key="risk:BTC",
        level=RiskLevel.CRITICAL,
        asset="BTC",
        now=NOW,
    )
    assert critical.category is NotificationCategory.PORTFOLIO
    assert (critical.dedupe_key, critical.group_key, critical.level_rank) == ("risk:BTC", "risk:BTC", 4)
    assert critical.expires_at == NOW + timedelta(minutes=30)
    assert critical.holding_asset == "BTC"
    assert critical.shadow is None  # shadow unless NOTIFY_PUSH_KINDS lists the kind
    high = risk_request(
        NotificationKind.RISK_LEVEL_CHANGED,
        {},
        priority=Priority.P1,
        key="risk:x",
        level=RiskLevel.HIGH,
        asset="weird-asset",
        now=NOW,
    )
    assert high.expires_at is None
    assert high.holding_asset is None


def level(price: float, touches: int) -> Level:
    return Level(
        price=price, kind="support", touches=touches, strength=1.0, sources=("swing_1h",), last_touch_ms=0
    )


def test_supports_need_two_touches_and_lie_below_the_price() -> None:
    levels = LevelSet(
        price=100.0,
        atr_1h=1.0,
        support=level(97.0, 1),
        support2=level(95.0, 2),
        resistance=Level(105.0, "resistance", 1, 1.0, ("pivot_r1",), 0),
        resistance2=None,
        support_atr=3.0,
        resistance_atr=5.0,
        levels=(level(90.0, 3), level(95.0, 2), level(97.0, 1), level(101.0, 4)),
    )
    supports = runner.supports_idr(levels, Decimal(16000))
    assert supports == {"s1": "1520000", "s2": "1440000", "r1": "1680000"}
    assert runner.supports_idr(None, Decimal(1)) == {"s1": None, "s2": None, "r1": None}


def row(open_time: int, close: float) -> CandleRow:
    return CandleRow(open_time, close, close, close, close, 1.0, None, None)


def test_24h_return_needs_the_candle_of_24_hours_before() -> None:
    hour = 3_600_000
    rows = [row(i * hour, 100.0 + i) for i in range(25)]
    assert runner._ret_24h(rows) == pytest.approx(124 / 100 - 1)
    assert runner._ret_24h(rows[1:]) is None


def test_unknown_questions_are_listed_in_indonesian() -> None:
    answers = [
        CheckAnswer(2, "support_break", "unknown", {}),
        CheckAnswer(3, "beyond_noise", "no", {}),
        CheckAnswer(9, "liquidity_worse", "unknown", {}),
    ]
    assert runner._unknown_texts(answers) == [
        "pertanyaan 2: support terverifikasi belum ada",
        "pertanyaan 9: snapshot order book belum ada",
    ]


async def test_precision_without_references_is_marked() -> None:
    outcome = await runner.precision_outcome(cast("Any", None), {}, NOW, 4)
    assert outcome == {"fell_further": None, "reason": "no_reference", "horizon_h": 4}


class FakeWatchdog:
    def __init__(self) -> None:
        self.registered: dict[str, float] = {}
        self.beats: list[str] = []
        self.unregistered: list[str] = []

    def register(self, name: str, max_silence_s: float) -> None:
        self.registered[name] = max_silence_s

    def beat(self, name: str) -> None:
        self.beats.append(name)

    def unregister(self, name: str) -> None:
        self.unregistered.append(name)


def context() -> Any:
    return SimpleNamespace(
        watchdog=FakeWatchdog(),
        stopping=asyncio.Event(),
        settings=SimpleNamespace(runtime=SimpleNamespace(watchdog_max_silence_s=300.0)),
        session_factory=None,
        redis=None,
        publisher=None,
        clock=None,
    )


async def test_risk_loop_beats_logs_failures_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    calls: list[str] = []

    class FakeRunner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls.append(kwargs["producer"])

        async def run_once(self) -> int:
            calls.append("run")
            if calls.count("run") == 1:
                raise RuntimeError("database down")
            ctx.stopping.set()
            return 1

    monkeypatch.setattr(analysis, "RiskRunner", FakeRunner)
    service = analysis.AnalysisService(cast("Any", None), risk=RiskSettings(interval_s=10))
    # RISK_INTERVAL_S is at least 10 s; the test waits 10 ms after the failure.
    monkeypatch.setattr(service, "_risk", SimpleNamespace(interval_s=0.01, portfolio_list=("utama",)))
    await asyncio.wait_for(service._risk_loop(ctx), timeout=30)
    assert calls == ["analysis", "run", "run"]
    assert ctx.watchdog.registered == {"risk_runner": 300.0}
    assert ctx.watchdog.beats.count("risk_runner") == 2
    assert ctx.watchdog.unregistered == ["risk_runner"]


async def test_outcome_loop_beats_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()

    class FakeFiller:
        def __init__(self, *args: Any) -> None:
            pass

        async def run_once(self) -> int:
            ctx.stopping.set()
            return 3

    monkeypatch.setattr(analysis, "OutcomeFiller", FakeFiller)
    service = analysis.AnalysisService(cast("Any", None), research=ResearchSettings(outcomes_interval_s=200))
    await asyncio.wait_for(service._outcome_loop(ctx), timeout=30)
    assert ctx.watchdog.registered == {"signal_outcomes": 400.0}
    assert ctx.watchdog.unregistered == ["signal_outcomes"]


def test_precision_report_counts_measured_alerts() -> None:
    rows: list[tuple[str, str, dict[str, object] | None]] = [
        ("BTC", "HIGH", {"fell_further": True}),
        ("BTC", "HIGH", {"fell_further": False}),
        ("ETH", "HIGH", None),
        ("ETH", "CRITICAL", {"fell_further": None, "reason": "no_candles"}),
    ]
    assert commands.precision_report(rows) == [
        "level     alerts  measured  fell_further",
        "HIGH           3         2     1 (50%)",
        "CRITICAL       1         0     0 (-)",
    ]


def test_replay_report_counts_per_wib_day_and_lists_samples() -> None:
    counts = {"yes": 7, "no": 2, "unknown": 1}
    events = [
        commands.ReplayEvent(NOW, "BTC", RiskLevel.NORMAL, None, "level", "stored", counts, None),
        commands.ReplayEvent(
            NOW + timedelta(hours=1),
            "BTC",
            RiskLevel.HIGH,
            RiskLevel.NORMAL,
            "level",
            "P1",
            counts,
            "1512000",
        ),
        commands.ReplayEvent(
            NOW + timedelta(hours=17),
            "BTC",
            RiskLevel.CRITICAL,
            RiskLevel.HIGH,
            "level",
            "P0",
            counts,
            "1400000",
        ),
    ]
    lines = commands.replay_report(events)
    assert lines[:3] == [
        "day (WIB)   P0  P1  P2  stored",
        "2026-12-16   0   1   0       1",
        "2026-12-17   1   0   0       0",
    ]
    assert lines[4] == "  2026-12-16 15:30 BTC NORMAL -> HIGH (level, P1) · 7 ya · 1 ? · Bearish 1512000"
    assert lines[-1].endswith("- -> NORMAL (level, stored) · 7 ya · 1 ? · Bearish -")

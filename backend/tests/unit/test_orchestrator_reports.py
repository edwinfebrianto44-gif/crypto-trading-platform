"""Pure parts of report C, report E v2, ``/contoh`` and the orchestrator CLI commands (WP-ORCH-INT part B)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.clock import FakeClock
from app.core.config import NotifierSettings
from app.notifier.analysis_templates import ANALYSIS_RENDERERS, SAMPLE_ALIASES
from app.notifier.messages import (
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Priority,
    Severity,
)
from app.notifier.report_c import report_c_due, report_c_request, report_date
from app.notifier.report_e import availability
from app.orchestrator.commands import format_replay, parse_holdings, replay_json, replay_window
from app.orchestrator.policy import policy_for
from app.orchestrator.replay import ReplayEvent, simulate
from app.orchestrator.samples import ALIAS_KINDS, SAMPLE_KINDS, normalize_alias
from app.orchestrator.state import OrchestratorConfig
from app.telegram.router import BOT_COMMANDS, PORTFOLIO_COMMANDS, BotAction, CommandRateLimiter, route
from app.telegram.updates import IncomingUpdate

WIB_0710 = datetime(2026, 12, 18, 0, 10, tzinfo=UTC)  # 07:10 WIB


def settings(**values: str) -> NotifierSettings:
    return NotifierSettings(**values)  # type: ignore[arg-type]


# --- report C schedule and request ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "last", "due"),
    [
        (WIB_0710 - timedelta(seconds=1), None, False),  # 07:09:59 WIB
        (WIB_0710, None, True),
        (WIB_0710, date(2026, 12, 17), True),
        (WIB_0710, date(2026, 12, 18), False),  # already sent today
        (WIB_0710 + timedelta(hours=10), date(2026, 12, 17), True),  # missed at 07:10, sent later that day
        (datetime(2026, 12, 18, 17, 30, tzinfo=UTC), date(2026, 12, 18), False),  # 00:30 WIB on the 19th
        (datetime(2026, 12, 19, 0, 9, tzinfo=UTC), date(2026, 12, 18), False),  # 07:09 WIB on the 19th
    ],
)
def test_report_c_is_due_once_per_wib_day_from_0710(now: datetime, last: date | None, due: bool) -> None:
    assert report_c_due(now, last, settings()) is due


def test_report_c_time_follows_the_setting() -> None:
    later = settings(portfolio_report_time_wib="08:00")
    assert not report_c_due(WIB_0710, None, later)
    assert report_c_due(WIB_0710 + timedelta(minutes=50), None, later)


def test_naive_times_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        report_c_due(datetime(2026, 12, 18, 7, 10), None, settings())


def test_report_date_is_the_wib_day() -> None:
    assert report_date(datetime(2026, 12, 17, 18, 0, tzinfo=UTC)) == date(2026, 12, 18)


def test_report_c_request_is_a_scheduled_p2_with_a_daily_dedupe_key() -> None:
    data = {"report_date": "2026-12-18", "generated_at": WIB_0710.isoformat()}
    request = report_c_request(data, now=WIB_0710)  # type: ignore[arg-type]
    assert request.kind is NotificationKind.REPORT_PORTFOLIO_DAILY
    assert (request.priority, request.category) == (Priority.P2, NotificationCategory.PORTFOLIO)
    assert request.dedupe_key == "report_c:2026-12-18"
    assert request.expires_at == WIB_0710 + timedelta(hours=6)
    assert request.shadow is None  # NOTIFY_PUSH_KINDS decides
    policy = policy_for(NotificationKind.REPORT_PORTFOLIO_DAILY)
    assert (policy.priority, policy.expiry) == (Priority.P2, timedelta(hours=6))
    # Survives the outbox round trip.
    assert NotificationRequest.model_validate(request.model_dump(mode="json")) == request


# --- report E v2 availability -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("intervals", "expected"),
    [
        ([], (100.0, 0)),
        ([(0.0, 864.0)], (99.0, 1)),
        ([(0.0, 864.0), (432.0, 1296.0)], (98.5, 2)),  # overlap counted once
        ([(-1000.0, 432.0)], (99.5, 1)),  # clipped at the window start
        ([(-2000.0, -1000.0), (86_400.0, 90_000.0)], (100.0, 0)),  # outside the window
        ([(0.0, 86_400.0)], (0.0, 1)),
    ],
)
def test_availability_merges_and_clips_outages(
    intervals: list[tuple[float, float]], expected: tuple[float, int]
) -> None:
    assert availability(intervals, start=0.0, end=86_400.0) == expected


def test_availability_needs_a_window() -> None:
    with pytest.raises(ValueError, match="empty window"):
        availability([], start=10.0, end=10.0)


# --- /contoh ------------------------------------------------------------------------------------------------


def test_aliases_match_the_template() -> None:
    assert tuple(ALIAS_KINDS) == SAMPLE_ALIASES
    for kinds in ALIAS_KINDS.values():
        assert all(kind in ANALYSIS_RENDERERS for kind in kinds)


def test_sample_kinds_are_the_new_non_reply_kinds() -> None:
    assert NotificationKind.MARKET_MOVE in SAMPLE_KINDS
    assert NotificationKind.REPORT_PORTFOLIO_DAILY in SAMPLE_KINDS
    assert NotificationKind.REPLY_SAMPLES not in SAMPLE_KINDS
    assert NotificationKind.PRICE_MOVEMENT not in SAMPLE_KINDS


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        (" Risiko ", "risiko"),
        ("pasar lagi", "pasar"),
        ("x" * 50, "x" * 30),
    ],
)
def test_alias_is_normalized(alias: str | None, expected: str | None) -> None:
    assert normalize_alias(alias) == expected


def test_contoh_is_routed_to_the_portfolio_handler(clock: FakeClock) -> None:
    assert "contoh" in PORTFOLIO_COMMANDS
    assert "contoh" in [name for name, _ in BOT_COMMANDS]
    update = IncomingUpdate(
        update_id=1,
        kind="message",
        from_user_id=7,
        chat_id=7,
        chat_type="private",
        message_id=10,
        text="/contoh risiko",
        forwarded=False,
        date=None,
        callback_id=None,
    )
    decision = route(
        update,
        chat_id=7,
        allowed_users=frozenset({7}),
        limiter=CommandRateLimiter(10, clock),
        max_text_chars=1000,
        bot_username=None,
    )
    assert decision.action == BotAction("command", "contoh", "risiko")


# --- notify-replay ----------------------------------------------------------------------------------------


def test_replay_window_defaults_to_seven_wib_days() -> None:
    since, until = replay_window(start=None, end=None, today=date(2026, 12, 18), days=7)
    assert since.isoformat() == "2026-12-12T00:00:00+07:00"
    assert until.isoformat() == "2026-12-19T00:00:00+07:00"
    with pytest.raises(ValueError, match="after"):
        replay_window(start=date(2026, 12, 19), end=date(2026, 12, 18), today=date(2026, 12, 18), days=7)


def test_holdings_are_parsed() -> None:
    assert parse_holdings(" btc, ETH ,,") == frozenset({"BTC", "ETH"})
    assert parse_holdings(None) == frozenset()


def test_format_replay_prints_days_reasons_and_the_p1_peak() -> None:
    at = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
    events = [
        ReplayEvent(
            at=at,
            event_id=uuid.uuid5(uuid.NAMESPACE_URL, "e1"),
            request=NotificationRequest(kind=NotificationKind.SERVICE_DOWN, severity=Severity.CRITICAL),
        ),
        ReplayEvent(
            at=at + timedelta(minutes=1),
            event_id=uuid.uuid5(uuid.NAMESPACE_URL, "e2"),
            request=NotificationRequest(kind=NotificationKind.RISK_REMINDER),  # shadow
        ),
    ]
    result = simulate(events, config=OrchestratorConfig.from_settings(settings()), holdings=frozenset())
    lines = format_replay(result, {date(2026, 12, 18): 3})
    assert lines[0].split()[0] == "day"
    assert lines[0].split()[-1] == "legacy_sent"
    day_line = next(
        line for line in lines if line.strip().startswith("2026-12-18") and "suppressed:" not in line
    )
    assert day_line.split()[-1] == "3"
    assert any("suppressed: shadow 1" in line for line in lines)
    assert lines[-1] == f"max orchestrated P1 per clock hour: {result.max_p1_per_hour}"
    as_json = replay_json(result, {date(2026, 12, 18): 3})
    assert as_json["legacy_sent"] == {"2026-12-18": 3}
    assert as_json["per_day"]["2026-12-18"]["push_P1"] == 1

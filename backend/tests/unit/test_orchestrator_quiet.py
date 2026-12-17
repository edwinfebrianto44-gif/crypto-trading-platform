"""Quiet hours and the digest tick schedule, judged in WIB (SPEC M4 §B.3 steps 7 and 9)."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

import pytest

from app.core.timefmt import WIB
from app.orchestrator.quiet import (
    in_quiet_hours,
    next_digest_tick,
    next_quiet_start,
    parse_quiet_hours,
    quiet_end,
)

DEFAULT = (time(23, 0), time(6, 0))


def wib(day: int, hour: int, minute: int = 0, second: int = 0, micro: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, micro, tzinfo=WIB)


# --- parsing -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "window"),
    [
        ("23-06", DEFAULT),
        ("23:00-06:00", DEFAULT),
        (" 22:30 - 06:15 ", (time(22, 30), time(6, 15))),
        ("01-05", (time(1, 0), time(5, 0))),
    ],
)
def test_parse_quiet_hours(text: str, window: tuple[time, time]) -> None:
    assert parse_quiet_hours(text) == window


@pytest.mark.parametrize("text", ["", "23", "23-23", "24-06", "23:60-06", "ab-06", "23-06-07"])
def test_parse_quiet_hours_rejects_bad_text(text: str) -> None:
    with pytest.raises(ValueError, match=r"expected|differ"):
        parse_quiet_hours(text)


# --- in_quiet_hours ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "quiet"),
    [
        (wib(19, 22, 59, 59, 999_999), False),
        (wib(19, 23), True),
        (wib(20, 0), True),
        (wib(20, 2), True),
        (wib(20, 5, 59, 59), True),
        (wib(20, 6), False),
        (wib(20, 12), False),
    ],
)
def test_wrapping_window_includes_start_and_excludes_end(moment: datetime, quiet: bool) -> None:
    assert in_quiet_hours(moment, DEFAULT) is quiet


def test_quiet_hours_are_judged_in_wib_whatever_the_input_zone() -> None:
    assert in_quiet_hours(datetime(2026, 12, 19, 16, 0, tzinfo=UTC), DEFAULT)  # 23:00 WIB
    assert not in_quiet_hours(datetime(2026, 12, 19, 15, 59, tzinfo=UTC), DEFAULT)  # 22:59 WIB
    assert not in_quiet_hours(datetime(2026, 12, 19, 23, 0, tzinfo=UTC), DEFAULT)  # 06:00 WIB


def test_window_inside_one_day() -> None:
    window = (time(1, 0), time(5, 0))
    assert not in_quiet_hours(wib(20, 0, 59), window)
    assert in_quiet_hours(wib(20, 1), window)
    assert in_quiet_hours(wib(20, 4, 59), window)
    assert not in_quiet_hours(wib(20, 5), window)
    assert not in_quiet_hours(wib(20, 23, 30), window)


def test_naive_times_and_empty_windows_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        in_quiet_hours(datetime(2026, 12, 19, 23, 0), DEFAULT)
    with pytest.raises(ValueError, match="differ"):
        in_quiet_hours(wib(19, 23), (time(6, 0), time(6, 0)))


# --- quiet_end and next_quiet_start --------------------------------------------------------------------


def test_quiet_end_outside_the_window_is_the_moment_itself() -> None:
    moment = wib(19, 12, 34, 56)
    assert quiet_end(moment, DEFAULT) is moment


@pytest.mark.parametrize(
    ("moment", "end"),
    [
        (wib(19, 23), wib(20, 6)),
        (wib(19, 23, 30), wib(20, 6)),
        (wib(20, 2), wib(20, 6)),
        (wib(20, 5, 59), wib(20, 6)),
    ],
)
def test_quiet_end_inside_the_window(moment: datetime, end: datetime) -> None:
    assert quiet_end(moment, DEFAULT) == end


def test_quiet_end_keeps_the_input_time_zone() -> None:
    at = datetime(2026, 12, 19, 19, 0, tzinfo=UTC)  # 02:00 WIB on the 20th
    end = quiet_end(at, DEFAULT)
    assert end == datetime(2026, 12, 19, 23, 0, tzinfo=UTC)
    assert end.tzinfo is UTC


def test_next_quiet_start() -> None:
    assert next_quiet_start(wib(19, 22, 30), DEFAULT) == wib(19, 23)
    assert next_quiet_start(wib(20, 6), DEFAULT) == wib(20, 23)
    assert next_quiet_start(wib(19, 23), DEFAULT) == wib(20, 23)


# --- digest ticks --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "tick"),
    [
        (wib(19, 7), wib(19, 7)),  # at a tick: that tick
        (wib(19, 7, 0, 0, 1), wib(19, 8)),
        (wib(19, 7, 59, 59), wib(19, 8)),
        (wib(19, 21, 30), wib(19, 22)),
        (wib(19, 22), wib(19, 22)),  # last tick of the day
        (wib(19, 22, 0, 1), wib(20, 6)),  # 23:00 lies inside quiet hours
        (wib(19, 23, 30), wib(20, 6)),
        (wib(20, 3), wib(20, 6)),
        (wib(20, 6), wib(20, 6)),  # first tick of the day
    ],
)
def test_digest_ticks_are_hourly_outside_quiet_hours(moment: datetime, tick: datetime) -> None:
    assert next_digest_tick(moment, DEFAULT) == tick


def test_default_schedule_is_06_to_22_wib() -> None:
    ticks: list[datetime] = []
    at = wib(19, 0)
    while at < wib(20, 0):
        tick = next_digest_tick(at, DEFAULT)
        if tick < wib(20, 0) and tick not in ticks:
            ticks.append(tick)
        at += timedelta(minutes=7)
    assert [tick.hour for tick in ticks] == list(range(6, 23))
    assert all(tick.minute == 0 for tick in ticks)


def test_first_digest_after_quiet_hours_is_at_or_after_the_window_end() -> None:
    late = (time(23, 30), time(6, 30))
    assert next_digest_tick(quiet_end(wib(20, 2), late), late) == wib(20, 7)
    assert next_digest_tick(wib(19, 23, 10), late) == wib(20, 7)
    assert next_digest_tick(wib(19, 22, 40), late) == wib(19, 23)  # 23:00 is outside 23:30-06:30


def test_digest_interval() -> None:
    half = timedelta(minutes=30)
    assert next_digest_tick(wib(19, 7, 10), DEFAULT, interval=half) == wib(19, 7, 30)
    assert next_digest_tick(wib(19, 22, 10), DEFAULT, interval=half) == wib(19, 22, 30)
    assert next_digest_tick(wib(19, 7, 10), DEFAULT, interval=timedelta(hours=2)) == wib(19, 8)
    # 7 h does not divide a day: 00, 07, 14, 21 WIB, restarting at midnight.
    assert next_digest_tick(wib(19, 15), DEFAULT, interval=timedelta(hours=7)) == wib(19, 21)
    assert next_digest_tick(wib(19, 21, 1), DEFAULT, interval=timedelta(hours=7)) == wib(20, 7)


def test_digest_tick_keeps_the_input_time_zone() -> None:
    at = datetime(2026, 12, 19, 0, 10, tzinfo=UTC)  # 07:10 WIB
    tick = next_digest_tick(at, DEFAULT)
    assert tick == datetime(2026, 12, 19, 1, 0, tzinfo=UTC)
    assert tick.tzinfo is UTC


def test_digest_schedule_errors() -> None:
    with pytest.raises(ValueError, match="between"):
        next_digest_tick(wib(19, 7), DEFAULT, interval=timedelta(seconds=30))
    with pytest.raises(ValueError, match="between"):
        next_digest_tick(wib(19, 7), DEFAULT, interval=timedelta(days=2))
    # A daily tick at midnight always falls inside 23-06.
    with pytest.raises(ValueError, match="no digest tick"):
        next_digest_tick(wib(19, 7), DEFAULT, interval=timedelta(days=1))

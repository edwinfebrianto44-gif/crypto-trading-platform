"""Quiet hours and the digest schedule, judged in WIB (UTC+7 without daylight saving).

The window ``(start, end)`` includes ``start`` and excludes ``end``; ``start > end`` wraps midnight, so the
default ``23-06`` covers 23:00:00-05:59:59 WIB. Digest ticks are WIB midnight + k x interval (HH:00 with the
default hour) outside the window: 06:00 ... 22:00 WIB for ``23-06``. Results keep the time zone of the input.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from app.core.config import parse_quiet_window
from app.core.timefmt import WIB

QuietWindow = tuple[time, time]
DEFAULT_DIGEST_INTERVAL = timedelta(hours=1)
_DAY = timedelta(days=1)
_MIN_INTERVAL = timedelta(minutes=1)
# Days searched for a tick outside quiet hours before the schedule counts as empty.
_SEARCH_DAYS = 3


def require_aware(moment: datetime, name: str = "time") -> None:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def parse_quiet_hours(text: str) -> QuietWindow:
    """``"23-06"`` or ``"23:00-06:00"`` (the grammar of ``NOTIFY_QUIET_HOURS_WIB``)."""
    return parse_quiet_window(text)


def in_quiet_hours(at: datetime, window: QuietWindow) -> bool:
    require_aware(at, "at")
    start, end = _checked(window)
    clock = at.astimezone(WIB).time()
    if start < end:
        return start <= clock < end
    return clock >= start or clock < end


def quiet_end(at: datetime, window: QuietWindow) -> datetime:
    """The end of the quiet period that contains ``at``; ``at`` itself when it is outside the window."""
    if not in_quiet_hours(at, window):
        return at
    local = at.astimezone(WIB)
    end = local.replace(hour=window[1].hour, minute=window[1].minute, second=0, microsecond=0)
    if end <= local:
        end += _DAY
    return end.astimezone(at.tzinfo)


def next_quiet_start(at: datetime, window: QuietWindow) -> datetime:
    """The first start of quiet hours strictly after ``at``."""
    require_aware(at, "at")
    start = _checked(window)[0]
    local = at.astimezone(WIB)
    begin = local.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if begin <= local:
        begin += _DAY
    return begin.astimezone(at.tzinfo)


def next_digest_tick(
    at: datetime, window: QuietWindow, *, interval: timedelta = DEFAULT_DIGEST_INTERVAL
) -> datetime:
    """The first digest tick at or after ``at``. ``interval`` (``NOTIFY_DIGEST_INTERVAL_S``) restarts at every
    WIB midnight, so an interval that does not divide 24 hours gives a shorter last slot of the day."""
    require_aware(at, "at")
    _checked(window)
    if not _MIN_INTERVAL <= interval <= _DAY:
        raise ValueError("digest interval must be between 1 minute and 24 hours")
    local = at.astimezone(WIB)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    slot = -(-(local - day) // interval)  # ceiling division
    for _ in range(_SEARCH_DAYS):
        while slot * interval < _DAY:
            tick = day + slot * interval
            if not in_quiet_hours(tick, window):
                return tick.astimezone(at.tzinfo)
            slot += 1
        day += _DAY
        slot = 0
    raise ValueError("no digest tick outside quiet hours")


def _checked(window: QuietWindow) -> QuietWindow:
    if window[0] == window[1]:
        raise ValueError("quiet window start and end must differ")
    return window

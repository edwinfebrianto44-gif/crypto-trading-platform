"""Human-readable time and size formatting for Indonesian messages.

WIB is a fixed UTC+7 offset without daylight saving, so no time-zone database is needed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7), "WIB")
_MONTHS_ID = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def _require_aware(moment: datetime) -> None:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("timezone-aware datetime required")


def format_wib(moment: datetime, *, with_utc: bool = True) -> str:
    """``08 Des 2026 14:20 WIB (07:20 UTC)``."""
    _require_aware(moment)
    local = moment.astimezone(WIB)
    text = f"{local.day:02d} {_MONTHS_ID[local.month - 1]} {local.year} {local:%H:%M} WIB"
    if with_utc:
        text += f" ({moment.astimezone(UTC):%H:%M} UTC)"
    return text


def format_date_wib(moment: datetime) -> str:
    """``08 Des 2026`` (calendar date in WIB)."""
    _require_aware(moment)
    local = moment.astimezone(WIB)
    return f"{local.day:02d} {_MONTHS_ID[local.month - 1]} {local.year}"


def format_duration(seconds: float) -> str:
    """``45 detik``, ``3 menit 10 detik``, ``2 jam 5 menit``, ``1 hari 3 jam``."""
    total = max(0, round(seconds))
    days, rest = divmod(total, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days} hari {hours} jam" if hours else f"{days} hari"
    if hours:
        return f"{hours} jam {minutes} menit" if minutes else f"{hours} jam"
    if minutes:
        return f"{minutes} menit {secs} detik" if secs else f"{minutes} menit"
    return f"{secs} detik"


def format_bytes(size: float) -> str:
    """``12,3 MB`` (decimal comma, binary units)."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}".replace(".", ",")
        value /= 1024
    raise AssertionError("unreachable")

"""CLI commands of the orchestrator (SPEC M4 §B.3): ``notify-replay`` and ``notify-samples``.

``notify_replay`` rebuilds the requests of stored ``alerts`` and legacy ``notifications`` rows of a WIB date
range (default: the last 7 days), runs them through ``replay.simulate`` and prints per day the pushes by
priority, digests, aggregated, held, expired and suppressed rows by reason, next to the legacy messages that
were actually sent, plus the busiest clock hour of orchestrated P1. Read only. ``notify_samples`` prints the
newest stored shadow texts of one kind.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from app.core.clock import SystemClock
from app.core.config import DatabaseSettings, NotifierSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.core.timefmt import WIB
from app.models import Alert, Notification
from app.notifier.messages import NotificationKind
from app.orchestrator.replay import (
    ReplayResult,
    events_from_alert_rows,
    events_from_notification_rows,
    simulate,
)
from app.orchestrator.samples import shadow_texts
from app.orchestrator.state import OrchestratorConfig

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

REPLAY_DAYS = 7
_ALERT_COLUMNS = (
    Alert.id,
    Alert.kind,
    Alert.asset,
    Alert.direction,
    Alert.severity,
    Alert.timeframe,
    Alert.candle_open_time,
    Alert.status,
    Alert.suppression_reason,
    Alert.decided_at,
    Alert.created_at,
    Alert.metrics,
    Alert.confirmation,
)
_ROW_COLUMNS = ("requests", "push_P0", "push_P1", "push_P2", "push_P3", "push_reply", "digest", "p1_catchup")
_ROW_COLUMNS_TAIL = ("held", "aggregated", "expired", "suppressed")


def replay_window(
    *, start: date | None, end: date | None, today: date, days: int
) -> tuple[datetime, datetime]:
    """[start 00:00 WIB, end + 1 day 00:00 WIB); by default the ``days`` WIB days ending today."""
    last = end or today
    first = start or last - timedelta(days=days - 1)
    if first > last:
        raise ValueError("--from is after --to")
    return datetime.combine(first, time(), WIB), datetime.combine(last + timedelta(days=1), time(), WIB)


async def load_replay_rows(
    session: AsyncSession, *, since: datetime, until: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(alerts rows, notifications rows) requested in [since, until)."""
    decided = func.coalesce(Alert.decided_at, Alert.created_at)
    alerts = (
        await session.execute(select(*_ALERT_COLUMNS).where(decided >= since, decided < until))
    ).mappings()
    notes = (
        await session.execute(
            select(
                Notification.outbox_event_id,
                Notification.kind,
                Notification.severity,
                Notification.requested_at,
                Notification.status,
            ).where(Notification.requested_at >= since, Notification.requested_at < until)
        )
    ).mappings()
    return [dict(row) for row in alerts], [dict(row) for row in notes]


def legacy_sent_per_day(rows: Sequence[Mapping[str, Any]]) -> dict[date, int]:
    """Messages the pre-M4 path actually sent, per WIB day."""
    sent: dict[date, int] = {}
    for row in rows:
        if row.get("status") == "sent":
            day = row["requested_at"].astimezone(WIB).date()
            sent[day] = sent.get(day, 0) + 1
    return sent


def format_replay(result: ReplayResult, legacy_sent: Mapping[date, int]) -> list[str]:
    """Plain-text table: one line per WIB day, then the suppression reasons and the busiest P1 hour."""
    head = ["day", *_ROW_COLUMNS, *_ROW_COLUMNS_TAIL, "legacy_sent"]
    lines = [" ".join(f"{name:>10}" for name in head)]
    for day in sorted(set(result.per_day) | set(legacy_sent)):
        counts = result.per_day.get(day, {})
        values = [counts.get(name, 0) for name in (*_ROW_COLUMNS, *_ROW_COLUMNS_TAIL)]
        lines.append(" ".join(f"{v:>10}" for v in (day.isoformat(), *values, legacy_sent.get(day, 0))))
    for day in sorted(result.per_day):
        reasons = {
            key.removeprefix("suppressed_"): value
            for key, value in sorted(result.per_day[day].items())
            if key.startswith("suppressed_") and value
        }
        if reasons:
            lines.append(
                f"{day.isoformat()} suppressed: " + ", ".join(f"{k} {v}" for k, v in reasons.items())
            )
    lines.append(f"max orchestrated P1 per clock hour: {result.max_p1_per_hour}")
    return lines


def replay_json(result: ReplayResult, legacy_sent: Mapping[date, int]) -> dict[str, Any]:
    return {
        "per_day": {day.isoformat(): dict(counts) for day, counts in sorted(result.per_day.items())},
        "legacy_sent": {day.isoformat(): n for day, n in sorted(legacy_sent.items())},
        "max_p1_per_hour": result.max_p1_per_hour,
    }


def parse_holdings(text: str | None) -> frozenset[str]:
    return frozenset(part.strip().upper() for part in (text or "").split(",") if part.strip())


async def replay(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    config: OrchestratorConfig,
    holdings: frozenset[str],
) -> tuple[ReplayResult, dict[date, int]]:
    alerts, notes = await load_replay_rows(session, since=since, until=until)
    events = [*events_from_alert_rows(alerts), *events_from_notification_rows(notes)]
    return simulate(events, config=config, holdings=holdings), legacy_sent_per_day(notes)


Printer = Callable[[str], None]


async def _with_sessions(work: Callable[[async_sessionmaker[AsyncSession]], Awaitable[int]]) -> int:
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        return await work(create_session_factory(engine))
    finally:
        await engine.dispose()


async def notify_replay(
    days: int = REPLAY_DAYS,
    *,
    start: date | None = None,
    end: date | None = None,
    holdings: str | None = None,
    as_json: bool = False,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    now: datetime | None = None,
    out: Printer = print,
) -> int:
    """``notify-replay``: exit code 0; prints the table (or JSON)."""
    moment = now or SystemClock().now()
    since, until = replay_window(start=start, end=end, today=moment.astimezone(WIB).date(), days=days)
    config = OrchestratorConfig.from_settings(load_settings(NotifierSettings))

    async def work(factory: async_sessionmaker[AsyncSession]) -> int:
        async with factory() as session:
            result, legacy = await replay(
                session, since=since, until=until, config=config, holdings=parse_holdings(holdings)
            )
        if as_json:
            out(json.dumps(replay_json(result, legacy), indent=2, sort_keys=True))
        else:
            for line in format_replay(result, legacy):
                out(line)
        return 0

    return await (work(sessions) if sessions is not None else _with_sessions(work))


async def notify_samples(
    kind: str,
    n: int = 10,
    *,
    days: int | None = None,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    now: datetime | None = None,
    out: Printer = print,
) -> int:
    """``notify-samples``: the newest ``n`` stored shadow texts of ``kind``; exit 1 for an unknown kind."""
    try:
        wanted = NotificationKind(kind)
    except ValueError:
        out(f"unknown kind {kind!r}")
        return 1
    moment = now or SystemClock().now()
    window = days if days is not None else load_settings(NotifierSettings).samples_days

    async def work(factory: async_sessionmaker[AsyncSession]) -> int:
        async with factory() as session:
            samples = await shadow_texts(session, kind=wanted, now=moment, days=window, limit=n)
        if not samples:
            out(f"no shadow sample of {wanted.value} in the last {window} days")
        for sample in samples:
            out(f"--- {sample['kind']} · {sample['requested_at']}")
            out(str(sample["text"]))
        return 0

    return await (work(sessions) if sessions is not None else _with_sessions(work))

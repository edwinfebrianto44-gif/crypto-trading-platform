"""Service ``paper``: runs the 30-day paper trading validation (docs/paper-trading). Virtual money only.

Every ``interval_s`` it calls the engine (start at T0, decisions, fills, hourly marks, closing) and sends:

- incidents, the start and the close at once;
- trade messages of the strategy account from the database, outside the quiet hours (23:00-06:00 WIB),
  so a message held back at night, or lost to a crash, is sent later exactly once;
- the daily check at 06:30 WIB (an incident when it fails), the daily report at 07:05 WIB and the weekly
  report on Sunday 19:00 WIB.

At 06:45 WIB it also stores the S7 shadow observations (risk snapshot; alert quality on run days 8-14).

Message IDs are derived from what they describe, so a repeat after a restart is delivered once.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

import structlog
from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.core.lifecycle import Service, ServiceContext
from app.core.timefmt import WIB
from app.models import BotState, PaperAccount, PaperDecision, PaperFill
from app.notifier.messages import (
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Severity,
    request_notification,
)
from app.paper import store
from app.paper.config import UTAMA
from app.paper.engine import INITIAL, PaperEngine, trade_data

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import PaperSettings
    from app.models import PaperRun

log = structlog.get_logger(__name__)

LOOP = "paper_engine"
PRODUCER = "paper"
NAMESPACE = uuid.UUID("0b8c4f7e-2a51-4f1e-9a3d-6c2f5b7e9d10")
RETRYABLE = (SQLAlchemyError, RedisError, OSError)
KINDS = {
    "started": NotificationKind.PAPER_STARTED,
    "trade": NotificationKind.PAPER_TRADE,
    "incident": NotificationKind.PAPER_INCIDENT,
    "closed": NotificationKind.PAPER_CLOSED,
}
EXPIRY = {
    NotificationKind.PAPER_TRADE: timedelta(hours=8),
    NotificationKind.PAPER_DAILY: timedelta(hours=12),
    NotificationKind.PAPER_WEEKLY: timedelta(hours=24),
}


def clock_time(text: str) -> time:
    hours, minutes = text.split(":")
    return time(int(hours), int(minutes))


def in_quiet_hours(local: datetime, start: time, end: time) -> bool:
    now = local.timetz().replace(tzinfo=None)
    return (now >= start or now < end) if start > end else start <= now < end


def event_id(key: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, key)


async def _state(session: AsyncSession, key: str) -> dict[str, Any] | None:
    row = await session.get(BotState, key)
    return None if row is None else dict(row.value)


async def _set_state(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
    stmt = insert(BotState).values(key=key, value=value)
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value, "updated_at": func.now()})
    )


class PaperService(Service):
    name = "paper"

    def __init__(self, settings: PaperSettings) -> None:
        self._settings = settings
        self._quiet = (clock_time(settings.quiet_start), clock_time(settings.quiet_end))

    async def run(self, ctx: ServiceContext) -> None:
        engine = PaperEngine(ctx.session_factory, ctx.clock, beat=lambda: ctx.watchdog.beat(LOOP))
        ctx.watchdog.register(LOOP, max(600.0, 4 * self._settings.interval_s))
        log.info("paper service ready", code_sha256=engine.code_sha256)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(LOOP)
                try:
                    await self._tick(ctx, engine)
                except RETRYABLE as exc:
                    log.warning("paper step failed; retrying", error=f"{type(exc).__name__}: {exc}"[:300])
                except Exception:
                    # A bug in one step must not stop the run; the next step retries.
                    log.exception("paper step error")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=self._settings.interval_s)
        finally:
            ctx.watchdog.unregister(LOOP)

    async def _tick(self, ctx: ServiceContext, engine: PaperEngine) -> None:
        for notice in await engine.step():
            if notice.kind == "trade":
                continue  # sent from the database below, outside the quiet hours
            kind = KINDS.get(notice.kind)
            if kind is not None:
                severity = Severity.WARNING if notice.kind == "incident" else Severity.INFO
                await self._publish(ctx, kind, f"{notice.kind}:{notice.key}", notice.data, severity=severity)
        now = ctx.clock.now()
        async with ctx.session_factory() as session:
            run = await store.latest_run(session)
        if run is None or run.status not in ("running", "closed"):
            return
        local = now.astimezone(WIB)
        if not in_quiet_hours(local, *self._quiet):
            await self._trades(ctx, run)
        if run.status != "running":
            return
        await self._daily_check(ctx, run, now, local)
        await self._observe(ctx, run, local)
        await self._report(ctx, run, now, local, weekly=False)
        if local.weekday() == self._settings.weekly_report_weekday:
            await self._report(ctx, run, now, local, weekly=True)

    async def _publish(
        self,
        ctx: ServiceContext,
        kind: NotificationKind,
        key: str,
        data: dict[str, Any],
        *,
        severity: Severity = Severity.INFO,
    ) -> None:
        category = (
            NotificationCategory.SYSTEM
            if kind is NotificationKind.PAPER_INCIDENT
            else NotificationCategory.ANALYSIS
        )
        expiry = EXPIRY.get(kind, timedelta(hours=12))
        request = NotificationRequest(
            kind=kind,
            severity=severity,
            data=data,
            category=category,
            expires_at=ctx.clock.now() + expiry,
        )
        await request_notification(
            ctx.publisher, ctx.clock, producer=PRODUCER, request=request, event_id=event_id(f"paper:{key}")
        )

    async def _trades(self, ctx: ServiceContext, run: PaperRun) -> None:
        """Trade messages of the strategy account after the stored cursor, oldest first."""
        key = f"paper:trade_cursor:{run.id}"
        async with ctx.session_factory() as session:
            cursor = await _state(session, key)
            rows = await _new_trades(session, run.id, cursor)
        for row, decision, entry in rows:
            await self._publish(
                ctx, NotificationKind.PAPER_TRADE, f"trade:{decision.id}", trade_data(decision, row, entry)
            )
            async with ctx.session_factory() as session, session.begin():
                await _set_state(session, key, {"created_at": row.created_at.isoformat(), "id": str(row.id)})

    async def _daily_check(self, ctx: ServiceContext, run: PaperRun, now: datetime, local: datetime) -> None:
        if local.time() < clock_time(self._settings.daily_check_time):
            return
        key = f"paper:check:{run.id}:{local.date().isoformat()}"
        async with ctx.session_factory() as session:
            if await _state(session, key) is not None:
                return
        from app.paper.verify import daily_check

        async with ctx.session_factory() as session:
            result = await daily_check(session, run.id, now=now)
        summary = result.as_json()
        async with ctx.session_factory() as session, session.begin():
            await store.add_event(session, run.id, "daily_check", at=now, details=summary)
            await _set_state(session, key, {"ok": result.ok, "at": now.isoformat()})
        log.info("paper daily check", ok=result.ok, problems=len(result.problems))
        if not result.ok:
            data = {
                "reason": "daily_check_failed",
                "problems": result.problems[:20],
                "count": len(result.problems),
            }
            await self._publish(
                ctx,
                NotificationKind.PAPER_INCIDENT,
                f"check:{run.id}:{local.date()}",
                data,
                severity=Severity.WARNING,
            )

    async def _observe(self, ctx: ServiceContext, run: PaperRun, local: datetime) -> None:
        """S7 shadow observations at ``observe_time`` (06:45 WIB), with inputs closed by then: the risk
        snapshot every day, the market-alert quality on run days 8-14.

        A failure never stops the run or the daily report: a database, Redis or OS error is retried on the
        next step; any other error is logged and recorded in the day's state, so it is not repeated.
        """
        at = clock_time(self._settings.observe_time)
        if local.time() < at:
            return
        day = local.date()
        key = f"paper:observe:{run.id}:{day.isoformat()}"
        async with ctx.session_factory() as session:
            if await _state(session, key) is not None:
                return
        from app.paper import observations

        as_of = observations.as_of_for(day, at)
        if as_of < run.t0:
            return
        kinds = [observations.RISK]
        if observations.run_day(run.t0, as_of) in observations.ALERT_QUALITY_DAYS:
            kinds.append(observations.ALERT_QUALITY)
        result: dict[str, Any] = {"at": ctx.clock.now().isoformat(), "as_of": as_of.isoformat()}
        for kind in kinds:
            try:
                result[kind] = await observations.observe(ctx.session_factory, run, kind, as_of=as_of)
            except RETRYABLE as exc:
                log.warning(
                    "paper observation failed; retrying",
                    kind=kind,
                    error=f"{type(exc).__name__}: {exc}"[:300],
                )
                return
            except Exception as exc:
                log.exception("paper observation error", kind=kind)
                result[kind] = f"error: {type(exc).__name__}"
        async with ctx.session_factory() as session, session.begin():
            await _set_state(session, key, result)

    async def _report(
        self, ctx: ServiceContext, run: PaperRun, now: datetime, local: datetime, *, weekly: bool
    ) -> None:
        at = self._settings.weekly_report_time if weekly else self._settings.daily_report_time
        if local.time() < clock_time(at):
            return
        name = "weekly" if weekly else "daily"
        key = f"paper:{name}:{run.id}:{local.date().isoformat()}"
        async with ctx.session_factory() as session:
            if await _state(session, key) is not None:
                return
        from app.paper.report import daily_report, weekly_report

        async with ctx.session_factory() as session:
            data = await (weekly_report if weekly else daily_report)(session, run.id, now=now)
        kind = NotificationKind.PAPER_WEEKLY if weekly else NotificationKind.PAPER_DAILY
        await self._publish(ctx, kind, f"{name}:{run.id}:{local.date()}", data)
        async with ctx.session_factory() as session, session.begin():
            await _set_state(session, key, {"sent_at": now.isoformat()})


async def _new_trades(
    session: AsyncSession, run_id: uuid.UUID, cursor: dict[str, Any] | None
) -> list[tuple[PaperFill, PaperDecision, PaperFill | None]]:
    query = (
        select(PaperFill, PaperDecision)
        .join(PaperDecision, PaperDecision.id == PaperFill.decision_id)
        .join(PaperAccount, PaperAccount.id == PaperFill.account_id)
        .where(PaperFill.run_id == run_id, PaperAccount.code == UTAMA)
        .order_by(PaperFill.created_at, PaperFill.id)
    )
    if cursor is not None:
        after = datetime.fromisoformat(str(cursor["created_at"]))
        last = uuid.UUID(str(cursor["id"]))
        query = query.where(
            or_(PaperFill.created_at > after, and_(PaperFill.created_at == after, PaperFill.id > last))
        )
    found: list[tuple[PaperFill, PaperDecision, PaperFill | None]] = []
    for row, decision in (await session.execute(query)).all():
        if INITIAL in decision.reasons:
            continue  # listed in the start message
        entry = None
        if row.side == "sell":
            earlier = await store.fills(session, row.account_id, asset=row.asset, before=row.fill_time)
            entry = next((f for f in reversed(earlier) if f.side == "buy"), None)
        found.append((row, decision, entry))
    return found

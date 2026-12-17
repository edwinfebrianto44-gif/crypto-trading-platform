"""Release loop of the orchestrator's held queue (SPEC M4 §B.3, notifier loop ``notify_release``).

``Releaser.run_once`` takes the due ``queued`` rows (``deliver_after <= now``) under the orchestrator lock,
plans them with ``digest.plan_release`` (group merges, one ``p1_catchup`` when the budget frees, one silent
``digest`` per tick, expiry) and records each plan in the same transaction: a composite message is a new
``pending`` row with its members ``aggregated`` into it; a group leader becomes ``pending`` with the merged
data and its siblings are aggregated into it. The messages are sent afterwards through the shared token
bucket, in lane order P0 -> P1 -> P2. Rows released but not sent (crash, Telegram failure) keep status
``pending`` with ``deliver_after`` set and are sent by the next run, so each held row is delivered once.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Final

import structlog

from app.notifier.delivery import RENDER_ERRORS, telegram_options
from app.notifier.messages import NotificationKind, NotificationRequest, Priority
from app.notifier.templates import render
from app.orchestrator.digest import HeldItem, merge_member_data, plan_release
from app.orchestrator.policy import policy_for
from app.repositories.notifications import (
    OutgoingRow,
    due_held,
    insert_composite,
    lock_orchestrator,
    mark_expired,
    mark_members,
    mark_unsent,
    release_leader,
    released_unsent,
    sent_p1_last_hour,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.notifier.delivery import Transport
    from app.orchestrator.digest import ReleasePlan
    from app.orchestrator.state import OrchestratorConfig
    from app.repositories.notifications import HeldRow

log = structlog.get_logger(__name__)

RELEASE_PRODUCER: Final = "orchestrator"
# Outbox event IDs of composite rows: uuid5 over the kind and the sorted member IDs.
RELEASE_NAMESPACE: Final = uuid.UUID("6f0c2f8e-3a52-5d0b-9a43-2d4f1c7be0a1")


class Releaser:
    def __init__(self, *, transport: Transport, config: OrchestratorConfig) -> None:
        self._transport = transport
        self._config = config

    async def run_once(self) -> int:
        """Release what is due now; returns the number of messages sent."""
        clock = self._transport.clock
        now = clock.now()
        async with self._transport.sessions() as session, session.begin():
            await lock_orchestrator(session)
            outgoing = await released_unsent(session)
            held = await due_held(session, now=now)
            if held:
                sent_p1 = await sent_p1_last_hour(session, now=now)
                items = [item for item in map(_held_item, held) if item is not None]
                plans = plan_release(items, now=now, sent_p1_last_hour=sent_p1, config=self._config)
                kinds = {row.id: row.kind for row in held}
                for plan in plans:
                    await mark_expired(session, plan.expired, error="expired in the queue")
                    if plan.members:
                        row = await self._record(session, plan, kinds, now)
                        if row is not None:
                            outgoing.append(row)
        sent = 0
        for row in outgoing:
            if row.expires_at is not None and clock.now() > row.expires_at:
                await self._transport.finish(row.id, status="expired", error="not delivered before expiry")
                continue
            options = telegram_options(
                reply_to_message_id=row.reply_to_message_id, silent=row.silent, buttons=row.buttons
            )
            result = await self._transport.send(row.id, row.text, options, kind=row.kind, members=True)
            sent += result == "sent"
        if outgoing:
            log.info("held notifications released", messages=len(outgoing), sent=sent)
        return sent

    async def _record(
        self, session: AsyncSession, plan: ReleasePlan, kinds: dict[uuid.UUID, str], now: datetime
    ) -> OutgoingRow | None:
        policy = policy_for(plan.kind)
        try:
            text = render(
                NotificationRequest(kind=plan.kind, data=plan.data, silent=plan.silent), produced_at=now
            )
        except RENDER_ERRORS as exc:
            log.error("cannot render released notification", kind=plan.kind.value, error=repr(exc)[:300])
            for member in plan.members:
                await mark_unsent(session, member, status="failed", error=f"cannot render: {exc!r}")
            return None
        lifetime = policy.expiry_for(plan.priority)
        expires_at = None if lifetime is None else now + lifetime
        if plan.composite:
            members = sorted(str(member) for member in plan.members)
            event_id = uuid.uuid5(RELEASE_NAMESPACE, f"{plan.kind.value}:{','.join(members)}")
            row_id = await insert_composite(
                session,
                outbox_event_id=event_id,
                kind=plan.kind,
                priority=plan.priority,
                chat_id=self._transport.chat_id,
                text=text,
                data=plan.data,
                silent=plan.silent,
                template=policy.template,
                template_version=1,
                now=now,
                producer=RELEASE_PRODUCER,
            )
            await mark_members(session, plan.members, into=row_id)
        else:
            leader = plan.leader
            if leader is None:
                return None
            await release_leader(session, leader, text=text, data=plan.data)
            await mark_members(session, plan.members[1:], into=leader)
            row_id, expires_at = leader, None
        return OutgoingRow(
            id=row_id,
            kind=kinds.get(row_id, plan.kind.value),
            text=text,
            silent=plan.silent,
            buttons=[],
            reply_to_message_id=None,
            expires_at=expires_at,
            attempts=0,
        )


def _held_item(row: HeldRow) -> HeldItem | None:
    try:
        kind = NotificationKind(row.kind)
        priority = Priority(row.priority) if row.priority is not None else None
    except ValueError:
        priority = None
    if priority is None:
        log.warning("queued notification without a valid kind or priority", id=str(row.id), kind=row.kind)
        return None
    data: dict[str, Any] = merge_member_data([row.data, *row.member_data])
    return HeldItem(
        id=row.id,
        kind=kind,
        priority=priority,
        reason=row.reason or "",
        requested_at=row.requested_at,
        expires_at=row.expires_at,
        group_key=row.group_key,
        level_rank=row.level_rank,
        data=data,
    )

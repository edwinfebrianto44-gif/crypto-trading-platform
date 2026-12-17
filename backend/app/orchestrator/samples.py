"""``/contoh [jenis]``: stored samples of the new message kinds (SPEC M4 §B.3, kind ``reply_samples``).

New kinds are shadow until listed in ``NOTIFY_PUSH_KINDS``: the notifier renders and stores them with status
``suppressed`` and reason ``shadow``, so they can be reviewed here before any of them is pushed. Read only.

- without an alias: shadow rows per new kind over the last ``days`` and the newest of them (kind and time);
- with an alias (``risiko``, ``peluang``, ``berita``, ``laporan``, ``digest``, ``pasar``): also the newest
  stored text of the alias' kinds (any status, so a kind keeps its sample after its push is enabled).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import func, select

from app.models import Notification
from app.notifier.contracts import SamplesReplyData
from app.notifier.messages import NotificationKind
from app.orchestrator.policy import POLICIES

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

SHADOW_REASON: Final = "shadow"
# Kept in line with ``analysis_templates.SAMPLE_ALIASES`` (unit test).
ALIAS_KINDS: Final[Mapping[str, tuple[NotificationKind, ...]]] = {
    "risiko": (NotificationKind.RISK_LEVEL_CHANGED, NotificationKind.RISK_REMINDER),
    "peluang": (NotificationKind.OPPORTUNITY_REPORT,),
    "berita": (NotificationKind.NEWS_CRITICAL, NotificationKind.NEWS_IMPORTANT),
    "laporan": (NotificationKind.REPORT_PORTFOLIO_DAILY,),
    "digest": (NotificationKind.DIGEST, NotificationKind.P1_CATCHUP),
    "pasar": (NotificationKind.MARKET_MOVE,),
}
# Kinds that can be shadow: the new kinds except command replies (never shadow).
SAMPLE_KINDS: Final = tuple(
    kind for kind, policy in POLICIES.items() if not policy.legacy and policy.category != "reply"
)


def normalize_alias(alias: str | None) -> str | None:
    """``" Risiko "`` -> ``"risiko"``; empty -> None. Unknown aliases are kept (the reply names them)."""
    if alias is None:
        return None
    name = alias.strip().split(maxsplit=1)[0].lower() if alias.strip() else ""
    return name[:30] or None


def _sample(row: Any) -> dict[str, Any]:
    return {"kind": row.kind, "requested_at": row.requested_at.isoformat(), "text": row.text}


async def samples_view(
    session: AsyncSession, *, alias: str | None, now: datetime, days: int
) -> SamplesReplyData:
    """Data of the ``/contoh`` reply (``SamplesReplyData``)."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if days < 1:
        raise ValueError("days must be at least 1")
    since = now - timedelta(days=days)
    window = (Notification.requested_at > since, Notification.requested_at <= now)
    shadow = (Notification.status == "suppressed", Notification.suppressed_reason == SHADOW_REASON)
    kinds = [kind.value for kind in SAMPLE_KINDS]
    rows = await session.execute(
        select(Notification.kind, func.count())
        .where(*window, *shadow, Notification.kind.in_(kinds))
        .group_by(Notification.kind)
    )
    counts = {str(kind): int(count) for kind, count in rows.all()}
    name = normalize_alias(alias)
    columns = (Notification.kind, Notification.requested_at, Notification.text)
    if name is None:
        newest = (
            await session.execute(
                select(*columns)
                .where(*window, *shadow, Notification.kind.in_(kinds))
                .order_by(Notification.requested_at.desc())
                .limit(1)
            )
        ).first()
        return SamplesReplyData(
            days=days, counts=counts, alias=None, sample=None if newest is None else _sample(newest)
        )
    wanted = ALIAS_KINDS.get(name)
    sample = None
    if wanted is not None:
        newest = (
            await session.execute(
                select(*columns)
                .where(*window, Notification.kind.in_([k.value for k in wanted]), Notification.text != "")
                .order_by(Notification.requested_at.desc())
                .limit(1)
            )
        ).first()
        sample = None if newest is None else _sample(newest)
    return SamplesReplyData(days=days, counts=counts, alias=name, sample=sample)


async def shadow_texts(
    session: AsyncSession, *, kind: NotificationKind, now: datetime, days: int, limit: int
) -> list[dict[str, Any]]:
    """Newest stored texts of ``kind`` (shadow rows first by time), for ``notify-samples``."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    rows = await session.execute(
        select(Notification.kind, Notification.requested_at, Notification.text, Notification.status)
        .where(
            Notification.kind == kind.value,
            Notification.requested_at > now - timedelta(days=days),
            Notification.requested_at <= now,
            Notification.status == "suppressed",
            Notification.suppressed_reason == SHADOW_REASON,
        )
        .order_by(Notification.requested_at.desc())
        .limit(limit)
    )
    return [_sample(row) for row in rows.all()]

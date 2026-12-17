"""Alert engine: runs the detectors on each closed candle, confirms candidates, and applies the gate.

Flow per ``md.kline.closed`` event (one market and timeframe):
1. For a fresh 5m/15m/1h candle, run both detectors and store each hit as a ``PENDING`` alert. Candles stored
   by the ingestor's gap repair (``repaired``, R14) are handled the same way; the stale rule applies to both.
2. For every pending alert of that market, check whether its confirming candle is now stored. If so,
   decide: ``SUPPRESSED`` (not confirmed, same move already pushed, cooldown, budget), ``SHADOW`` or ``SENT``.

Confirmation reads candles from the database rather than relying on event order, because the base candle
and the higher-timeframe candle that closes at the same moment can arrive in either order.

``publish_decided`` puts decided alerts on ``alerts.outbox`` and is retried until it succeeds; the notifier
deduplicates on the event ID. What it publishes depends on ``ALERT_ORCHESTRATOR_MODE`` (M4b):
- ``off``: market-wide moves hit several pairs on the same candle, so sent alerts of the same kind, timeframe
  and candle are published as one message once the key's oldest unpublished member has settled for
  ``SETTLE_S`` (R1). The message's event ID is derived from its member set and recorded on the members in the
  transaction that selects them (R11): a retry with the same set is a duplicate, a larger set is a new message
  (a member can repeat, never vanish). The hourly push budget counts messages.
- ``shadow``: the same messages, plus one ``market_move`` request with ``shadow=true`` per confirmed alert, so
  the orchestrator path is recorded for comparison without changing what is sent.
- ``on``: only ``market_move`` requests; the gate leaves cooldown, covering push and budget to the
  orchestrator and keeps confirmation, the cross-check downgrade and the shadow floor.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

import structlog

from app.analysis.detectors import (
    BASE_TIMEFRAMES,
    MIN_RETURNS,
    Bar,
    confirming_candle,
    detect_price_movement,
    detect_volume_anomaly,
    log_volume_z,
    return_z,
)
from app.analysis.gate import (
    GATE_VERSION,
    SEVERITY_RANK,
    Confirmation,
    GateDecision,
    apply_cross_check,
    confirm_price,
    confirm_volume_by_persistence,
    confirm_volume_by_price,
    decide,
)
from app.core.events import EventEnvelope, EventTypes, Streams
from app.market.timeframes import Timeframe
from app.notifier.messages import (
    ORCHESTRATOR_SCHEMA_VERSION,
    NotificationKind,
    NotificationRequest,
    Priority,
    Severity,
)
from app.repositories.alerts import (
    assign_event_id,
    bar_at,
    covering_push,
    decide_alert,
    expire_pending,
    insert_pending_alert,
    last_push,
    mark_published,
    pending_alerts,
    price_checks_near,
    recent_bars,
    sent_groups_since,
    sent_message_count,
    unpublished_confirmed,
    unpublished_groups,
    volume_baseline,
)
from app.repositories.market import dt_to_ms, ms_to_dt

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock
    from app.core.config import AnalysisSettings
    from app.models import Alert
    from app.repositories.market import MarketRef

log = structlog.get_logger(__name__)

HISTORY_BARS = MIN_RETURNS + 100
# Candles of all pairs close together and are evaluated within seconds; wait this long before publishing so
# that alerts of the same candle share one message.
SETTLE_S = 15.0
BUDGET_WINDOW = timedelta(hours=1)
# market_move requests are published for alerts decided within this window (the P2 expiry of the kind);
# older ones would only expire in the orchestrator, and a mode switch does not replay history.
MOVE_PUBLISH_WINDOW = timedelta(hours=2)
ALERT_GROUP_NAMESPACE: Final = uuid.UUID("56708c74-dfcd-4241-9fd1-427f9431d96c")
NOTIFICATION_KIND = {
    "price_movement": NotificationKind.PRICE_MOVEMENT,
    "volume_anomaly": NotificationKind.VOLUME_ANOMALY,
}
NOTIFICATION_SEVERITY = {
    "MODERATE": Severity.WARNING,
    "HIGH": Severity.CRITICAL,
    "EXTREME": Severity.CRITICAL,
}
_HOLDING_ASSET = re.compile(r"[A-Z0-9]{2,15}")


@dataclass(slots=True)
class AlertEngine:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock
    settings: AnalysisSettings
    exchange: str = "binance"

    async def on_candle(
        self, market: MarketRef, timeframe: Timeframe, open_time_ms: int, *, repaired: bool = False
    ) -> None:
        """``repaired``: the candle was stored by the ingestor's gap repair instead of the live stream."""
        now_ms = int(self.clock.time() * 1000)
        close_ms = open_time_ms + timeframe.duration_ms
        if timeframe in BASE_TIMEFRAMES and now_ms - close_ms <= self.settings.stale_after_s * 1000:
            await self._detect(market, timeframe, open_time_ms, repaired=repaired)
        await self.confirm_pending(market.market_id)

    # --- detection --------------------------------------------------------------------------------------

    async def _detect(
        self, market: MarketRef, timeframe: Timeframe, open_time_ms: int, *, repaired: bool = False
    ) -> None:
        async with self.sessions() as session, session.begin():
            bars = await recent_bars(
                session, market.market_id, timeframe, until_ms=open_time_ms, count=HISTORY_BARS
            )
            if not bars or bars[-1].open_time != open_time_ms:
                return
            common = {
                "market_id": market.market_id,
                "asset": market.asset,
                "timeframe": timeframe.value,
                "candle_open_time": ms_to_dt(open_time_ms),
            }
            context: dict[str, Any] = {"pair": _pair(market), "exchange": self.exchange}
            if repaired:
                context["repaired"] = True
            stats = return_z(bars, timeframe)
            price = detect_price_movement(bars, timeframe)
            if price is not None:
                confirm_tf, confirm_open = confirming_candle(timeframe, open_time_ms)
                await insert_pending_alert(
                    session,
                    kind=price.kind,
                    direction=price.direction,
                    severity=price.severity,
                    metrics={**price.metrics, **context},
                    confirm_by=ms_to_dt(confirm_open + confirm_tf.duration_ms),
                    **common,
                )
            baseline = await volume_baseline(session, market.market_id, timeframe, at_ms=open_time_ms)
            volume = detect_volume_anomaly(
                bars[-1],
                baseline,
                price_z=stats["z"] if stats else None,
                move_pct=stats["move_pct"] if stats else None,
            )
            if volume is not None:
                await insert_pending_alert(
                    session,
                    kind=volume.kind,
                    direction=volume.direction,
                    severity=volume.severity,
                    metrics={**volume.metrics, **context},
                    confirm_by=ms_to_dt(open_time_ms + 2 * timeframe.duration_ms),
                    **common,
                )
            for hit in (price, volume):
                if hit is not None:
                    log.info(
                        "alert candidate",
                        kind=hit.kind,
                        symbol=market.exchange_symbol,
                        timeframe=timeframe.value,
                        severity=hit.severity,
                        direction=hit.direction,
                        repaired=repaired,
                    )

    # --- confirmation and gate --------------------------------------------------------------------------

    async def confirm_pending(self, market_id: int) -> None:
        async with self.sessions() as session, session.begin():
            for alert in await pending_alerts(session, market_id):
                confirmation = await self._evaluate(session, alert)
                if confirmation is not None:
                    await self._decide(session, alert, confirmation)

    async def _evaluate(self, session: AsyncSession, alert: Alert) -> Confirmation | None:
        """The confirmation outcome, or None while the candle it depends on has not been stored yet."""
        timeframe = Timeframe(alert.timeframe)
        open_time = dt_to_ms(alert.candle_open_time)
        metrics = alert.metrics
        if alert.kind == "price_movement":
            confirm_tf, confirm_open = confirming_candle(timeframe, open_time)
            bar = await bar_at(session, alert.market_id, confirm_tf, confirm_open)
            if bar is None:
                return None
            return confirm_price(
                alert.direction, float(metrics["prev_close"]), float(metrics["close"]), bar, confirm_tf.value
            )
        by_price = confirm_volume_by_price(metrics.get("price_z"))
        if by_price is not None:
            return by_price
        following: Bar | None = await bar_at(
            session, alert.market_id, timeframe, open_time + timeframe.duration_ms
        )
        if following is None:
            return None
        baseline = await volume_baseline(session, alert.market_id, timeframe, at_ms=following.open_time)
        stats = log_volume_z(following.volume, baseline)
        return confirm_volume_by_persistence(stats["z"] if stats else None)

    async def _decide(self, session: AsyncSession, alert: Alert, confirmation: Confirmation) -> None:
        now = self.clock.now()
        details: dict[str, Any] = {**confirmation.details, "gate_version": GATE_VERSION}
        reason: str | None
        severity = alert.severity
        if not confirmation.confirmed:
            status, reason = "SUPPRESSED", "not confirmed"
        else:
            start = alert.candle_open_time
            end = start + timedelta(milliseconds=Timeframe(alert.timeframe).duration_ms)
            # R7: the cross-check around the candle close, not at decision time (up to an hour later).
            checks = await price_checks_near(session, alert.market_id, at=end)
            severity, details["cross_check"] = apply_cross_check(severity, checks)
            gate = await self._gate(session, alert, severity, now=now, start=start, end=end)
            status, reason = gate.status, gate.reason
            if gate.escalated_from is not None:
                details["escalated_from"] = gate.escalated_from
        await decide_alert(
            session,
            alert.id,
            status=status,
            severity=severity,
            reason=reason,
            confirmation=details,
            decided_at=now,
        )
        log.info(
            "alert decided",
            kind=alert.kind,
            asset=alert.asset,
            timeframe=alert.timeframe,
            severity=severity,
            status=status,
            reason=reason,
        )

    async def _gate(
        self,
        session: AsyncSession,
        alert: Alert,
        severity: str,
        *,
        now: datetime,
        start: datetime,
        end: datetime,
    ) -> GateDecision:
        if self.settings.orchestrator_mode == "on":
            # The orchestrator deduplicates, correlates (span rule included) and budgets market_move requests.
            return decide(
                severity,
                now=now,
                last=None,
                sent_last_hour=0,
                max_push_per_hour=self.settings.max_push_per_hour,
                shadow_mode=self.settings.shadow_mode,
            )
        last = await last_push(session, alert.asset, alert.kind)
        covered = await covering_push(
            session, asset=alert.asset, kind=alert.kind, direction=alert.direction, start=start, end=end
        )
        since = now - BUDGET_WINDOW
        groups = await sent_groups_since(session, since)
        # R1: joining a message that is still being assembled costs nothing; once a member of the key was
        # published, a later member is a message of its own and counts against the budget.
        joins_message = groups.get((alert.kind, alert.timeframe, alert.candle_open_time)) is False
        sent_last_hour = 0 if joins_message else await sent_message_count(session, since=since)
        return decide(
            severity,
            now=now,
            last=last,
            covered=covered,
            sent_last_hour=sent_last_hour,
            max_push_per_hour=self.settings.max_push_per_hour,
            shadow_mode=self.settings.shadow_mode,
        )

    # --- publishing -------------------------------------------------------------------------------------

    async def expire(self) -> int:
        async with self.sessions() as session, session.begin():
            return await expire_pending(session, now=self.clock.now(), grace_s=self.settings.confirm_grace_s)

    async def publish_decided(self, publisher: StreamPublisher, *, producer: str) -> int:
        """Put decided alerts on ``alerts.outbox`` as ``ALERT_ORCHESTRATOR_MODE`` says (module docstring).

        Returns the number of legacy messages published, or in mode ``on`` the number of ``market_move``
        requests.
        """
        mode = self.settings.orchestrator_mode
        if mode == "on":
            return await self._publish_moves(publisher, producer=producer, statuses=("SENT", "SHADOW"))
        published = await self._publish_groups(publisher, producer=producer, with_moves=mode == "shadow")
        if mode == "shadow":
            await self._publish_moves(publisher, producer=producer, statuses=("SHADOW",))
        return published

    async def _publish_groups(self, publisher: StreamPublisher, *, producer: str, with_moves: bool) -> int:
        """Legacy messages: one per (kind, timeframe, candle) once settled; with ``with_moves`` each member's
        shadow ``market_move`` request goes out with it and shares its ``published_at``."""
        settled = self.clock.now() - timedelta(seconds=SETTLE_S)
        planned: list[tuple[uuid.UUID, list[Alert]]] = []
        async with self.sessions() as session, session.begin():
            groups = await unpublished_groups(session, settled_before=settled)
            for (kind, timeframe, candle), members in groups.items():
                event_id = group_event_id(kind, timeframe, candle, (a.id for a in members))
                await assign_event_id(session, [a.id for a in members], event_id)
                planned.append((event_id, members))
        for event_id, members in planned:
            leader = members[0]  # oldest decision: the same leader on every retry
            severity = max((a.severity for a in members), key=SEVERITY_RANK.__getitem__)
            request = NotificationRequest(
                kind=NOTIFICATION_KIND[leader.kind],
                severity=NOTIFICATION_SEVERITY[severity],
                data=notification_data(members),
            )
            # produced_at is the decision time, so a message stuck behind an outage expires in the notifier
            # instead of arriving as stale news.
            envelope = EventEnvelope(
                event_id=event_id,
                type=EventTypes.NOTIFICATION_REQUESTED,
                produced_at=leader.decided_at or self.clock.now(),
                producer=producer,
                correlation_id=leader.id,
                payload=request.model_dump(mode="json"),
            )
            moves = (
                [self._move_envelope(a, producer=producer, shadow=True) for a in members]
                if with_moves
                else []
            )
            await publisher.publish(Streams.ALERTS_OUTBOX, envelope)
            for move in moves:
                if move is not None:
                    await publisher.publish(Streams.ALERTS_OUTBOX, move)
            async with self.sessions() as session, session.begin():
                await mark_published(session, [a.id for a in members], at=self.clock.now())
        return len(planned)

    async def _publish_moves(
        self, publisher: StreamPublisher, *, producer: str, statuses: tuple[str, ...]
    ) -> int:
        """``market_move`` requests of confirmed alerts not on the outbox yet; ``shadow=true`` except for a
        sent alert in mode ``on``. Marks each alert published with the request's event ID."""
        on = self.settings.orchestrator_mode == "on"
        since = self.clock.now() - MOVE_PUBLISH_WINDOW
        async with self.sessions() as session:
            alerts = await unpublished_confirmed(session, statuses=statuses, decided_since=since)
        for alert in alerts:
            envelope = self._move_envelope(
                alert, producer=producer, shadow=not (on and alert.status == "SENT")
            )
            if envelope is not None:
                await publisher.publish(Streams.ALERTS_OUTBOX, envelope)
            async with self.sessions() as session, session.begin():
                await mark_published(
                    session,
                    [alert.id],
                    at=self.clock.now(),
                    event_id=envelope.event_id if envelope is not None else None,
                )
        return len(alerts)

    def _move_envelope(self, alert: Alert, *, producer: str, shadow: bool) -> EventEnvelope | None:
        """The ``market_move`` request of one alert, or None (logged) when it cannot be built: a broken record
        must never hold back the legacy message it travels with."""
        try:
            request = market_move_request(alert, shadow=shadow)
        except (ValueError, KeyError) as exc:  # pydantic's ValidationError is a ValueError
            log.error(
                "market_move request not built", alert_id=str(alert.id), error=f"{type(exc).__name__}: {exc}"
            )
            return None
        return EventEnvelope(
            event_id=move_event_id(alert.id),
            type=EventTypes.NOTIFICATION_REQUESTED,
            schema_version=ORCHESTRATOR_SCHEMA_VERSION,
            produced_at=alert.decided_at or self.clock.now(),
            producer=producer,
            correlation_id=alert.id,
            payload=request.model_dump(mode="json"),
        )


def _pair(market: MarketRef) -> str:
    symbol = market.exchange_symbol
    quote = symbol[len(market.asset) :] if symbol.startswith(market.asset) else ""
    return f"{market.asset}/{quote}" if quote else symbol


def group_event_id(kind: str, timeframe: str, candle: datetime, member_ids: Iterable[uuid.UUID]) -> uuid.UUID:
    """Outbox event ID of a legacy group message (R11), from the key and the sorted member IDs."""
    members = ",".join(sorted(str(member) for member in member_ids))
    name = f"{kind}:{timeframe}:{candle.astimezone(UTC).isoformat()}:{members}"
    return uuid.uuid5(ALERT_GROUP_NAMESPACE, name)


def move_event_id(alert_id: uuid.UUID) -> uuid.UUID:
    """Outbox event ID of the ``market_move`` request of one alert (M4b): republishing is a duplicate."""
    return uuid.uuid5(ALERT_GROUP_NAMESPACE, f"market_move:{alert_id}")


def market_move_request(alert: Alert, *, shadow: bool) -> NotificationRequest:
    """One confirmed alert as a v2 ``market_move`` request (``MarketMoveData``; SPEC M4b).

    ``held`` stays False: the analysis service does not know the holdings, the orchestrator decides from
    ``holding_asset``. The legacy gate's ``escalated_from`` is left out of the member: on this path the
    orchestrator decides escalation against the last sent message of the group.
    """
    timeframe = Timeframe(alert.timeframe)
    start = alert.candle_open_time
    confirmation = {k: v for k, v in (alert.confirmation or {}).items() if k != "escalated_from"}
    member = {
        "alert_id": str(alert.id),
        "kind": alert.kind,
        "asset": alert.asset,
        "direction": alert.direction,
        "timeframe": timeframe.value,
        "candle_open_time": start.isoformat(),
        "severity": alert.severity,
        "metrics": alert.metrics,
        "confirmation": confirmation,
    }
    return NotificationRequest(
        kind=NotificationKind.MARKET_MOVE,
        severity=NOTIFICATION_SEVERITY[alert.severity],
        data={"asset": alert.asset, "direction": alert.direction, "held": False, "members": [member]},
        # Volume anomalies are evidence: P3 in the price move's group, merged into its message.
        priority=Priority.P3 if alert.kind == "volume_anomaly" else None,
        dedupe_key=f"alert:{alert.id}",
        group_key=f"move:{alert.asset}:{alert.direction}",
        span_start=start,
        span_end=start + timedelta(milliseconds=timeframe.duration_ms),
        level_rank=SEVERITY_RANK[alert.severity],
        holding_asset=alert.asset if _HOLDING_ASSET.fullmatch(alert.asset) else None,
        shadow=shadow,
    )


def notification_data(alerts: list[Alert]) -> dict[str, Any]:
    """Message data for alerts of one kind, timeframe and candle (strongest first)."""
    ordered = sorted(alerts, key=lambda a: (-SEVERITY_RANK[a.severity], a.asset))
    first = ordered[0]
    return {
        "timeframe": first.timeframe,
        "candle_open_time": first.candle_open_time.isoformat(),
        "severity": first.severity,
        "alerts": [
            {
                "alert_id": str(a.id),
                "asset": a.asset,
                "direction": a.direction,
                "severity": a.severity,
                "metrics": a.metrics,
                "confirmation": a.confirmation or {},
            }
            for a in ordered
        ],
    }

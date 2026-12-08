"""Alert engine: runs the detectors on each closed candle, confirms candidates, and applies the gate.

Flow per ``md.kline.closed`` event (one market and timeframe):
1. For a fresh 5m/15m/1h candle, run both detectors and store each hit as a ``PENDING`` alert.
2. For every pending alert of that market, check whether its confirming candle is now stored. If so,
   decide: ``SUPPRESSED`` (not confirmed, cooldown, budget), ``SHADOW`` or ``SENT``.

Confirmation reads candles from the database rather than relying on event order, because the base candle
and the higher-timeframe candle that closes at the same moment can arrive in either order.

A ``SENT`` decision fixes the outbox event ID in the same transaction. ``publish_decided`` puts the message
on ``alerts.outbox`` afterwards and is retried until it succeeds; the notifier deduplicates on the event ID.

Market-wide moves hit several pairs on the same candle. Sent alerts of the same kind, timeframe and candle
are published as one message once they have settled for ``SETTLE_S``; the hourly push budget counts
messages, so the second pair of a group never exhausts it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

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
    SEVERITY_RANK,
    Confirmation,
    apply_cross_check,
    confirm_price,
    confirm_volume_by_persistence,
    confirm_volume_by_price,
    decide,
)
from app.core.events import EventEnvelope, EventTypes, Streams
from app.market.crosscheck import MAX_CHECK_AGE_S
from app.market.timeframes import Timeframe
from app.notifier.messages import NotificationKind, NotificationRequest, Severity
from app.repositories.alerts import (
    bar_at,
    decide_alert,
    expire_pending,
    insert_pending_alert,
    last_push,
    mark_published,
    pending_alerts,
    recent_bars,
    sent_groups_since,
    unpublished_alerts,
    volume_baseline,
)
from app.repositories.market import dt_to_ms, latest_price_checks, ms_to_dt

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
NOTIFICATION_KIND = {
    "price_movement": NotificationKind.PRICE_MOVEMENT,
    "volume_anomaly": NotificationKind.VOLUME_ANOMALY,
}
NOTIFICATION_SEVERITY = {
    "MODERATE": Severity.WARNING,
    "HIGH": Severity.CRITICAL,
    "EXTREME": Severity.CRITICAL,
}


@dataclass(slots=True)
class AlertEngine:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock
    settings: AnalysisSettings
    exchange: str = "binance"

    async def on_candle(self, market: MarketRef, timeframe: Timeframe, open_time_ms: int) -> None:
        now_ms = int(self.clock.time() * 1000)
        close_ms = open_time_ms + timeframe.duration_ms
        if timeframe in BASE_TIMEFRAMES and now_ms - close_ms <= self.settings.stale_after_s * 1000:
            await self._detect(market, timeframe, open_time_ms)
        await self.confirm_pending(market.market_id)

    # --- detection --------------------------------------------------------------------------------------

    async def _detect(self, market: MarketRef, timeframe: Timeframe, open_time_ms: int) -> None:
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
            context = {"pair": _pair(market), "exchange": self.exchange}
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
        details: dict[str, Any] = dict(confirmation.details)
        event_id: uuid.UUID | None = None
        reason: str | None
        severity = alert.severity
        if not confirmation.confirmed:
            status, reason = "SUPPRESSED", "not confirmed"
        else:
            checks = await latest_price_checks(
                session,
                alert.market_id,
                since={source: now - timedelta(seconds=age) for source, age in MAX_CHECK_AGE_S.items()},
            )
            severity, details["cross_check"] = apply_cross_check(severity, checks)
            last = await last_push(session, alert.asset, alert.kind)
            messages = await sent_groups_since(session, now - timedelta(hours=1))
            joins_message = (alert.kind, alert.timeframe, alert.candle_open_time) in messages
            gate = decide(
                severity,
                now=now,
                last=last,
                sent_last_hour=0 if joins_message else len(messages),
                max_push_per_hour=self.settings.max_push_per_hour,
                shadow_mode=self.settings.shadow_mode,
            )
            status, reason = gate.status, gate.reason
            if gate.escalation and last is not None:
                details["escalated_from"] = last.severity
            if status == "SENT":
                event_id = uuid.uuid4()
        await decide_alert(
            session,
            alert.id,
            status=status,
            severity=severity,
            reason=reason,
            confirmation=details,
            decided_at=now,
            notification_event_id=event_id,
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

    # --- publishing -------------------------------------------------------------------------------------

    async def expire(self) -> int:
        async with self.sessions() as session, session.begin():
            return await expire_pending(session, now=self.clock.now(), grace_s=self.settings.confirm_grace_s)

    async def publish_decided(self, publisher: StreamPublisher, *, producer: str) -> int:
        """Publish settled sent alerts as one message per (kind, timeframe, candle); returns the count."""
        settled = self.clock.now() - timedelta(seconds=SETTLE_S)
        async with self.sessions() as session:
            alerts = await unpublished_alerts(session, decided_before=settled)
        groups: dict[tuple[str, str, Any], list[Alert]] = {}
        for alert in alerts:
            if alert.notification_event_id is not None and alert.decided_at is not None:
                groups.setdefault((alert.kind, alert.timeframe, alert.candle_open_time), []).append(alert)
        for members in groups.values():
            leader = members[0]  # oldest decision: the same leader, and event ID, on every retry
            if leader.notification_event_id is None or leader.decided_at is None:
                continue
            severity = max((a.severity for a in members), key=SEVERITY_RANK.__getitem__)
            request = NotificationRequest(
                kind=NOTIFICATION_KIND[leader.kind],
                severity=NOTIFICATION_SEVERITY[severity],
                data=notification_data(members),
            )
            # produced_at is the decision time, so a message stuck behind an outage expires in the notifier
            # instead of arriving as stale news.
            envelope = EventEnvelope(
                event_id=leader.notification_event_id,
                type=EventTypes.NOTIFICATION_REQUESTED,
                produced_at=leader.decided_at,
                producer=producer,
                correlation_id=leader.id,
                payload=request.model_dump(mode="json"),
            )
            await publisher.publish(Streams.ALERTS_OUTBOX, envelope)
            async with self.sessions() as session, session.begin():
                for alert in members:
                    await mark_published(session, alert.id, at=self.clock.now())
        return len(groups)


def _pair(market: MarketRef) -> str:
    symbol = market.exchange_symbol
    quote = symbol[len(market.asset) :] if symbol.startswith(market.asset) else ""
    return f"{market.asset}/{quote}" if quote else symbol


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

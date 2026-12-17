"""Opportunity scanner runtime in service ``analysis`` (M8, SPEC §B.7 "Scanner"); records, shadow reports.

``OpportunityRunner.on_signals(market, inserted_rows)`` gets the ``ta_signals`` rows ``TaRunner`` just
inserted. Each eligible ``ta20`` pattern row of a watched market (``app.opportunity.scanner.eligible``)
becomes one ``opportunities`` row: IDR plan prices (``scanner.plan``, entry reference = the primary IDR price,
IDX else BUSD, both fresh), costs, evidence and the grade from the newest out-of-sample ``signal_stats`` row
(``repositories.research.latest_stats``). Grade A/B also puts one ``opportunity_report`` request (P2) on the
outbox; its ``shadow`` field stays unset, so the orchestrator keeps it in shadow until the kind is listed in
``NOTIFY_PUSH_KINDS``. C/D rows are stored only.

Lifecycle (``on_candle`` per closed candle, ``lifecycle`` for every open row): on each close of the
opportunity's timeframe after the signal candle, ``invalidated`` when the close is below the invalidation,
else ``reached_level`` when the high reaches R1; ``expired`` once ``expires_at`` has passed. Candle prices are
converted to IDR with the factor stored at creation (``evidence.idr_factor``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import structlog

from app.market.timeframes import Timeframe
from app.notifier.messages import (
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Priority,
    request_notification,
)
from app.opportunity.grade import grade, stats_data
from app.opportunity.scanner import RULES_VERSION, SetupInput, eligible, plan
from app.portfolio.candle_rate import candle_usdt_idr
from app.portfolio.prices import Price, latest_prices
from app.repositories.market import dt_to_ms, ms_to_dt
from app.repositories.opportunities import (
    close_opportunity,
    insert_opportunity,
    live_net_returns,
    open_opportunities,
)
from app.repositories.research import latest_stats
from app.repositories.ta import load_frame
from app.research.outcomes import degraded
from app.ta.paper import AJAIB_ASSUMED

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.bus import StreamPublisher
    from app.core.clock import Clock
    from app.core.config import OpportunitySettings
    from app.models import Opportunity
    from app.opportunity.scanner import OpportunityPlan
    from app.repositories.market import MarketRef
    from app.ta.engine_core import TaSignal
    from app.ta.paper import CostModel

log = structlog.get_logger(__name__)

RULES_VERSION_NUMBER = 1  # opportunities.rules_version of scanner.RULES_VERSION (opportunity_rules_v1)
DETECTOR = "ta20"
PATTERN_PREFIX = "pattern."
REPORT_GRADES = frozenset({"A", "B"})
# Fixed namespace: the report of one opportunity always gets the same outbox event ID.
REPORT_NAMESPACE = uuid.UUID("0b8f3a5e-7c1d-4e92-a6b4-5d2c9e81f730")
_MAX_LIFECYCLE_CANDLES = 500


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _level(levels: Mapping[str, Any], key: str) -> float | None:
    level = levels.get(key)
    return _float(level.get("price")) if isinstance(level, Mapping) else None


def setup_input(market: MarketRef, row: TaSignal, *, idr_factor: Decimal) -> SetupInput | None:
    """The scanner input of one ``ta20`` pattern row, or None for any other row or missing prices."""
    context = row.context
    if not row.name.startswith(PATTERN_PREFIX) or context.get("detector") != DETECTOR:
        return None
    candle = context.get("candle")
    indicators = context.get("indicators")
    levels = context.get("levels")
    if not isinstance(candle, Mapping) or not isinstance(indicators, Mapping):
        return None
    levels = levels if isinstance(levels, Mapping) else {}
    close, low, atr = _float(candle.get("close")), _float(candle.get("low")), _float(indicators.get("atr14"))
    if close is None or low is None or atr is None:
        return None
    try:
        tf = Timeframe(row.timeframe)
    except ValueError:
        return None
    return SetupInput(
        market_id=market.market_id,
        asset=market.asset,
        timeframe=row.timeframe,
        signal_open_time_ms=row.open_time_ms,
        close_time_ms=row.open_time_ms + tf.duration_ms - 1,
        name=row.name,
        detector_version=row.detector_version,
        direction=row.direction,
        kind=str(context.get("kind") or ""),
        context=context,
        # The signal candle's low: the pattern's own candle; the scanner also bounds by the zone low.
        pattern_low=low,
        close=close,
        atr=atr,
        support=_level(levels, "support"),
        support2=_level(levels, "support2"),
        resistance=_level(levels, "resistance"),
        resistance2=_level(levels, "resistance2"),
        atr_1h=_float(levels.get("atr_1h")),
        idr_factor=idr_factor,
    )


def primary_price(prices: Mapping[str, Price], now: datetime) -> Price | None:
    """The entry reference: a fresh IDX price, else a fresh BUSD price."""
    for ref in ("IDX", "BUSD"):
        price = prices.get(ref)
        if price is not None and not price.stale(now):
            return price
    return None


def _price_refs(prices: Mapping[str, Price], now: datetime) -> list[dict[str, Any]]:
    return [
        {
            "ref": ref,
            "price_idr": str(prices[ref].price_idr),
            "age_s": round(prices[ref].age_s(now)),
            "stale": prices[ref].stale(now),
        }
        for ref in ("IDX", "BUSD")
        if ref in prices
    ]


def _idx_vs_busd_pct(prices: Mapping[str, Price]) -> float | None:
    idx, busd = prices.get("IDX"), prices.get("BUSD")
    if idx is None or busd is None or busd.price_idr <= 0:
        return None
    return round(float((idx.price_idr / busd.price_idr - 1) * 100), 4)


def _checks(context: Mapping[str, Any]) -> list[dict[str, Any]]:
    checks = context.get("checks")
    if not isinstance(checks, Mapping):
        return []
    items = []
    for code, check in checks.items():
        if not isinstance(check, Mapping):
            continue
        passed = check.get("passed")
        value = check.get("value")
        items.append(
            {
                "code": str(code),
                "passed": passed if isinstance(passed, bool) else None,
                "value": None if value is None else str(value),
                "text": "",
            }
        )
    return items


def _location(context: Mapping[str, Any]) -> str:
    levels = context.get("levels")
    support_atr = _float(levels.get("support_atr")) if isinstance(levels, Mapping) else None
    return "support" if support_atr is not None and support_atr <= 1.0 else "neutral"


def reference_levels(found: OpportunityPlan) -> list[dict[str, str]]:
    return [
        {"name": name, "price_idr": str(price)}
        for name, price in (("R1", found.r1), ("R2", found.r2))
        if price is not None
    ]


class OpportunityRunner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        settings: OpportunitySettings,
        *,
        publisher: StreamPublisher | None = None,
        producer: str = "analysis",
        costs: CostModel = AJAIB_ASSUMED,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._settings = settings
        self._publisher = publisher
        self._producer = producer
        self._costs = costs
        self._timeframes = frozenset(tf.value for tf in settings.timeframe_list)
        self._watched: frozenset[int] | None = None

    def set_markets(self, markets: Iterable[MarketRef]) -> None:
        """The watched markets (reload); before the first call every market counts as watched."""
        self._watched = frozenset(m.market_id for m in markets)

    async def signals_hook(self, market: MarketRef, inserted_rows: Sequence[TaSignal]) -> None:
        """``TaRunner.on_signals`` hook (that attribute expects ``Awaitable[None]``)."""
        await self.on_signals(market, inserted_rows)

    async def on_signals(self, market: MarketRef, inserted_rows: Sequence[TaSignal]) -> int:
        """Store the opportunities of ``inserted_rows``; returns the number of new rows."""
        if not self._settings.enabled or (
            self._watched is not None and market.market_id not in self._watched
        ):
            return 0
        candidates = []
        for row in inserted_rows:
            setup = setup_input(market, row, idr_factor=Decimal(1))
            if setup is not None and eligible(setup, timeframes=self._timeframes):
                candidates.append((row, setup))
        if not candidates:
            return 0
        now = self._clock.now()
        reports: list[NotificationRequest] = []
        async with self._sessions() as session, session.begin():
            rate = await candle_usdt_idr(session, now=now)
            prices = (await latest_prices(session, [market.asset], now=now, rate=rate)).get(market.asset, {})
            entry = primary_price(prices, now)
            if entry is None:
                log.info(
                    "opportunity skipped: no fresh IDR price", asset=market.asset, setups=len(candidates)
                )
                return 0
            stored = 0
            for row, setup in candidates:
                request = await self._store(session, row, setup, entry, prices, now)
                if request is not False:
                    stored += 1
                    if isinstance(request, NotificationRequest):
                        reports.append(request)
        await self._publish(reports)
        return stored

    async def _store(
        self,
        session: AsyncSession,
        row: TaSignal,
        setup: SetupInput,
        entry: Price,
        prices: Mapping[str, Price],
        now: datetime,
    ) -> NotificationRequest | bool:
        """Insert one row; the report request for A/B, True for C/D, False when nothing was inserted."""
        try:
            factor = entry.price_idr / Decimal(repr(setup.close))
            setup = replace(setup, idr_factor=factor)
            found = plan(setup, costs=self._costs, settings=self._settings)
        except (ValueError, ArithmeticError, InvalidOperation) as exc:
            log.info("opportunity skipped: no valid plan", asset=setup.asset, name=setup.name, error=str(exc))
            return False
        if found.expires_at <= now:
            # A late row (catch-up after an outage): its plan expired before it could be recorded.
            log.info("opportunity skipped: already expired", asset=setup.asset, name=setup.name)
            return False
        stat = await latest_stats(
            session, name=row.name, timeframe=row.timeframe, detector_version=row.detector_version
        )
        # A/B also need live outcomes that are not degraded (only read when the claim rule passed).
        live_degraded = (
            stat is not None
            and stat.passes_claim_rule
            and degraded(
                await live_net_returns(
                    session, name=row.name, timeframe=row.timeframe, detector_version=row.detector_version
                )
            )
        )
        evidence_grade = grade(stat, live_degraded=live_degraded)
        stats = stats_data(stat, live_degraded=live_degraded)
        checks = _checks(row.context)
        levels = reference_levels(found)
        evidence = {
            "rules": RULES_VERSION,
            "idr_factor": str(factor),
            "entry_ref": entry.ref,
            "checks": checks,
            "levels": row.context.get("levels"),
            "candle": row.context.get("candle"),
            "indicators": row.context.get("indicators"),
            "mtf_candle": row.context.get("mtf_candle"),
            "stats": stats,
            "live_degraded": live_degraded,
        }
        signal_open = ms_to_dt(row.open_time_ms)
        opportunity_id = await insert_opportunity(
            session,
            {
                "asset_symbol": setup.asset,
                "market_id": setup.market_id,
                "timeframe": setup.timeframe,
                "setup_name": row.name,
                "signal_open_time": signal_open,
                "detector_version": row.detector_version,
                "price_refs": {"refs": _price_refs(prices, now), "primary": entry.ref},
                "watch_zone_low": found.zone_low,
                "watch_zone_high": found.zone_high,
                "invalidation_price": found.invalidation,
                "chase_limit_price": found.chase_limit,
                "reference_levels": levels,
                "costs": found.costs,
                "evidence": evidence,
                "evidence_grade": evidence_grade,
                "stats_id": None if stat is None else stat.id,
                "expires_at": found.expires_at,
                "status": "open",
                "rules_version": RULES_VERSION_NUMBER,
            },
        )
        if opportunity_id is None:
            return False
        log.info(
            "opportunity recorded",
            asset=setup.asset,
            timeframe=setup.timeframe,
            name=row.name,
            grade=evidence_grade,
        )
        if evidence_grade not in REPORT_GRADES:
            return True
        checks_known = [c for c in checks if c["passed"] is not None]
        data = {
            "opportunity_id": str(opportunity_id),
            "asset": setup.asset,
            "timeframe": setup.timeframe,
            "created_at": now.isoformat(),
            "expires_at": found.expires_at.isoformat(),
            "prices": _price_refs(prices, now),
            "idx_vs_busd_pct": _idx_vs_busd_pct(prices),
            "setup": {
                "name": row.name,
                "location": _location(row.context),
                "detector_version": row.detector_version,
            },
            "checks": checks,
            "checks_passed": sum(1 for c in checks_known if c["passed"]),
            "checks_known": len(checks_known),
            "watch_zone_low_idr": str(found.zone_low),
            "watch_zone_high_idr": str(found.zone_high),
            "invalidation_idr": str(found.invalidation),
            "reference_levels": levels,
            "costs": found.costs,
            "break_even_idr": str(found.break_even),
            "chase_limit_idr": str(found.chase_limit),
            "stats": stats,
            "grade": evidence_grade,
        }
        candle_close = signal_open + timedelta(milliseconds=Timeframe(setup.timeframe).duration_ms)
        return NotificationRequest(
            kind=NotificationKind.OPPORTUNITY_REPORT,
            data=data,
            category=NotificationCategory.ANALYSIS,
            priority=Priority.P2,
            dedupe_key=f"opportunity:{opportunity_id}",
            group_key=f"opportunity:{setup.asset}",
            span_start=signal_open,
            span_end=candle_close,
            expires_at=found.expires_at,
        )

    async def _publish(self, reports: Sequence[NotificationRequest]) -> None:
        if self._publisher is None:
            return
        for request in reports:
            key = str(request.data.get("opportunity_id"))
            try:
                await request_notification(
                    self._publisher,
                    self._clock,
                    producer=self._producer,
                    request=request,
                    event_id=uuid.uuid5(REPORT_NAMESPACE, f"opportunity_report:{key}"),
                )
            except Exception as exc:
                log.warning("opportunity report not published", opportunity_id=key, error=repr(exc))

    # --- lifecycle --------------------------------------------------------------------------------------

    async def on_candle(self, market: MarketRef, timeframe: Timeframe | str, open_time_ms: int) -> int:
        """Lifecycle of the open rows of ``market`` and ``timeframe`` after that candle closed."""
        tf = Timeframe(timeframe)
        until_ms = open_time_ms + tf.duration_ms
        async with self._sessions() as session, session.begin():
            rows = await open_opportunities(
                session, market_id=market.market_id, timeframe=tf.value, lock=True
            )
            return await self._advance_all(session, rows, now_ms=until_ms)

    async def lifecycle(self) -> int:
        """One lifecycle step over every open row (the ``opportunity_lifecycle`` loop); rows closed."""
        now_ms = dt_to_ms(self._clock.now())
        async with self._sessions() as session, session.begin():
            rows = await open_opportunities(session, lock=True)
            return await self._advance_all(session, rows, now_ms=now_ms)

    async def _advance_all(self, session: AsyncSession, rows: Sequence[Opportunity], *, now_ms: int) -> int:
        closed = 0
        for row in rows:
            transition = await self._transition(session, row, now_ms=now_ms)
            if transition is None:
                continue
            status, at, details = transition
            evidence = {**(row.evidence or {}), "lifecycle": details}
            if await close_opportunity(session, row.id, status=status, closed_at=at, evidence=evidence):
                closed += 1
                log.info("opportunity closed", asset=row.asset_symbol, timeframe=row.timeframe, status=status)
        return closed

    async def _transition(
        self, session: AsyncSession, row: Opportunity, *, now_ms: int
    ) -> tuple[str, datetime, dict[str, Any]] | None:
        tf = Timeframe(row.timeframe)
        expires_ms = dt_to_ms(row.expires_at)
        factor = _decimal((row.evidence or {}).get("idr_factor"))
        signal_ms = dt_to_ms(row.signal_open_time)
        last_closed_open = min(now_ms, expires_ms) - tf.duration_ms
        if factor is not None and last_closed_open > signal_ms:
            frame = await load_frame(
                session,
                row.market_id,
                tf,
                until_ms=last_closed_open,
                after_ms=signal_ms,
                limit=_MAX_LIFECYCLE_CANDLES,
            )
            r1 = _r1(row.reference_levels)
            for candle in frame.rows:
                close_ms = candle.open_time + tf.duration_ms
                close_idr = Decimal(repr(candle.close)) * factor
                high_idr = Decimal(repr(candle.high)) * factor
                at = datetime.fromtimestamp(close_ms / 1000, UTC)
                if close_idr < row.invalidation_price:
                    return (
                        "invalidated",
                        at,
                        {"candle_open_time": candle.open_time, "close_idr": str(close_idr)},
                    )
                if r1 is not None and high_idr >= r1:
                    return (
                        "reached_level",
                        at,
                        {"candle_open_time": candle.open_time, "high_idr": str(high_idr)},
                    )
        if now_ms >= expires_ms:
            return "expired", row.expires_at, {"expired_at": row.expires_at.isoformat()}
        return None


def _decimal(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def _r1(levels: Any) -> Decimal | None:
    if not isinstance(levels, list):
        return None
    for level in levels:
        if isinstance(level, Mapping) and level.get("name") == "R1":
            return _decimal(level.get("price_idr"))
    return None

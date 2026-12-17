"""Report C: the daily portfolio report (``report_portfolio_daily``, SPEC M4 §B.3).

Due once per WIB day from ``NOTIFY_PORTFOLIO_REPORT_TIME_WIB`` (07:10; report E stays at 07:00, the paper
daily report at 07:05). A report missed while the notifier was down is sent when it next runs that day.
``job_runs`` (job ``daily_portfolio_report``) records each sent day, and the request carries
``dedupe_key=report_c:<date>``, so the orchestrator drops a repeat inside 24 h as well. It is a new kind:
shadow (stored for ``/contoh laporan``) until ``report_portfolio_daily`` is listed in ``NOTIFY_PUSH_KINDS``.

``collect_portfolio_report`` only reads, except with ``snapshot=True``: then it also keeps the prices it used
and one ``portfolio_snapshots`` row of kind ``daily``. A part that cannot be computed is ``None`` (the
template prints "belum tersedia"); the template never computes numbers. The per-asset risk level is the
level of the asset's newest ``portfolio_alerts`` row (None without one: "risiko belum dinilai").
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, text

from app.core.config import parse_hh_mm
from app.core.timefmt import WIB
from app.intel.queries import community_spikes, fear_greed_latest, intel_alive, news_counts, verified_news
from app.models import Alert, JobRun, PortfolioPosition, PortfolioTransaction
from app.models.signals import PaperTrade
from app.notifier.contracts import PortfolioReportData
from app.notifier.messages import NotificationCategory, NotificationKind, NotificationRequest, Priority
from app.portfolio import store
from app.portfolio.prices import latest_prices
from app.portfolio.valuation import Valuation, assumptions, plain, value_position
from app.repositories.risk import latest_portfolio_alert

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import NotifierSettings
    from app.portfolio.prices import Rate, RateSource

REPORT_C_JOB = "daily_portfolio_report"
PORTFOLIO = "utama"
# Kind policy (WP-ORCH-CORE): scheduled P2, 24 h dedupe window, expiry 6 h.
REPORT_EXPIRY = timedelta(hours=6)
DAY = timedelta(days=1)
WEEK = timedelta(days=7)
# Verified news stories counted per held asset (one per cluster); far above a day's volume.
NEWS_LIMIT = 1000
# Market alerts that passed confirmation (counted as light signals; P3 kinds are report-only).
CONFIRMED_ALERTS = ("SENT", "SHADOW")
MARKET_ASSET = "BTC"
_PCT = Decimal("0.01")

_CLOSE_SQL = text(
    """
    SELECT c.close
      FROM candles c JOIN markets m ON m.id = c.market_id
     WHERE m.exchange = 'binance' AND m.base = :asset AND m.quote = 'USDT' AND c.timeframe = '1m'
       AND c.close_time <= :at AND c.close_time > :since
     ORDER BY c.open_time DESC
     LIMIT 1
    """
)


def _aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")


def report_date(now: datetime) -> date:
    """The WIB calendar day a report generated at ``now`` belongs to."""
    _aware(now)
    return now.astimezone(WIB).date()


def report_c_due(now: datetime, last_sent_date: date | None, settings: NotifierSettings) -> bool:
    """True from the configured WIB time on, once per WIB day (``last_sent_date`` = newest sent day)."""
    _aware(now)
    local = now.astimezone(WIB)
    if local.time() < parse_hh_mm(settings.portfolio_report_time_wib):
        return False
    return last_sent_date is None or last_sent_date < local.date()


async def last_sent_date(session: AsyncSession) -> date | None:
    """The newest ``report_date`` of a succeeded ``daily_portfolio_report`` job run."""
    newest = await session.scalar(
        select(func.max(JobRun.details["report_date"].astext)).where(
            JobRun.job == REPORT_C_JOB, JobRun.status == "succeeded"
        )
    )
    return None if newest is None else date.fromisoformat(str(newest))


def report_c_request(data: PortfolioReportData, *, now: datetime) -> NotificationRequest:
    """The outbox request for report C. ``shadow`` stays unset: ``NOTIFY_PUSH_KINDS`` decides."""
    _aware(now)
    return NotificationRequest(
        kind=NotificationKind.REPORT_PORTFOLIO_DAILY,
        data=dict(data),
        category=NotificationCategory.PORTFOLIO,
        priority=Priority.P2,
        dedupe_key=f"report_c:{data['report_date']}",
        expires_at=now + REPORT_EXPIRY,
    )


# --------------------------------------------------------------------------- collection


def _s(value: Decimal | None) -> str | None:
    return None if value is None else plain(value)


def _pct(value: Decimal | None) -> float | None:
    return None if value is None else float(value.quantize(_PCT))


def _sum(values: list[Decimal | None]) -> Decimal | None:
    """Sum, or None when any value is unknown."""
    if any(value is None for value in values):
        return None
    return sum((value for value in values if value is not None), Decimal(0))


def _incomplete_reason(tx: PortfolioTransaction) -> str:
    if tx.cash_idr is None:
        return "cash"
    return "quantity"


async def _incomplete(
    session: AsyncSession, portfolio_id: Any, open_rows: list[PortfolioPosition], valued: dict[str, Valuation]
) -> list[dict[str, Any]]:
    """Gaps per asset: incomplete transactions by what they wait for, then open positions without a price."""
    rows = (
        await session.execute(
            select(PortfolioTransaction)
            .where(
                PortfolioTransaction.portfolio_id == portfolio_id,
                PortfolioTransaction.status == "incomplete",
            )
            .order_by(PortfolioTransaction.asset_symbol, PortfolioTransaction.seq)
        )
    ).scalars()
    counts = Counter((tx.asset_symbol, _incomplete_reason(tx)) for tx in rows)
    gaps: list[dict[str, Any]] = [
        {"asset": asset, "count": count, "reason": reason}
        for (asset, reason), count in sorted(counts.items())
    ]
    for row in open_rows:
        valuation = valued.get(row.asset_symbol)
        if row.quantity is not None and (valuation is None or valuation.primary is None):
            gaps.append({"asset": row.asset_symbol, "count": None, "reason": "price"})
    return gaps


async def _realized_24h(session: AsyncSession, portfolio_id: Any, *, now: datetime) -> Decimal | None:
    """Realized P/L of the sales executed in (now - 24 h, now]; None when one of them is unknown."""
    sales = list(
        (
            await session.execute(
                select(PortfolioTransaction).where(
                    PortfolioTransaction.portfolio_id == portfolio_id,
                    PortfolioTransaction.side == "sell",
                    PortfolioTransaction.status != "voided",
                    PortfolioTransaction.executed_at > now - DAY,
                    PortfolioTransaction.executed_at <= now,
                )
            )
        ).scalars()
    )
    total = Decimal(0)
    for asset in sorted({tx.asset_symbol for tx in sales}):
        position = await store.current_position(session, portfolio_id, asset)
        for tx in (t for t in sales if t.asset_symbol == asset):
            sale = position.sale(tx.seq)
            if sale is None or sale.realized_idr is None:
                return None
            total += sale.realized_idr
    return total


def _totals(
    rows: list[PortfolioPosition],
    valuations: dict[str, Valuation],
    *,
    incomplete: list[dict[str, Any]],
    realized_24h: Decimal | None,
) -> dict[str, Any]:
    open_rows = [r for r in rows if r.status == "open"]
    valued = [
        (r, valuations[r.asset_symbol]) for r in open_rows if valuations[r.asset_symbol].value_idr is not None
    ]
    value_total = _sum([v.value_idr for _, v in valued]) if valued else None
    valued_cost = _sum([r.cost_basis_idr for r, _ in valued]) if valued else None
    unrealized = pct = None
    if value_total is not None and valued_cost is not None:
        unrealized = value_total - valued_cost
        pct = unrealized / valued_cost * 100 if valued_cost > 0 else None
    refs = sorted({v.primary.ref for _, v in valued if v.primary is not None})
    return {
        "open_cost_idr": _s(_sum([r.cost_basis_idr for r in open_rows])),
        "value_idr": _s(value_total),
        "value_ref": "/".join(refs) or None,
        "value_partial": bool(valued) and len(valued) < len(open_rows),
        "unrealized_idr": _s(unrealized),
        "unrealized_pct": _pct(pct),
        "realized_idr": _s(_sum([r.realized_pnl_idr for r in rows])),
        "realized_24h_idr": _s(realized_24h),
        "incomplete": incomplete,
    }


def _asset_view(row: PortfolioPosition, valuation: Valuation, risk_level: str | None) -> dict[str, Any]:
    return {
        "asset": row.asset_symbol,
        "value_idr": _s(valuation.value_idr),
        "unrealized_pct": _pct(valuation.unrealized_pct),
        "risk_level": risk_level,  # None: "risiko belum dinilai"
    }


async def _risk_levels(session: AsyncSession, portfolio_id: Any, assets: list[str]) -> dict[str, str]:
    """Per asset, the level of its newest ``portfolio_alerts`` row (the risk runner's last stored
    evaluation, M7); assets without a row are left out."""
    levels: dict[str, str] = {}
    for asset in assets:
        alert = await latest_portfolio_alert(session, portfolio_id, asset)
        if alert is not None:
            levels[asset] = alert.level
    return levels


async def _close(session: AsyncSession, asset: str, *, at: datetime) -> Decimal | None:
    value = await session.scalar(_CLOSE_SQL, {"asset": asset, "at": at, "since": at - timedelta(hours=1)})
    return None if value is None else Decimal(str(value))


async def _change_24h(session: AsyncSession, asset: str, *, now: datetime) -> float | None:
    """Binance ``<asset>USDT`` change over 24 h from stored 1m closes (each within an hour of its time)."""
    current, before = await _close(session, asset, at=now), await _close(session, asset, at=now - DAY)
    if current is None or before is None or before <= 0:
        return None
    return _pct((current / before - 1) * 100)


async def _market(session: AsyncSession, *, now: datetime, rate: Rate | None) -> dict[str, Any]:
    fear_greed = await fear_greed_latest(session, now=now)
    return {
        "btc_24h_pct": await _change_24h(session, MARKET_ASSET, now=now),
        "usdt_idr": None if rate is None else plain(rate.rate),
        "jisdor_idr": None,  # no JISDOR source yet
        "fear_greed": None
        if fear_greed is None
        else {"value": fear_greed.value, "value_7d": fear_greed.value_7d},
    }


async def _news(session: AsyncSession, *, now: datetime, assets: list[str]) -> dict[str, Any]:
    """Verified stories (clusters) first seen in the last 24 h, and those naming a held asset. Unknown when
    nothing was stored in the window and no source was fetched (the news service is not running)."""
    since = now - DAY
    counts = await news_counts(session, since=since, until=now)
    if counts.items == 0 and not await intel_alive(session, now=now):
        return {"confirmed_24h": None, "touching_user_24h": None}
    touching = 0
    if assets:
        touching = len(await verified_news(session, since=since, until=now, assets=assets, limit=NEWS_LIMIT))
    return {"confirmed_24h": counts.verified, "touching_user_24h": touching}


async def _volume_anomalies(session: AsyncSession, *, now: datetime) -> int:
    decided = func.coalesce(Alert.decided_at, Alert.created_at)
    count = await session.scalar(
        select(func.count()).where(
            Alert.kind == "volume_anomaly",
            Alert.status.in_(CONFIRMED_ALERTS),
            decided > now - DAY,
            decided <= now,
        )
    )
    return int(count or 0)


async def _paper_7d(session: AsyncSession, *, now: datetime) -> dict[str, Any] | None:
    """Opportunity paper trades (M8) closed in the last 7 days; None without any."""
    trades, mean = (
        await session.execute(
            select(func.count(), func.avg(PaperTrade.ret_net)).where(
                PaperTrade.opportunity_id.is_not(None),
                PaperTrade.status == "closed",
                PaperTrade.exit_time > now - WEEK,
                PaperTrade.exit_time <= now,
            )
        )
    ).one()
    if not trades:
        return None
    return {"trades": int(trades), "mean_net_pct": None if mean is None else round(float(mean) * 100, 2)}


async def collect_portfolio_report(
    session: AsyncSession,
    *,
    now: datetime,
    rate_source: RateSource | None,
    portfolio: str = PORTFOLIO,
    snapshot: bool = False,
) -> PortfolioReportData:
    """Data of report C for ``portfolio`` at ``now`` (``PortfolioReportData``)."""
    _aware(now)
    book = await store.portfolio_by_code(session, portfolio)
    rows = await store.positions(session, book.id)
    open_rows = [r for r in rows if r.status == "open"]
    rate = await rate_source.usdt_idr() if rate_source is not None else None
    assets = [r.asset_symbol for r in open_rows]
    prices = await latest_prices(session, assets, now=now, rate=rate)
    valuations = {
        r.asset_symbol: value_position(
            r.asset_symbol,
            quantity=r.quantity,
            cost_basis_idr=r.cost_basis_idr,
            prices=prices.get(r.asset_symbol, {}),
            now=now,
            estimated=r.quantity_estimated,
        )
        for r in open_rows
    }
    if snapshot:
        await store.record_valuation(
            session, portfolio=book, rows=rows, valuations=valuations, rate=rate, now=now, kind="daily"
        )
    incomplete = await _incomplete(session, book.id, open_rows, valuations)
    realized_24h = await _realized_24h(session, book.id, now=now)
    levels = await _risk_levels(session, book.id, assets)
    return PortfolioReportData(
        report_date=report_date(now).isoformat(),
        generated_at=now.isoformat(),
        portfolio=book.code,
        totals=_totals(rows, valuations, incomplete=incomplete, realized_24h=realized_24h),
        assets=[_asset_view(r, valuations[r.asset_symbol], levels.get(r.asset_symbol)) for r in open_rows],
        market=await _market(session, now=now, rate=rate),
        news=await _news(session, now=now, assets=assets),
        setups_unvalidated_24h=None,  # M5/M6: no validated/unvalidated split of TA setups yet
        light_signals_24h={
            "volume_anomaly": await _volume_anomalies(session, now=now),
            # M10: spike buckets (z >= 3) stored in 24 h; None without any stored bucket.
            "community_spike": await community_spikes(session, since=now - DAY, until=now),
        },
        paper_7d=await _paper_7d(session, now=now),
        assumptions=assumptions(),
    )

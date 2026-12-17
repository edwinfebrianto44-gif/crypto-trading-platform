"""Report C data against the real database: positions, stored prices, USDT/IDR candles, snapshot, job runs."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import NotifierSettings
from app.models import PortfolioAlert, PortfolioSnapshot
from app.notifier.analysis_templates import ANALYSIS_RENDERERS
from app.notifier.messages import NotificationKind
from app.notifier.report_c import (
    REPORT_C_JOB,
    collect_portfolio_report,
    last_sent_date,
    report_c_due,
    report_c_request,
    report_date,
)
from app.portfolio import store
from app.portfolio.candle_rate import CandleUsdtIdr
from app.portfolio.parser import Trade
from app.repositories.market import ensure_fx_market
from app.repositories.system import finish_job_run, start_job_run

pytestmark = pytest.mark.integration
RENDER = ANALYSIS_RENDERERS[NotificationKind.REPORT_PORTFOLIO_DAILY]


async def _candle(
    sessions: async_sessionmaker[AsyncSession], exchange: str, symbol: str, close: float, closed_at: datetime
) -> None:
    async with sessions() as session, session.begin():
        market_id = (
            await session.execute(
                text("SELECT id FROM markets WHERE exchange = :e AND exchange_symbol = :s"),
                {"e": exchange, "s": symbol},
            )
        ).scalar_one()
        await session.execute(
            text(
                "INSERT INTO candles (market_id, timeframe, open_time, close_time, open, high, low, close, "
                "volume, source) VALUES (:m, '1m', :o, :c, :p, :p, :p, :p, 1, 'rest')"
            ),
            {"m": market_id, "o": closed_at - timedelta(minutes=1), "c": closed_at, "p": close},
        )


async def _buy(
    sessions: async_sessionmaker[AsyncSession], asset: str, cash: str, quantity: str | None, at: datetime
) -> None:
    async with sessions() as session, session.begin():
        portfolio = await store.portfolio_by_code(session, "utama")
        trade = Trade(
            side="buy",
            asset=asset,
            portfolio="utama",
            cash_idr=Decimal(cash),
            quantity=None if quantity is None else Decimal(quantity),
            sell_fraction=None,
            price_idr=None,
            fee_idr=None,
            executed_at=at,
            note=None,
        )
        await store.record_trade(
            session,
            portfolio=portfolio,
            trade=trade,
            executed_at=at,
            idempotency_key=f"test:{asset}:{cash}",
            parse_method="command",
            source_update_id=None,
            source_text=None,
        )


async def test_empty_portfolio_without_any_data(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    now = clock.now()
    async with sessions() as session:
        data = await collect_portfolio_report(session, now=now, rate_source=None)
    assert data["report_date"] == report_date(now).isoformat()
    assert data["assets"] == []
    assert data["totals"]["open_cost_idr"] == "0"
    assert data["totals"]["incomplete"] == []
    assert data["market"]["btc_24h_pct"] is None
    assert data["market"]["usdt_idr"] is None
    assert data["market"]["fear_greed"] is None
    assert data["news"] == {"confirmed_24h": None, "touching_user_24h": None}
    assert data["paper_7d"] is None
    assert data["light_signals_24h"] == {"volume_anomaly": 0, "community_spike": None}
    lines = RENDER(data, now)
    assert any("belum ada posisi terbuka" in line for line in lines)


async def test_positions_prices_rate_and_daily_snapshot(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock, markets: Any
) -> None:
    now = clock.now()
    async with sessions() as session, session.begin():
        await ensure_fx_market(session)
    await _buy(sessions, "BTC", "10000", "0.00000667", now - timedelta(days=2))
    await _buy(sessions, "ETH", "25000", None, now - timedelta(days=1))
    await _candle(sessions, "indodax", "BTCIDR", 1_535_000_000, now - timedelta(seconds=35))
    await _candle(sessions, "binance", "USDTIDR", 16_250, now - timedelta(minutes=2))
    await _candle(sessions, "binance", "BTCUSDT", 84_000, now - timedelta(seconds=30))
    await _candle(sessions, "binance", "BTCUSDT", 80_000, now - timedelta(days=1, seconds=30))

    rates = CandleUsdtIdr(sessions, clock)
    rate = await rates.usdt_idr()
    assert rate is not None
    assert rate.rate == Decimal("16250")
    async with sessions() as session, session.begin():
        data = await collect_portfolio_report(session, now=now, rate_source=rates, snapshot=True)

    totals = data["totals"]
    assert totals["open_cost_idr"] == "35000"
    assert totals["value_idr"] == "10238.45"
    assert totals["value_ref"] == "IDX"
    assert totals["value_partial"] is True
    assert totals["unrealized_idr"] == "238.45"
    assert totals["unrealized_pct"] == 2.38
    assert totals["realized_24h_idr"] == "0"
    assert totals["incomplete"] == [{"asset": "ETH", "count": 1, "reason": "quantity"}]
    assert [a["asset"] for a in data["assets"]] == ["BTC", "ETH"]
    assert data["assets"][1]["value_idr"] is None
    assert data["market"]["btc_24h_pct"] == 5.0
    assert data["market"]["usdt_idr"] == "16250"

    async with sessions() as session:
        snapshot = (await session.execute(select(PortfolioSnapshot))).scalar_one()
    assert snapshot.kind == "daily"
    assert snapshot.cost_basis_idr == Decimal("35000.00")

    lines = RENDER(data, now)
    joined = "\n".join(lines)
    assert "DAILY PORTFOLIO REPORT" in joined
    assert "ETH: 1 transaksi menunggu kuantitas" in joined
    request = report_c_request(data, now=now)
    assert request.dedupe_key == f"report_c:{data['report_date']}"


async def _risk_alert(
    sessions: async_sessionmaker[AsyncSession],
    asset: str,
    level: str,
    created_at: datetime,
    *,
    portfolio: str,
) -> None:
    async with sessions() as session, session.begin():
        book = await store.portfolio_by_code(session, portfolio)
        session.add(
            PortfolioAlert(
                portfolio_id=book.id,
                asset_symbol=asset,
                created_at=created_at,
                evaluated_at=created_at,
                kind="risk_level",
                level=level,
                rules_version=1,
                dedupe_key=f"test:{portfolio}:{asset}:{level}:{created_at.isoformat()}",
                status="recorded",
            )
        )


async def test_asset_risk_level_is_the_newest_portfolio_alert(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    now = clock.now()
    await _buy(sessions, "BTC", "10000", "0.00000667", now - timedelta(days=2))
    await _buy(sessions, "ETH", "25000", "0.001", now - timedelta(days=1))
    await _risk_alert(sessions, "BTC", "WATCH", now - timedelta(hours=5), portfolio="utama")
    await _risk_alert(sessions, "BTC", "HIGH", now - timedelta(hours=1), portfolio="utama")
    await _risk_alert(sessions, "BTC", "NORMAL", now - timedelta(hours=3), portfolio="utama")
    await _risk_alert(
        sessions, "ETH", "CRITICAL", now - timedelta(minutes=5), portfolio="simulasi"
    )  # other book
    async with sessions() as session:
        data = await collect_portfolio_report(session, now=now, rate_source=None)
    assert [(a["asset"], a["risk_level"]) for a in data["assets"]] == [("BTC", "HIGH"), ("ETH", None)]
    joined = "\n".join(RENDER(data, now))
    assert "BTC nilai belum bisa dihitung · HIGH RISK" in joined
    assert "ETH nilai belum bisa dihitung · risiko belum dinilai" in joined


async def test_job_runs_mark_the_day_as_sent(
    sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> None:
    now = clock.now().replace(hour=0, minute=30)  # 07:30 WIB
    settings = NotifierSettings()
    async with sessions() as session:
        assert await last_sent_date(session) is None
    assert report_c_due(now, None, settings)
    day = report_date(now)
    async with sessions() as session, session.begin():
        job_id = await start_job_run(
            session, service="notifier", job=REPORT_C_JOB, details={"report_date": day.isoformat()}
        )
        await finish_job_run(session, job_id, succeeded=True, details={"report_date": day.isoformat()})
    async with sessions() as session:
        sent = await last_sent_date(session)
    assert sent == day
    assert not report_c_due(now, sent, settings)
    assert report_c_due(now + timedelta(days=1), sent, settings)

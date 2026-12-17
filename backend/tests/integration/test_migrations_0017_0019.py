"""Migrations 0017 (risk), 0018 (opportunities) and 0019 (intel): new tables and columns with their defaults,
CHECKs, keys, FKs and indexes, the llm_calls hypertable, the watchlist 'seed' backfill, and downgrades on
databases holding rows (a compressed community_metrics chunk included)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Row, delete, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import DatabaseSettings
from app.core.db import create_engine
from app.models import (
    NewsItem,
    NewsSource,
    Notification,
    Opportunity,
    PaperTrade,
    Portfolio,
    PortfolioAlert,
    SignalStat,
    UniverseSnapshot,
    WatchlistItem,
    community_metrics,
    llm_calls,
)
from app.models.intel import SENTIMENTS
from app.models.llm import LLM_CALL_STATUSES, LLM_PURPOSES
from app.models.opportunity import EVIDENCE_GRADES, OPPORTUNITY_STATUSES
from app.models.reference import WATCHLIST_SOURCES
from app.models.risk import ALERT_KINDS, ALERT_STATUSES, RISK_LEVELS
from app.repositories.market import MarketRef
from tests.integration.conftest import PAUSE_POLICY_JOBS, run_alembic

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 16, tzinfo=UTC)
NEW_TABLES = {"portfolio_alerts", "opportunities", "universe_snapshots", "llm_calls"}
NEW_COLUMNS = {
    ("watchlist", "source"),
    ("watchlist", "pinned"),
    ("watchlist", "removed_at"),
    ("news_items", "llm_sentiment"),
    ("news_items", "llm_assets"),
    ("news_items", "llm_call_id"),
    ("community_metrics", "divergence"),
    ("community_metrics", "price_move_atr"),
}
OPPORTUNITY_FK = "fk_paper_trades_opportunity_id_opportunities"


async def query(settings: DatabaseSettings, sql: str, params: Any = None) -> list[Row[Any]]:
    """Run one statement on a fresh engine (the schema changes between calls in the downgrade tests)."""
    engine = create_engine(settings, application_name="tests")
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(sql), params if params is not None else {})
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def check_names(settings: DatabaseSettings, table: str) -> set[str]:
    rows = await query(
        settings,
        "SELECT conname FROM pg_constraint WHERE conrelid = CAST(:t AS regclass) AND contype = 'c'",
        {"t": table},
    )
    return {r.conname for r in rows}


async def columns_of(settings: DatabaseSettings, *tables: str) -> set[tuple[str, str]]:
    rows = await query(
        settings,
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ANY(:tables)",
        {"tables": list(tables)},
    )
    return {(r.table_name, r.column_name) for r in rows}


async def table_names(settings: DatabaseSettings) -> set[str]:
    return {
        r.tablename
        for r in await query(settings, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }


async def constraint_exists(settings: DatabaseSettings, name: str) -> bool:
    rows = await query(settings, "SELECT count(*) AS n FROM pg_constraint WHERE conname = :n", {"n": name})
    return bool(rows[0].n)


async def index_def(settings: DatabaseSettings, name: str) -> str:
    rows = await query(settings, "SELECT indexdef FROM pg_indexes WHERE indexname = :n", {"n": name})
    definition: str = rows[0].indexdef
    return definition


async def add(sessions: async_sessionmaker[AsyncSession], target: Any, row: dict[str, Any]) -> None:
    async with sessions() as session, session.begin():
        await session.execute(insert(target).values(**row))


async def utama_id(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with sessions() as session:
        portfolio_id: uuid.UUID = (
            await session.execute(select(Portfolio.id).where(Portfolio.code == "utama"))
        ).scalar_one()
    return portfolio_id


async def add_notification(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    notification_id = uuid.uuid4()
    await add(
        sessions,
        Notification,
        {
            "id": notification_id,
            "outbox_event_id": uuid.uuid4(),
            "producer": "tests",
            "kind": "risk_level_changed",
            "severity": "WARNING",
            "chat_id": 1,
            "text": "risk",
            "status": "sent",
            "requested_at": T0,
            "category": "portfolio",
            "priority": "P1",
        },
    )
    return notification_id


async def add_signal_stat(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session, session.begin():
        stats_id: int = (
            await session.execute(
                insert(SignalStat)
                .values(
                    run_id=uuid.uuid4(),
                    name="pattern.bullish_engulfing",
                    detector_version=1,
                    timeframe="1h",
                    scope="ALL",
                    params_hash="abc",
                    dataset_hash="def",
                    period_start=T0 - timedelta(days=365),
                    period_end=T0,
                    split="out_of_sample",
                    horizon="4",
                    cost_model="ajaib_assumed_v1",
                    n=120,
                    hits=70,
                    passes_claim_rule=True,
                    code_version="abc123",
                )
                .returning(SignalStat.id)
            )
        ).scalar_one()
    return stats_id


# --- 0017 at head -------------------------------------------------------------------------------------


def alert_row(portfolio_id: uuid.UUID, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "portfolio_id": portfolio_id,
        "asset_symbol": "BTC",
        "evaluated_at": T0,
        "kind": "risk_level",
        "level": "HIGH",
        "previous_level": None,
        "rules_version": 1,
        "dedupe_key": f"risk:utama:BTC:{uuid.uuid4()}",
        "status": "recorded",
    }
    return row | changes


async def test_portfolio_alert_defaults_and_round_trip(sessions: async_sessionmaker[AsyncSession]) -> None:
    portfolio = await utama_id(sessions)
    await add(sessions, PortfolioAlert, alert_row(portfolio, dedupe_key="minimal"))
    checklist = [{"code": "candle_close_drop", "answer": "yes", "evidence": {"close": "101.5", "atr": 2.0}}]
    scenarios = [{"name": "bearish", "price": "95000000", "pl_after_costs": "-1200000"}]
    async with sessions() as session, session.begin():
        session.add(
            PortfolioAlert(
                portfolio_id=portfolio,
                asset_symbol="ETH",
                evaluated_at=T0 + timedelta(hours=1),
                kind="scenario_level",
                level="CRITICAL",
                previous_level="HIGH",
                rules_version=1,
                checklist=checklist,
                scenarios=scenarios,
                price_refs={"primary": "IDX", "k": 16250.5},
                dedupe_key="full",
                status="notified",
                outcome_4h={"fell_further": True},
            )
        )
    async with sessions() as session:
        rows = {r.dedupe_key: r for r in (await session.execute(select(PortfolioAlert))).scalars().all()}
    minimal = rows["minimal"]
    assert (minimal.checklist, minimal.scenarios, minimal.price_refs) == ([], [], {})
    assert (minimal.previous_level, minimal.notification_id, minimal.outcome_4h) == (None, None, None)
    assert isinstance(minimal.id, uuid.UUID)
    assert minimal.created_at is not None
    assert minimal.evaluated_at == T0
    full = rows["full"]
    assert (full.kind, full.level, full.previous_level, full.status) == (
        "scenario_level",
        "CRITICAL",
        "HIGH",
        "notified",
    )
    assert (full.checklist, full.scenarios, full.outcome_4h) == (checklist, scenarios, {"fell_further": True})
    assert full.price_refs == {"primary": "IDX", "k": 16250.5}


async def test_portfolio_alert_dedupe_key_is_unique(sessions: async_sessionmaker[AsyncSession]) -> None:
    portfolio = await utama_id(sessions)
    row = alert_row(portfolio, dedupe_key="risk:utama:BTC:2026-12-16T00:00Z:HIGH")
    await add(sessions, PortfolioAlert, row)
    with pytest.raises(IntegrityError, match="uq_portfolio_alerts_dedupe_key"):
        await add(sessions, PortfolioAlert, row | {"level": "CRITICAL"})
    # A restarted runner inserts with ON CONFLICT DO NOTHING and gets no row back.
    async with sessions() as session, session.begin():
        inserted = (
            await session.execute(
                pg_insert(PortfolioAlert)
                .values(**row)
                .on_conflict_do_nothing(index_elements=["dedupe_key"])
                .returning(PortfolioAlert.id)
            )
        ).all()
    assert inserted == []


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"kind": "price_move"}, "ck_portfolio_alerts_kind_valid"),
        ({"level": "SEVERE"}, "ck_portfolio_alerts_level_valid"),
        ({"previous_level": "normal"}, "ck_portfolio_alerts_previous_level_valid"),
        ({"status": "sent"}, "ck_portfolio_alerts_status_valid"),
    ],
)
async def test_portfolio_alert_check_rejects(
    sessions: async_sessionmaker[AsyncSession], changes: dict[str, Any], constraint: str
) -> None:
    portfolio = await utama_id(sessions)
    with pytest.raises(IntegrityError, match=constraint):
        await add(sessions, PortfolioAlert, alert_row(portfolio, **changes))


async def test_portfolio_alert_accepts_every_value(sessions: async_sessionmaker[AsyncSession]) -> None:
    portfolio = await utama_id(sessions)
    rows = [
        *(alert_row(portfolio, kind=kind) for kind in ALERT_KINDS),
        *(alert_row(portfolio, level=level, previous_level=level) for level in RISK_LEVELS),
        *(alert_row(portfolio, status=status) for status in ALERT_STATUSES),
    ]
    async with sessions() as session, session.begin():
        await session.execute(insert(PortfolioAlert), rows)
    async with sessions() as session:
        count = len((await session.execute(select(PortfolioAlert.id))).all())
    assert count == len(rows) == 13


async def test_portfolio_alert_keys_names_and_index(
    sessions: async_sessionmaker[AsyncSession], migrated_database: DatabaseSettings
) -> None:
    portfolio = await utama_id(sessions)
    with pytest.raises(IntegrityError, match="fk_portfolio_alerts_portfolio_id_portfolios"):
        await add(sessions, PortfolioAlert, alert_row(uuid.uuid4()))
    with pytest.raises(IntegrityError, match="fk_portfolio_alerts_notification_id_notifications"):
        await add(sessions, PortfolioAlert, alert_row(portfolio, notification_id=uuid.uuid4()))
    notification = await add_notification(sessions)
    await add(sessions, PortfolioAlert, alert_row(portfolio, notification_id=notification, status="notified"))
    async with sessions() as session, session.begin():
        await session.execute(delete(Notification).where(Notification.id == notification))
    async with sessions() as session:
        assert (await session.execute(select(PortfolioAlert.notification_id))).scalar_one() is None
    assert await check_names(migrated_database, "portfolio_alerts") == {
        "ck_portfolio_alerts_kind_valid",
        "ck_portfolio_alerts_level_valid",
        "ck_portfolio_alerts_previous_level_valid",
        "ck_portfolio_alerts_status_valid",
    }
    definition = await index_def(
        migrated_database, "ix_portfolio_alerts_portfolio_id_asset_symbol_created_at"
    )
    assert "(portfolio_id, asset_symbol, created_at DESC)" in definition


# --- 0018 at head -------------------------------------------------------------------------------------


def opportunity_row(market: MarketRef, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "asset_symbol": market.asset,
        "market_id": market.market_id,
        "timeframe": "1h",
        "setup_name": "pattern.bullish_engulfing",
        "signal_open_time": T0,
        "detector_version": 1,
        "watch_zone_low": Decimal("1520000000.1234567891"),
        "watch_zone_high": Decimal("1535000000"),
        "invalidation_price": Decimal("1500000000.5"),
        "chase_limit_price": Decimal("1550000000"),
        "evidence_grade": "C",
        "expires_at": T0 + timedelta(hours=5),
        "status": "open",
        "rules_version": 1,
    }
    return row | changes


def trade_row(market: MarketRef, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source": "opportunity",
        "market_id": market.market_id,
        "asset_symbol": market.asset,
        "timeframe": "1h",
        "rule_name": "pattern.bullish_engulfing",
        "rule_version": 1,
        "params_hash": "abc",
        "cost_model": "ajaib_assumed_v1",
        "entry_signal_time": T0,
        "entry_time": T0 + timedelta(hours=1),
        "entry_price": 100.0,
        "status": "open",
    }
    return row | changes


async def test_opportunity_round_trip_defaults_and_stats_link(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    stats_id = await add_signal_stat(sessions)
    notification = await add_notification(sessions)
    evidence = {"checks": [{"code": "near_support", "passed": True}], "mtf": None}
    await add(
        sessions,
        Opportunity,
        opportunity_row(
            markets[0],
            evidence_grade="B",
            stats_id=stats_id,
            notification_id=notification,
            price_refs={"primary": "IDX", "age_s": 12},
            reference_levels=[{"name": "R1", "price": "1600000000"}],
            costs={"round_trip": "0.0101", "break_even": "1551234567.5"},
            evidence=evidence,
        ),
    )
    await add(sessions, Opportunity, opportunity_row(markets[1]))
    async with sessions() as session:
        rows = {r.asset_symbol: r for r in (await session.execute(select(Opportunity))).scalars().all()}
    full = rows[markets[0].asset]
    assert (full.watch_zone_low, full.watch_zone_high, full.invalidation_price, full.chase_limit_price) == (
        Decimal("1520000000.1234567891"),
        Decimal("1535000000"),
        Decimal("1500000000.5"),
        Decimal("1550000000"),
    )
    assert (full.stats_id, full.notification_id, full.evidence_grade, full.evidence) == (
        stats_id,
        notification,
        "B",
        evidence,
    )
    assert full.reference_levels == [{"name": "R1", "price": "1600000000"}]
    assert full.costs == {"round_trip": "0.0101", "break_even": "1551234567.5"}
    assert (full.signal_open_time, full.expires_at, full.closed_at) == (T0, T0 + timedelta(hours=5), None)
    minimal = rows[markets[1].asset]
    assert (minimal.price_refs, minimal.reference_levels, minimal.costs, minimal.evidence) == ({}, [], {}, {})
    assert (minimal.stats_id, minimal.notification_id, minimal.closed_at) == (None, None, None)
    assert isinstance(minimal.id, uuid.UUID)
    assert minimal.created_at is not None
    # Deleting the stats row or the notification keeps the opportunity and its stored grade.
    async with sessions() as session, session.begin():
        await session.execute(delete(SignalStat).where(SignalStat.id == stats_id))
        await session.execute(delete(Notification).where(Notification.id == notification))
    async with sessions() as session:
        kept = (await session.execute(select(Opportunity).where(Opportunity.id == full.id))).scalar_one()
    assert (kept.stats_id, kept.notification_id, kept.evidence_grade) == (None, None, "B")


async def test_opportunity_unique_signal_checks_and_index(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    market = markets[0]
    await add(sessions, Opportunity, opportunity_row(market))
    with pytest.raises(IntegrityError, match="uq_opportunities_signal"):
        await add(sessions, Opportunity, opportunity_row(market, evidence_grade="D"))
    for changes in (
        {"detector_version": 2},
        {"timeframe": "4h"},
        {"setup_name": "pattern.hammer"},
        {"signal_open_time": T0 + timedelta(hours=1)},
        {"market_id": markets[1].market_id},
    ):
        await add(sessions, Opportunity, opportunity_row(market, **changes))
    with pytest.raises(IntegrityError, match="ck_opportunities_evidence_grade_valid"):
        await add(sessions, Opportunity, opportunity_row(market, detector_version=3, evidence_grade="E"))
    with pytest.raises(IntegrityError, match="ck_opportunities_status_valid"):
        await add(sessions, Opportunity, opportunity_row(market, detector_version=3, status="closed"))
    with pytest.raises(IntegrityError, match="fk_opportunities_market_id_markets"):
        await add(sessions, Opportunity, opportunity_row(market, market_id=999_999))
    with pytest.raises(IntegrityError, match="fk_opportunities_stats_id_signal_stats"):
        await add(sessions, Opportunity, opportunity_row(market, detector_version=3, stats_id=999_999))
    for version, (grade, status) in enumerate(zip(EVIDENCE_GRADES, OPPORTUNITY_STATUSES, strict=True), 10):
        closed = None if status == "open" else T0 + timedelta(hours=2)
        await add(
            sessions,
            Opportunity,
            opportunity_row(
                market, detector_version=version, evidence_grade=grade, status=status, closed_at=closed
            ),
        )
    assert await check_names(migrated_database, "opportunities") == {
        "ck_opportunities_evidence_grade_valid",
        "ck_opportunities_status_valid",
    }
    assert "(status, expires_at)" in await index_def(migrated_database, "ix_opportunities_status_expires_at")
    unique = await index_def(migrated_database, "uq_opportunities_signal")
    assert "(market_id, timeframe, signal_open_time, setup_name, detector_version)" in unique


async def test_paper_trade_opportunity_fk(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    opportunity_id = uuid.uuid4()
    await add(sessions, Opportunity, opportunity_row(markets[0], id=opportunity_id, evidence_grade="A"))
    await add(sessions, PaperTrade, trade_row(markets[0], opportunity_id=opportunity_id))
    with pytest.raises(IntegrityError, match=OPPORTUNITY_FK):
        await add(sessions, PaperTrade, trade_row(markets[0], source="shadow", opportunity_id=uuid.uuid4()))
    await add(sessions, PaperTrade, trade_row(markets[0], source="shadow"))
    async with sessions() as session:
        linked = (await session.execute(select(PaperTrade.source, PaperTrade.opportunity_id))).all()
    assert sorted(linked, key=lambda r: r.source) == [("opportunity", opportunity_id), ("shadow", None)]


async def test_universe_snapshots(
    sessions: async_sessionmaker[AsyncSession], migrated_database: DatabaseSettings
) -> None:
    day = date(2026, 12, 16)
    base: dict[str, Any] = {
        "snapshot_date": day,
        "venue": "binance",
        "asset_symbol": "SOL",
        "exchange_symbol": "SOLUSDT",
        "included": True,
    }
    await add(
        sessions,
        UniverseSnapshot,
        base | {"rank": 3, "quote_volume_usd": 1.2e9, "spread_bps": 0.8, "listing_age_days": 1500},
    )
    await add(
        sessions,
        UniverseSnapshot,
        base
        | {
            "asset_symbol": "USDC",
            "exchange_symbol": "USDCUSDT",
            "included": False,
            "filters_failed": ["stable_or_pegged"],
        },
    )
    await add(sessions, UniverseSnapshot, base | {"venue": "indodax", "exchange_symbol": "solidr"})
    await add(sessions, UniverseSnapshot, base | {"snapshot_date": day + timedelta(days=1)})
    with pytest.raises(IntegrityError, match="pk_universe_snapshots"):
        await add(sessions, UniverseSnapshot, base)
    with pytest.raises(IntegrityError, match="ck_universe_snapshots_venue_valid"):
        await add(sessions, UniverseSnapshot, base | {"venue": "okx"})
    async with sessions() as session:
        rows = {
            (r.snapshot_date, r.venue, r.asset_symbol): r
            for r in (await session.execute(select(UniverseSnapshot))).scalars().all()
        }
    assert len(rows) == 4
    sol = rows[(day, "binance", "SOL")]
    assert (sol.rank, sol.quote_volume_usd, sol.spread_bps, sol.listing_age_days) == (3, 1.2e9, 0.8, 1500)
    assert (sol.filters_failed, sol.included, sol.exchange_symbol) == ([], True, "SOLUSDT")
    usdc = rows[(day, "binance", "USDC")]
    assert (usdc.filters_failed, usdc.included, usdc.rank, usdc.quote_volume_usd) == (
        ["stable_or_pegged"],
        False,
        None,
        None,
    )
    assert await check_names(migrated_database, "universe_snapshots") == {"ck_universe_snapshots_venue_valid"}


async def test_watchlist_columns(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    async with sessions() as session:
        rows = (await session.execute(select(WatchlistItem).order_by(WatchlistItem.id))).scalars().all()
    # Today's seeding writes no source: the default makes the rows 'seed'.
    assert len(rows) == 5
    assert {(r.source, r.pinned, r.removed_at) for r in rows} == {("seed", False, None)}
    async with sessions() as session, session.begin():
        for row, source in zip(rows, WATCHLIST_SOURCES, strict=False):
            await session.execute(
                update(WatchlistItem)
                .where(WatchlistItem.id == row.id)
                .values(
                    source=source, pinned=source == "user", removed_at=T0 if source == "universe" else None
                )
            )
    with pytest.raises(IntegrityError, match="ck_watchlist_source_valid"):
        async with sessions() as session, session.begin():
            await session.execute(
                update(WatchlistItem).where(WatchlistItem.id == rows[0].id).values(source="manual")
            )
    async with sessions() as session:
        stored = (
            await session.execute(
                select(WatchlistItem.source, WatchlistItem.pinned, WatchlistItem.removed_at).order_by(
                    WatchlistItem.id
                )
            )
        ).all()
    assert [tuple(r) for r in stored[:4]] == [
        ("seed", False, None),
        ("user", True, None),
        ("holding", False, None),
        ("universe", False, T0),
    ]
    assert "ck_watchlist_source_valid" in await check_names(migrated_database, "watchlist")


# --- 0019 at head -------------------------------------------------------------------------------------


def call_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "called_at": T0,
        "purpose": "news_batch",
        "model": "gemini-3.5-flash-lite",
        "items": 25,
        "prompt_tokens": 1800,
        "output_tokens": 600,
        "status": "ok",
        "latency_ms": 900,
        "error": None,
    }
    return row | changes


async def test_llm_calls_rows_and_checks(
    sessions: async_sessionmaker[AsyncSession], migrated_database: DatabaseSettings
) -> None:
    rows = [
        call_row(),
        call_row(
            called_at=T0 + timedelta(seconds=7),
            purpose="nl_parse",
            items=1,
            prompt_tokens=None,
            output_tokens=None,
            status="budget_exhausted",
            latency_ms=None,
        ),
        call_row(called_at=T0 + timedelta(seconds=9), status="timeout", error="x" * 300),
        *(call_row(purpose=purpose) for purpose in LLM_PURPOSES),
        *(call_row(status=status) for status in LLM_CALL_STATUSES),
    ]
    async with sessions() as session, session.begin():
        ids = (await session.execute(insert(llm_calls).returning(llm_calls.c.id), rows)).scalars().all()
    assert len(set(ids)) == len(rows)
    for changes, constraint in (
        ({"purpose": "chat"}, "ck_llm_calls_purpose_valid"),
        ({"status": "error"}, "ck_llm_calls_status_valid"),
        ({"error": "x" * 301}, "ck_llm_calls_error_length"),
    ):
        with pytest.raises(IntegrityError, match=constraint):
            await add(sessions, llm_calls, call_row(**changes))
    with pytest.raises(IntegrityError, match="pk_llm_calls"):
        await add(sessions, llm_calls, call_row(id=ids[0]))
    async with sessions() as session:
        stored = (
            await session.execute(select(llm_calls).order_by(llm_calls.c.called_at, llm_calls.c.id))
        ).all()
    refused = next(r for r in stored if r.status == "budget_exhausted" and r.purpose == "nl_parse")
    assert (
        refused.items,
        refused.prompt_tokens,
        refused.output_tokens,
        refused.latency_ms,
        refused.error,
    ) == (
        1,
        None,
        None,
        None,
        None,
    )
    assert stored[0].model == "gemini-3.5-flash-lite"
    assert await check_names(migrated_database, "llm_calls") == {
        "ck_llm_calls_purpose_valid",
        "ck_llm_calls_status_valid",
        "ck_llm_calls_error_length",
    }


async def test_llm_calls_is_a_hypertable_with_retention(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        dimension = (
            await connection.execute(
                text(
                    "SELECT column_name, time_interval FROM timescaledb_information.dimensions "
                    "WHERE hypertable_name = 'llm_calls'"
                )
            )
        ).one()
        compression = (
            await connection.execute(
                text(
                    "SELECT compression_enabled FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'llm_calls'"
                )
            )
        ).scalar_one()
        jobs = (
            await connection.execute(
                text(
                    "SELECT proc_name, config->>'drop_after' AS after FROM timescaledb_information.jobs "
                    "WHERE hypertable_name = 'llm_calls'"
                )
            )
        ).all()
    assert (dimension.column_name, dimension.time_interval) == ("called_at", timedelta(days=7))
    assert compression is False
    assert {r.proc_name: r.after for r in jobs} == {"policy_retention": "90 days"}


def news_row(source_id: int, url: str, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source_id": source_id,
        "url": url,
        "url_canonical": url,
        "title": "SEC charges exchange",
        "first_seen_at": T0,
        "lang": "en",
        "sentiment": "negative",
        "impact": "NEGATIVE",
        "assessed_by": "rules",
        "relevant": True,
        "confidence": "low",
        "verification": "unverified",
        "title_key": "sec-charges-exchange",
        "official": False,
        "rules_version": 1,
    }
    return row | changes


async def test_news_item_llm_columns(
    sessions: async_sessionmaker[AsyncSession], migrated_database: DatabaseSettings
) -> None:
    async with sessions() as session, session.begin():
        source_id: int = (
            await session.execute(
                insert(NewsSource)
                .values(
                    code="sec_litigation",
                    name="SEC litigation releases",
                    url="https://www.sec.gov/enforcement-litigation/litigation-releases/rss",
                    kind="rss",
                    tier="official",
                    owner_group="sec",
                    lang="en",
                    poll_interval_s=300,
                    enabled=True,
                )
                .returning(NewsSource.id)
            )
        ).scalar_one()
    await add(sessions, NewsItem, news_row(source_id, "https://example.org/a"))
    await add(
        sessions,
        NewsItem,
        news_row(
            source_id,
            "https://example.org/b",
            assessed_by="rules+llm",
            llm_sentiment="negative",
            llm_assets=["BTC", "SOL"],
            llm_call_id=42,
        ),
    )
    for i, sentiment in enumerate(SENTIMENTS):
        await add(
            sessions, NewsItem, news_row(source_id, f"https://example.org/s{i}", llm_sentiment=sentiment)
        )
    with pytest.raises(IntegrityError, match="ck_news_items_llm_sentiment_valid"):
        await add(sessions, NewsItem, news_row(source_id, "https://example.org/c", llm_sentiment="bearish"))
    async with sessions() as session:
        rows = {r.url: r for r in (await session.execute(select(NewsItem))).scalars().all()}
    legacy = rows["https://example.org/a"]
    assert (legacy.llm_sentiment, legacy.llm_assets, legacy.llm_call_id) == (None, [], None)
    answered = rows["https://example.org/b"]
    assert (answered.llm_sentiment, answered.llm_assets, answered.llm_call_id) == (
        "negative",
        ["BTC", "SOL"],
        42,
    )
    assert "ck_news_items_llm_sentiment_valid" in await check_names(migrated_database, "news_items")


def community_row(bucket: datetime, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "bucket": bucket,
        "asset_symbol": "BTC",
        "source": "bluesky",
        "mentions": 40,
        "unique_authors": 31,
    }
    return row | changes


async def test_community_metrics_divergence_columns(
    sessions: async_sessionmaker[AsyncSession], migrated_database: DatabaseSettings
) -> None:
    await add(sessions, community_metrics, community_row(T0))
    await add(
        sessions,
        community_metrics,
        community_row(T0 + timedelta(minutes=15), divergence="attention_without_price", price_move_atr=0.4),
    )
    await add(
        sessions,
        community_metrics,
        community_row(T0 + timedelta(minutes=30), divergence="price_without_attention", price_move_atr=-2.5),
    )
    with pytest.raises(IntegrityError, match="ck_community_metrics_divergence_valid"):
        await add(sessions, community_metrics, community_row(T0 + timedelta(minutes=45), divergence="fomo"))
    async with sessions() as session:
        rows = (
            await session.execute(
                select(community_metrics.c.divergence, community_metrics.c.price_move_atr).order_by(
                    community_metrics.c.bucket
                )
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        (None, None),
        ("attention_without_price", 0.4),
        ("price_without_attention", -2.5),
    ]
    assert "ck_community_metrics_divergence_valid" in await check_names(
        migrated_database, "community_metrics"
    )


# --- downgrades (keep last: each one ends at head with the policy jobs paused) ------------------------


async def _restore_head(settings: DatabaseSettings) -> None:
    run_alembic("upgrade", "head")
    await query(settings, PAUSE_POLICY_JOBS.text)


async def test_0018_downgrade_and_upgrade_backfills_seed(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    settings = migrated_database
    async with sessions() as session, session.begin():
        first = (await session.execute(select(WatchlistItem.id).order_by(WatchlistItem.id))).scalars().first()
        await session.execute(
            update(WatchlistItem).where(WatchlistItem.id == first).values(source="user", pinned=True)
        )
    opportunity_id = uuid.uuid4()
    await add(sessions, Opportunity, opportunity_row(markets[0], id=opportunity_id))
    await add(sessions, PaperTrade, trade_row(markets[0], opportunity_id=opportunity_id))
    await add(
        sessions,
        UniverseSnapshot,
        {
            "snapshot_date": T0.date(),
            "venue": "binance",
            "asset_symbol": "SOL",
            "exchange_symbol": "SOLUSDT",
            "included": True,
        },
    )

    run_alembic("downgrade", "0017_risk")
    try:
        tables = await table_names(settings)
        assert "opportunities" not in tables
        assert "universe_snapshots" not in tables
        assert "portfolio_alerts" in tables
        watchlist = await columns_of(settings, "watchlist")
        assert not {("watchlist", c) for c in ("source", "pinned", "removed_at")} & watchlist
        assert not await constraint_exists(settings, OPPORTUNITY_FK)
        trades = await query(settings, "SELECT opportunity_id FROM paper_trades")
        assert [r.opportunity_id for r in trades] == [None]
        # A row written by the pre-0018 code.
        await query(
            settings,
            "WITH a AS (INSERT INTO assets (symbol, name) VALUES ('ADA', 'Cardano') RETURNING id) "
            "INSERT INTO watchlist (asset_id) SELECT id FROM a",
        )
        assert len(await query(settings, "SELECT id FROM watchlist")) == 6

        run_alembic("upgrade", "0018_opportunities")
        rows = await query(settings, "SELECT source, pinned, removed_at FROM watchlist")
        assert len(rows) == 6
        assert {tuple(r) for r in rows} == {("seed", False, None)}
        assert await constraint_exists(settings, OPPORTUNITY_FK)
        assert {"opportunities", "universe_snapshots"} <= await table_names(settings)
    finally:
        await _restore_head(settings)


async def test_0017_0019_downgrade_and_upgrade_with_compressed_community_chunk(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    settings = migrated_database
    old = datetime(2026, 6, 1, tzinfo=UTC)
    async with sessions() as session, session.begin():
        await session.execute(
            insert(community_metrics),
            [
                community_row(old, divergence="attention_without_price", price_move_atr=0.5),
                community_row(old + timedelta(minutes=15), divergence=None, price_move_atr=None),
                community_row(T0, divergence="price_without_attention", price_move_atr=2.5),
            ],
        )
    compressed = await query(
        settings,
        "SELECT compress_chunk(c) FROM "
        "show_chunks('community_metrics', older_than => TIMESTAMPTZ '2026-08-01') AS c",
    )
    assert len(compressed) == 1
    await add(sessions, llm_calls, call_row())
    await add(sessions, PortfolioAlert, alert_row(await utama_id(sessions)))

    run_alembic("downgrade", "0016_research")
    try:
        assert not NEW_TABLES & await table_names(settings)
        assert not NEW_COLUMNS & await columns_of(settings, "watchlist", "news_items", "community_metrics")
        jobs = await query(
            settings,
            "SELECT count(*) AS n FROM timescaledb_information.jobs WHERE hypertable_name = 'llm_calls'",
        )
        assert jobs[0].n == 0
        assert "ck_community_metrics_divergence_valid" not in await check_names(settings, "community_metrics")
        assert "ck_news_items_llm_sentiment_valid" not in await check_names(settings, "news_items")
        assert "ck_watchlist_source_valid" not in await check_names(settings, "watchlist")
        count = await query(settings, "SELECT count(*) AS n FROM community_metrics")
        assert count[0].n == 3
    finally:
        # Upgrades again while the June chunk still holds compressed data.
        await _restore_head(settings)
    assert await columns_of(settings, "watchlist", "news_items", "community_metrics") >= NEW_COLUMNS
    assert await table_names(settings) >= NEW_TABLES
    await query(
        settings,
        "INSERT INTO community_metrics (bucket, asset_symbol, source, mentions, unique_authors, divergence, "
        "price_move_atr) VALUES (:b, 'BTC', 'bluesky', 5, 5, 'attention_without_price', 0.2)",
        {"b": old + timedelta(minutes=30)},
    )
    rows = await query(settings, "SELECT bucket, divergence FROM community_metrics ORDER BY bucket")
    assert [r.divergence for r in rows] == [None, None, "attention_without_price", None]
    jobs = await query(
        settings,
        "SELECT config->>'drop_after' AS after FROM timescaledb_information.jobs "
        "WHERE hypertable_name = 'llm_calls' AND proc_name = 'policy_retention'",
    )
    assert [r.after for r in jobs] == ["90 days"]

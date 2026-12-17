"""Migrations 0014 (orchestrator), 0015 (TA patterns) and 0016 (research): new columns and their defaults,
CHECKs, keys, indexes, the signal_outcomes hypertable, the notifications backfill, and downgrades on
databases holding rows (legacy notifications, compressed bulk candles)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Row, delete, insert, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import DatabaseSettings
from app.core.db import create_engine
from app.models import Notification, Opportunity, PaperTrade, SignalStat, candles, signal_outcomes
from app.repositories.market import MarketRef
from app.repositories.notifications import claim_notification
from tests.integration.conftest import PAUSE_POLICY_JOBS, run_alembic

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 16, tzinfo=UTC)

# Expected backfill per pre-M4 kind (SPEC B.3), written independently of the migration's VALUES list.
LEGACY_POLICY: dict[str, tuple[str, str | None]] = {
    **dict.fromkeys(
        ("service_down", "data_source_down", "database_down", "backup_failed", "bot_polling_blocked"),
        ("system", "P1"),
    ),
    "paper_incident": ("system", "P1"),
    **dict.fromkeys(
        (
            "system_online",
            "service_recovered",
            "data_source_recovered",
            "database_recovered",
            "backup_recovered",
            "bot_polling_resumed",
            "system_health_report",
            "test",
        ),
        ("system", "P3"),
    ),
    "price_movement": ("analysis", "P2"),
    "volume_anomaly": ("analysis", "P3"),
    "news_digest": ("news", "P2"),
    **dict.fromkeys(
        ("paper_started", "paper_trade", "paper_daily", "paper_weekly", "paper_closed"), ("analysis", "P2")
    ),
    **dict.fromkeys(
        (
            "reply_help",
            "reply_status",
            "reply_notice",
            "reply_portfolio_recorded",
            "reply_portfolio_confirm",
            "reply_portfolio_done",
            "reply_portfolio_problem",
            "reply_portfolio_history",
            "reply_portfolio_positions",
            "reply_paper",
        ),
        ("reply", None),
    ),
}
NEW_NOTIFICATION_COLUMNS = {
    "priority",
    "category",
    "dedupe_key",
    "group_key",
    "span_start",
    "span_end",
    "level_rank",
    "expires_at",
    "deliver_after",
    "suppressed_reason",
    "aggregated_into",
    "template",
    "template_version",
    "data",
    "buttons",
    "silent",
    "reply_to_message_id",
}
NOTIFICATION_CHECKS_V2 = {
    "ck_notifications_ck_notifications_severity_valid",  # stored by 0002, unchanged
    "ck_notifications_status_valid",
    "ck_notifications_priority_valid",
    "ck_notifications_category_valid",
    "ck_notifications_priority_null_iff_reply",
    "ck_notifications_aggregated_into_iff_aggregated",
    "ck_notifications_suppressed_reason_required",
}
NOTIFICATION_CHECKS_V1 = {
    "ck_notifications_ck_notifications_severity_valid",
    "ck_notifications_ck_notifications_status_valid",
}
RESEARCH_COLUMNS = {
    ("paper_trades", "notional_idr"),
    ("paper_trades", "portfolio_transaction_id"),
    ("paper_trades", "opportunity_id"),
    ("paper_trades", "invalidation_price"),
    ("paper_trades", "shortfall_bps"),
    ("signal_stats", "fold"),
}


def notification_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid.uuid4(),
        "outbox_event_id": uuid.uuid4(),
        "producer": "tests",
        "kind": "market_move",
        "severity": "WARNING",
        "chat_id": 1,
        "text": "BTC 1h +4%",
        "status": "sent",
        "requested_at": T0,
        "category": "analysis",
        "priority": "P2",
    }
    return row | changes


async def add_notification(sessions: async_sessionmaker[AsyncSession], **changes: Any) -> uuid.UUID:
    row = notification_row(**changes)
    async with sessions() as session, session.begin():
        await session.execute(insert(Notification).values(**row))
    notification_id: uuid.UUID = row["id"]
    return notification_id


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


# --- 0014 at head -------------------------------------------------------------------------------------


async def test_legacy_claim_gets_the_defaults(sessions: async_sessionmaker[AsyncSession]) -> None:
    """The pre-M4 repository insert (no orchestrator columns) still works, also for a reply kind."""
    async with sessions() as session, session.begin():
        record = await claim_notification(
            session,
            outbox_event_id=uuid.uuid4(),
            producer="tests",
            kind="reply_help",
            severity="INFO",
            chat_id=1,
            text="Bantuan",
            requested_at=T0,
        )
    async with sessions() as session:
        row = (await session.execute(select(Notification))).scalar_one()
    assert (record.status, row.status, row.category, row.priority) == ("pending", "pending", "system", "P3")
    assert (row.data, row.buttons, row.silent) == ({}, [], False)
    assert (row.dedupe_key, row.group_key, row.deliver_after, row.aggregated_into, row.template) == (
        None,
        None,
        None,
        None,
        None,
    )


async def test_orchestrator_columns_round_trip(sessions: async_sessionmaker[AsyncSession]) -> None:
    buttons = [[{"text": "Detail", "callback_data": "detail:BTC"}]]
    await add_notification(
        sessions,
        status="queued",
        dedupe_key="alert:42",
        group_key="move:BTC:up",
        span_start=T0,
        span_end=T0 + timedelta(hours=1),
        level_rank=2,
        expires_at=T0 + timedelta(hours=2),
        deliver_after=T0 + timedelta(seconds=15),
        template="market_move",
        template_version=1,
        data={"asset": "BTC", "move_pct": 4.1},
        buttons=buttons,
        silent=True,
        reply_to_message_id=777,
    )
    # A reply row through Core and one through the ORM: an explicit None priority is stored as NULL.
    await add_notification(sessions, kind="reply_samples", category="reply", priority=None)
    async with sessions() as session, session.begin():
        session.add(
            Notification(
                outbox_event_id=uuid.uuid4(),
                producer="tests",
                kind="reply_watchlist",
                severity="INFO",
                chat_id=1,
                text="Watchlist",
                status="pending",
                requested_at=T0,
                category="reply",
                priority=None,
            )
        )
    async with sessions() as session:
        rows = {r.kind: r for r in (await session.execute(select(Notification))).scalars().all()}
    move = rows["market_move"]
    assert (move.status, move.priority, move.category, move.dedupe_key, move.group_key) == (
        "queued",
        "P2",
        "analysis",
        "alert:42",
        "move:BTC:up",
    )
    assert (move.span_start, move.span_end, move.level_rank, move.deliver_after) == (
        T0,
        T0 + timedelta(hours=1),
        2,
        T0 + timedelta(seconds=15),
    )
    assert (move.template, move.template_version, move.silent, move.reply_to_message_id) == (
        "market_move",
        1,
        True,
        777,
    )
    assert (move.data, move.buttons) == ({"asset": "BTC", "move_pct": 4.1}, buttons)
    assert (rows["reply_samples"].priority, rows["reply_watchlist"].priority) == (None, None)


CHECK_CASES = [
    ({"priority": "P4"}, "ck_notifications_priority_valid"),
    ({"category": "alerts"}, "ck_notifications_category_valid"),
    ({"category": "reply"}, "ck_notifications_priority_null_iff_reply"),
    ({"priority": None}, "ck_notifications_priority_null_iff_reply"),
    ({"status": "aggregated"}, "ck_notifications_aggregated_into_iff_aggregated"),
    ({"status": "suppressed"}, "ck_notifications_suppressed_reason_required"),
    ({"status": "held"}, "ck_notifications_status_valid"),
]


@pytest.mark.parametrize(("changes", "constraint"), CHECK_CASES)
async def test_notification_check_rejects(
    sessions: async_sessionmaker[AsyncSession], changes: dict[str, Any], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        await add_notification(sessions, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "queued", "deliver_after": T0},
        {"status": "suppressed", "suppressed_reason": "shadow"},
        {"status": "expired", "priority": "P0", "category": "news"},
        {"status": "failed", "priority": "P1", "category": "portfolio"},
        {"status": "pending", "priority": "P3", "category": "system"},
    ],
)
async def test_notification_check_accepts(
    sessions: async_sessionmaker[AsyncSession], changes: dict[str, Any]
) -> None:
    await add_notification(sessions, **changes)


async def test_aggregated_into_references_a_notification(sessions: async_sessionmaker[AsyncSession]) -> None:
    container = await add_notification(sessions, kind="digest", silent=True)
    member = await add_notification(sessions, status="aggregated", aggregated_into=container)
    with pytest.raises(IntegrityError, match="ck_notifications_aggregated_into_iff_aggregated"):
        await add_notification(sessions, status="sent", aggregated_into=container)
    with pytest.raises(IntegrityError, match="fk_notifications_aggregated_into_notifications"):
        await add_notification(sessions, status="aggregated", aggregated_into=uuid.uuid4())
    # ON DELETE SET NULL would leave an 'aggregated' member without a target, which the CHECK rejects:
    # a container can only be deleted after its members.
    with pytest.raises(IntegrityError, match="ck_notifications_aggregated_into_iff_aggregated"):
        async with sessions() as session, session.begin():
            await session.execute(delete(Notification).where(Notification.id == container))
    async with sessions() as session, session.begin():
        await session.execute(delete(Notification).where(Notification.id == member))
        await session.execute(delete(Notification).where(Notification.id == container))


async def test_notification_constraint_names_and_indexes(
    engine: AsyncEngine, migrated_database: DatabaseSettings
) -> None:
    assert await check_names(migrated_database, "notifications") == NOTIFICATION_CHECKS_V2
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'notifications'")
            )
        ).all()
        fk = (
            await connection.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'fk_notifications_aggregated_into_notifications'"
                )
            )
        ).scalar_one()
    indexes = {r.indexname: r.indexdef for r in rows}
    assert (
        "(dedupe_key, requested_at DESC) WHERE (dedupe_key IS NOT NULL)"
        in indexes["ix_notifications_dedupe_key_requested_at"]
    )
    assert "(status, priority, requested_at)" in indexes["ix_notifications_status_priority_requested_at"]
    assert (
        "(group_key, requested_at) WHERE (group_key IS NOT NULL)"
        in indexes["ix_notifications_group_key_requested_at"]
    )
    assert "(deliver_after) WHERE (status = 'queued'::text)" in indexes["ix_notifications_queued"]
    assert "requested_at DESC" in indexes["ix_notifications_requested_at"]
    assert fk == "FOREIGN KEY (aggregated_into) REFERENCES notifications(id) ON DELETE SET NULL"


# --- 0015 at head -------------------------------------------------------------------------------------


def outcome_row(market_id: int, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "market_id": market_id,
        "timeframe": "1h",
        "open_time": T0,
        "name": "pattern.bullish_engulfing",
        "detector_version": 1,
        "horizon": 4,
        "cost_model": "ajaib_assumed_v1",
        "entry_time": T0 + timedelta(hours=1),
        "entry_price": 100.0,
        "exit_time": T0 + timedelta(hours=5),
        "exit_price": 102.0,
        "ret_gross": 0.02,
        "ret_net": 0.017,
        "mae": -0.004,
        "mfe": 0.025,
    }
    return row | changes


async def insert_outcome(sessions: async_sessionmaker[AsyncSession], row: dict[str, Any]) -> None:
    async with sessions() as session, session.begin():
        await session.execute(insert(signal_outcomes).values(**row))


async def test_signal_outcomes_rows_and_keys(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]
) -> None:
    market_id = markets[0].market_id
    await insert_outcome(sessions, outcome_row(market_id))
    with pytest.raises(IntegrityError, match="pk_signal_outcomes"):
        await insert_outcome(sessions, outcome_row(market_id, ret_net=0.0))
    await insert_outcome(sessions, outcome_row(market_id, horizon=24))
    await insert_outcome(sessions, outcome_row(market_id, cost_model="phase2"))
    await insert_outcome(sessions, outcome_row(market_id, detector_version=2))
    with pytest.raises(IntegrityError, match="ck_signal_outcomes_timeframe_valid"):
        await insert_outcome(sessions, outcome_row(market_id, timeframe="2h"))
    with pytest.raises(IntegrityError, match="fk_signal_outcomes_market_id_markets"):
        await insert_outcome(sessions, outcome_row(999_999))
    async with sessions() as session:
        rows = (await session.execute(select(signal_outcomes).order_by(signal_outcomes.c.horizon))).all()
    assert len(rows) == 4
    first = rows[0]
    assert (first.open_time, first.entry_price, first.exit_price, first.ret_net, first.mae, first.mfe) == (
        T0,
        100.0,
        102.0,
        0.017,
        -0.004,
        0.025,
    )
    assert first.computed_at is not None


async def test_signal_outcomes_is_a_compressed_hypertable_with_retention(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        dimension = (
            await connection.execute(
                text(
                    "SELECT column_name, time_interval FROM timescaledb_information.dimensions "
                    "WHERE hypertable_name = 'signal_outcomes'"
                )
            )
        ).one()
        settings = (
            await connection.execute(
                text(
                    "SELECT segmentby, orderby FROM timescaledb_information.hypertable_compression_settings "
                    "WHERE hypertable = 'signal_outcomes'::regclass"
                )
            )
        ).one()
        job_rows = (
            await connection.execute(
                text(
                    "SELECT proc_name, coalesce(config->>'compress_after', config->>'drop_after') AS after "
                    "FROM timescaledb_information.jobs WHERE hypertable_name = 'signal_outcomes'"
                )
            )
        ).all()
    assert (dimension.column_name, dimension.time_interval) == ("open_time", timedelta(days=30))
    assert settings.segmentby.replace(" ", "") == "market_id,timeframe,name,detector_version"
    assert settings.orderby == "open_time DESC"
    assert {r.proc_name: r.after for r in job_rows} == {
        "policy_compression": "30 days",
        "policy_retention": "365 days",
    }


def candle_row(market_id: int, open_time: datetime, source: str) -> dict[str, Any]:
    return {
        "market_id": market_id,
        "timeframe": "1h",
        "open_time": open_time,
        "close_time": open_time + timedelta(hours=1) - timedelta(milliseconds=1),
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 10.0,
        "quote_volume": 1000.0,
        "trades": 5,
        "taker_buy_base": 4.0,
        "taker_buy_quote": 400.0,
        "source": source,
    }


async def test_candles_accept_bulk_source(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    market_id = markets[0].market_id
    async with sessions() as session, session.begin():
        await session.execute(insert(candles).values(**candle_row(market_id, T0, "bulk")))
    with pytest.raises(IntegrityError, match="ck_candles_source_valid"):
        async with sessions() as session, session.begin():
            await session.execute(
                insert(candles).values(**candle_row(market_id, T0 + timedelta(hours=1), "zip"))
            )
    assert "ck_candles_source_valid" in await check_names(migrated_database, "candles")


# --- 0016 at head -------------------------------------------------------------------------------------


async def test_research_columns(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    opportunity_id = uuid.uuid4()
    trade: dict[str, Any] = {
        "source": "opportunity",
        "market_id": markets[0].market_id,
        "asset_symbol": markets[0].asset,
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
    async with sessions() as session, session.begin():
        # 0018 adds the FK paper_trades.opportunity_id -> opportunities(id).
        await session.execute(
            insert(Opportunity).values(
                id=opportunity_id,
                asset_symbol=markets[0].asset,
                market_id=markets[0].market_id,
                timeframe="1h",
                setup_name="pattern.bullish_engulfing",
                signal_open_time=T0,
                detector_version=1,
                watch_zone_low=Decimal("98"),
                watch_zone_high=Decimal("100"),
                invalidation_price=Decimal("95.5"),
                chase_limit_price=Decimal("101"),
                evidence_grade="A",
                expires_at=T0 + timedelta(hours=5),
                status="open",
                rules_version=1,
            )
        )
        await session.execute(
            insert(PaperTrade).values(
                **trade,
                notional_idr=Decimal("1500000.25"),
                opportunity_id=opportunity_id,
                invalidation_price=95.5,
                shortfall_bps=12.5,
            )
        )
    with pytest.raises(
        IntegrityError, match="fk_paper_trades_portfolio_transaction_id_portfolio_transactions"
    ):
        async with sessions() as session, session.begin():
            await session.execute(
                insert(PaperTrade).values(
                    **trade | {"source": "shadow"}, portfolio_transaction_id=uuid.uuid4()
                )
            )
    stat: dict[str, Any] = {
        "run_id": uuid.uuid4(),
        "name": "pattern.bullish_engulfing",
        "detector_version": 1,
        "timeframe": "1h",
        "scope": "ALL",
        "params_hash": "abc",
        "dataset_hash": "def",
        "period_start": T0 - timedelta(days=365),
        "period_end": T0,
        "split": "walk_forward",
        "horizon": "4",
        "cost_model": "ajaib_assumed_v1",
        "n": 10,
        "hits": 4,
        "code_version": "abc123",
    }
    async with sessions() as session, session.begin():
        await session.execute(insert(SignalStat).values(**stat, fold=3))
        await session.execute(insert(SignalStat).values(**stat | {"split": "full"}))
    async with sessions() as session:
        saved = (await session.execute(select(PaperTrade))).scalar_one()
        folds = sorted(
            (await session.execute(select(SignalStat.fold))).scalars().all(), key=lambda f: f is None
        )
    assert (saved.notional_idr, saved.opportunity_id, saved.invalidation_price, saved.shortfall_bps) == (
        Decimal("1500000.25"),
        opportunity_id,
        95.5,
        12.5,
    )
    assert saved.portfolio_transaction_id is None
    assert folds == [3, None]
    index = await query(
        migrated_database,
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_paper_trades_opportunity_id'",
    )
    assert "(opportunity_id)" in index[0].indexdef


# --- downgrades (keep last: each one ends at head with the policy jobs paused) ------------------------


async def _restore_head(settings: DatabaseSettings) -> None:
    run_alembic("upgrade", "head")
    await query(settings, PAUSE_POLICY_JOBS.text)


async def test_0014_backfill_and_downgrade_on_legacy_rows(
    engine: AsyncEngine, migrated_database: DatabaseSettings
) -> None:
    settings = migrated_database
    run_alembic("downgrade", "0013_intel_shadow")
    try:
        assert not NEW_NOTIFICATION_COLUMNS & {c for _, c in await columns_of(settings, "notifications")}
        legacy_statuses = ("pending", "sent", "failed", "expired")
        kinds = [*LEGACY_POLICY, "retired_kind"]
        legacy = [
            {"event": uuid.uuid4(), "kind": kind, "status": legacy_statuses[i % 4]}
            for i, kind in enumerate(kinds)
        ]
        await query(
            settings,
            "INSERT INTO notifications (outbox_event_id, producer, kind, severity, chat_id, text, status, "
            "requested_at) VALUES (:event, 'tests', :kind, 'INFO', 1, 'legacy', :status, now())",
            legacy,
        )

        run_alembic("upgrade", "0014_orchestrator")
        rows = await query(
            settings,
            "SELECT kind, status, category, priority, dedupe_key, outbox_event_id, data, buttons, silent "
            "FROM notifications",
        )
        by_kind = {r.kind: r for r in rows}
        assert len(by_kind) == len(LEGACY_POLICY) + 1 == 33
        for kind, (category, priority) in LEGACY_POLICY.items():
            assert (by_kind[kind].category, by_kind[kind].priority) == (category, priority), kind
        assert (by_kind["retired_kind"].category, by_kind["retired_kind"].priority) == ("system", "P3")
        for r in rows:
            assert r.dedupe_key == f"event:{r.outbox_event_id}"
            assert (r.data, r.buttons, r.silent) == ({}, [], False)
        assert {r.kind: r.status for r in rows} == {item["kind"]: item["status"] for item in legacy}
        assert await check_names(settings, "notifications") == NOTIFICATION_CHECKS_V2

        container = uuid.uuid4()
        await query(
            settings,
            "INSERT INTO notifications (id, outbox_event_id, producer, kind, severity, chat_id, text, "
            "status, requested_at, category, priority, deliver_after, suppressed_reason, aggregated_into) "
            "VALUES (:id, gen_random_uuid(), 'tests', :kind, 'INFO', 1, 'v2', :status, now(), "
            "'analysis', 'P2', :after, :reason, :into)",
            [
                {
                    "id": container,
                    "kind": "digest",
                    "status": "sent",
                    "after": None,
                    "reason": None,
                    "into": None,
                },
                {
                    "id": uuid.uuid4(),
                    "kind": "v2_queued",
                    "status": "queued",
                    "after": T0,
                    "reason": None,
                    "into": None,
                },
                {
                    "id": uuid.uuid4(),
                    "kind": "v2_suppressed",
                    "status": "suppressed",
                    "after": None,
                    "reason": "shadow",
                    "into": None,
                },
                {
                    "id": uuid.uuid4(),
                    "kind": "v2_aggregated",
                    "status": "aggregated",
                    "after": None,
                    "reason": None,
                    "into": container,
                },
            ],
        )
        rows_before = {
            r.kind: r.status for r in await query(settings, "SELECT kind, status FROM notifications")
        }

        run_alembic("downgrade", "0013_intel_shadow")
        statuses = {r.kind: r.status for r in await query(settings, "SELECT kind, status FROM notifications")}
        mapped = {"queued": "pending", "suppressed": "expired", "aggregated": "expired"}
        assert statuses == {kind: mapped.get(status, status) for kind, status in rows_before.items()}
        assert (statuses["v2_queued"], statuses["v2_suppressed"], statuses["v2_aggregated"]) == (
            "pending",
            "expired",
            "expired",
        )
        assert not NEW_NOTIFICATION_COLUMNS & {c for _, c in await columns_of(settings, "notifications")}
        assert await check_names(settings, "notifications") == NOTIFICATION_CHECKS_V1
        indexes = await query(settings, "SELECT indexname FROM pg_indexes WHERE tablename = 'notifications'")
        assert {r.indexname for r in indexes} == {
            "pk_notifications",
            "uq_notifications_outbox_event_id",
            "ix_notifications_requested_at",
        }
        with pytest.raises(IntegrityError, match="status_valid"):
            await query(
                settings,
                "INSERT INTO notifications (outbox_event_id, producer, kind, severity, chat_id, text, "
                "status, requested_at) "
                "VALUES (gen_random_uuid(), 'tests', 'test', 'INFO', 1, 'x', 'queued', now())",
            )
    finally:
        await _restore_head(settings)
    restored = {c for _, c in await columns_of(settings, "notifications")}
    assert restored >= NEW_NOTIFICATION_COLUMNS


async def test_0015_0016_downgrade_and_upgrade_with_compressed_bulk_candles(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], migrated_database: DatabaseSettings
) -> None:
    settings = migrated_database
    market_id = markets[0].market_id
    old = datetime(2026, 6, 1, tzinfo=UTC)
    async with sessions() as session, session.begin():
        await session.execute(
            insert(candles),
            [
                candle_row(market_id, old, "rest"),
                candle_row(market_id, old + timedelta(hours=1), "bulk"),
                candle_row(market_id, T0, "ws"),
            ],
        )
    await insert_outcome(sessions, outcome_row(market_id))
    compressed = await query(
        settings,
        "SELECT compress_chunk(c) FROM show_chunks('candles', older_than => TIMESTAMPTZ '2026-08-01') AS c",
    )
    assert len(compressed) == 1

    run_alembic("downgrade", "0014_orchestrator")
    try:
        sources = await query(settings, "SELECT open_time, source FROM candles ORDER BY open_time")
        assert [r.source for r in sources] == ["rest", "rest", "ws"]
        tables = {r.tablename for r in await query(settings, "SELECT tablename FROM pg_tables")}
        assert "signal_outcomes" not in tables
        assert not RESEARCH_COLUMNS & await columns_of(settings, "paper_trades", "signal_stats")
        assert "ck_candles_ck_candles_source_valid" in await check_names(settings, "candles")
        assert "ck_candles_source_valid" not in await check_names(settings, "candles")
        jobs = await query(
            settings,
            "SELECT count(*) AS n FROM timescaledb_information.jobs "
            "WHERE hypertable_name = 'signal_outcomes'",
        )
        assert jobs[0].n == 0
        with pytest.raises(IntegrityError, match="source_valid"):
            await query(
                settings,
                "INSERT INTO candles (market_id, timeframe, open_time, close_time, open, high, low, close, "
                "volume, quote_volume, trades, taker_buy_base, taker_buy_quote, source) VALUES "
                "(:m, '1h', :t, :t, 1, 1, 1, 1, 0, 0, 0, 0, 0, 'bulk')",
                {"m": market_id, "t": T0 + timedelta(hours=5)},
            )
    finally:
        # Upgrades again while the June chunk still holds compressed data.
        await _restore_head(settings)
    research = await columns_of(settings, "paper_trades", "signal_stats")
    assert research >= RESEARCH_COLUMNS
    assert "ck_candles_source_valid" in await check_names(settings, "candles")
    await query(
        settings,
        "INSERT INTO candles (market_id, timeframe, open_time, close_time, open, high, low, close, volume, "
        "quote_volume, trades, taker_buy_base, taker_buy_quote, source) VALUES "
        "(:m, '1h', :t, :t, 1, 1, 1, 1, 0, 0, 0, 0, 0, 'bulk')",
        {"m": market_id, "t": old + timedelta(hours=2)},
    )
    count = await query(settings, "SELECT count(*) AS n FROM candles WHERE source = 'bulk'")
    assert count[0].n == 1

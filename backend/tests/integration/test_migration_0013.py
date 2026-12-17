"""Migration 0013 (intel shadow): rows, CHECKs, unique keys, FKs, grants, hypertable, downgrade."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import DatabaseSettings
from app.core.db import create_engine
from app.models import (
    Base,
    FearGreedDaily,
    NewsItem,
    NewsSource,
    Notification,
    PaperObservation,
    PaperRun,
    community_metrics,
)
from tests.integration.conftest import PAUSE_POLICY_JOBS, run_alembic

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 15, tzinfo=UTC)
NEW_TABLES = {"news_sources", "news_items", "community_metrics", "fear_greed_daily", "paper_observations"}
APP_ROLE = "crypto_intel_app"


def source_row(code: str = "fed_press_all", **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "code": code,
        "name": "Federal Reserve press releases",
        "url": "https://www.federalreserve.gov/feeds/press_all.xml",
        "kind": "rss",
        "tier": "official",
        "owner_group": "us_fed",
        "lang": "en",
        "categories": ["macro"],
        "poll_interval_s": 300,
        "enabled": True,
    }
    return row | changes


def item_row(source_id: int, url: str = "https://example.org/fed-holds", **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source_id": source_id,
        "url": f"{url}?utm_source=rss",
        "url_canonical": url,
        "title": "Fed holds rates steady",
        "summary": "The FOMC kept the target range unchanged.",
        "published_at": T0,
        "first_seen_at": T0 + timedelta(minutes=2),
        "lang": "en",
        "categories": ["macro"],
        "assets": ["BTC", "ETH"],
        "exchanges": [],
        "sentiment": "neutral",
        "impact": "NEUTRAL",
        "assessed_by": "rules",
        "relevant": True,
        "confidence": "medium",
        "verification": "official",
        "title_key": "f3a1",
        "official": True,
        "rules_version": 1,
    }
    return row | changes


def metric_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "bucket": T0,
        "asset_symbol": "BTC",
        "source": "bluesky",
        "mentions": 12,
        "unique_authors": 9,
    }
    return row | changes


def fng_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "day": date(2026, 12, 15),
        "value": 25,
        "classification": "Extreme Fear",
        "source_ts": T0,
    }
    return row | changes


def observation_row(run_id: uuid.UUID, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "run_id": run_id,
        "kind": "news",
        "as_of": T0,
        "data": {"items": 3},
        "code_version": "abc123",
    }
    return row | changes


def valid_row(table: str, source_id: int, run_id: uuid.UUID) -> dict[str, Any]:
    rows = {
        "news_sources": source_row("other_source"),
        "news_items": item_row(source_id),
        "community_metrics": metric_row(),
        "fear_greed_daily": fng_row(),
        "paper_observations": observation_row(run_id),
    }
    return rows[table]


async def insert_row(sessions: async_sessionmaker[AsyncSession], table: str, row: dict[str, Any]) -> None:
    async with sessions() as session, session.begin():
        await session.execute(insert(Base.metadata.tables[table]).values(**row))


@pytest.fixture
async def parents(sessions: async_sessionmaker[AsyncSession]) -> tuple[int, uuid.UUID]:
    """A news source and a draft paper run; returns their ids."""
    async with sessions() as session, session.begin():
        source_id = (
            await session.execute(insert(NewsSource).values(**source_row()).returning(NewsSource.id))
        ).scalar_one()
        run_id = (
            await session.execute(
                insert(PaperRun)
                .values(
                    code="obs-test",
                    kind="backtest",
                    status="draft",
                    capital_idr=Decimal("10000000"),
                    t0=T0,
                    t_end=T0 + timedelta(days=30),
                )
                .returning(PaperRun.id)
            )
        ).scalar_one()
    return source_id, run_id


async def add_notification(sessions: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    notification_id = uuid.uuid4()
    async with sessions() as session, session.begin():
        await session.execute(
            insert(Notification).values(
                id=notification_id,
                outbox_event_id=uuid.uuid4(),
                producer="tests",
                kind="test",
                severity="INFO",
                chat_id=1,
                text="news",
                status="sent",
                requested_at=T0,
            )
        )
    return notification_id


async def test_rows_insert_and_read_back(
    sessions: async_sessionmaker[AsyncSession], parents: tuple[int, uuid.UUID]
) -> None:
    source_id, run_id = parents
    notification_id = await add_notification(sessions)
    reaction = {"BTC": {"r_1h": -0.012}}
    await insert_row(
        sessions,
        "news_items",
        item_row(
            source_id,
            notification_id=notification_id,
            price_reaction=reaction,
            priority="P2",
            cluster_id=7,
            confirmations=2,
            confirmed_at=T0 + timedelta(minutes=5),
        ),
    )
    await insert_row(
        sessions, "community_metrics", metric_row(value=12.0, baseline_mean=4.0, baseline_std=2.0, z=4.0)
    )
    await insert_row(sessions, "fear_greed_daily", fng_row())
    await insert_row(sessions, "paper_observations", observation_row(run_id))
    async with sessions() as session:
        source = (await session.execute(select(NewsSource))).scalar_one()
        item = (await session.execute(select(NewsItem))).scalar_one()
        metric = (await session.execute(select(community_metrics))).one()
        fng = (await session.execute(select(FearGreedDaily))).scalar_one()
        observation = (await session.execute(select(PaperObservation))).scalar_one()
    assert (source.code, source.categories, source.consecutive_failures, source.etag, source.parser) == (
        "fed_press_all",
        ["macro"],
        0,
        None,
        None,
    )
    assert source.updated_at is not None
    assert (item.source_id, item.notification_id, item.url_canonical) == (
        source_id,
        notification_id,
        "https://example.org/fed-holds",
    )
    assert (item.assets, item.exchanges, item.price_reaction, item.priority) == (
        ["BTC", "ETH"],
        [],
        reaction,
        "P2",
    )
    assert (item.cluster_id, item.confirmations, item.relevant, item.official, item.rules_version) == (
        7,
        2,
        True,
        True,
        1,
    )
    assert (metric.mentions, metric.unique_authors, metric.spam_filtered, metric.z) == (12, 9, 0, 4.0)
    assert metric.bucket == T0
    assert metric.observed_at is not None
    assert (fng.day, fng.value, fng.classification, fng.source) == (
        date(2026, 12, 15),
        25,
        "Extreme Fear",
        "alternative.me",
    )
    assert fng.fetched_at is not None
    assert (observation.run_id, observation.kind, observation.data, observation.code_version) == (
        run_id,
        "news",
        {"items": 3},
        "abc123",
    )
    assert observation.as_of == T0


async def test_optional_news_columns_accept_null(
    sessions: async_sessionmaker[AsyncSession], parents: tuple[int, uuid.UUID]
) -> None:
    source_id, _ = parents
    await insert_row(
        sessions, "news_items", item_row(source_id, summary=None, priority=None, published_at=None)
    )
    async with sessions() as session:
        item = (await session.execute(select(NewsItem))).scalar_one()
    assert (item.summary, item.priority, item.published_at, item.notification_id) == (None, None, None, None)


CHECK_CASES = [
    ("news_sources", "kind", "atom", "ck_news_sources_kind_valid"),
    ("news_sources", "tier", "blog", "ck_news_sources_tier_valid"),
    ("news_sources", "poll_interval_s", 59, "ck_news_sources_poll_interval_valid"),
    ("news_items", "title", "x" * 301, "ck_news_items_title_length"),
    ("news_items", "summary", "x" * 1001, "ck_news_items_summary_length"),
    ("news_items", "sentiment", "bullish", "ck_news_items_sentiment_valid"),
    ("news_items", "impact", "positive", "ck_news_items_impact_valid"),
    ("news_items", "assessed_by", "human", "ck_news_items_assessed_by_valid"),
    ("news_items", "confidence", "certain", "ck_news_items_confidence_valid"),
    ("news_items", "verification", "rumour", "ck_news_items_verification_valid"),
    ("news_items", "priority", "P4", "ck_news_items_priority_valid"),
    ("community_metrics", "source", "reddit", "ck_community_metrics_source_valid"),
    ("fear_greed_daily", "value", 101, "ck_fear_greed_daily_value_valid"),
    ("fear_greed_daily", "value", -1, "ck_fear_greed_daily_value_valid"),
    ("paper_observations", "kind", "price", "ck_paper_observations_kind_valid"),
]


@pytest.mark.parametrize(("table", "column", "value", "constraint"), CHECK_CASES)
async def test_check_rejects_bad_value(
    sessions: async_sessionmaker[AsyncSession],
    parents: tuple[int, uuid.UUID],
    table: str,
    column: str,
    value: object,
    constraint: str,
) -> None:
    row = valid_row(table, *parents)
    with pytest.raises(IntegrityError, match=constraint):
        await insert_row(sessions, table, row | {column: value})
    await insert_row(sessions, table, row)  # the same row with the valid value is accepted


@pytest.mark.parametrize(
    ("column", "value"), [("title", "x" * 300), ("summary", "x" * 1000), ("priority", "P0")]
)
async def test_check_accepts_limit_values(
    sessions: async_sessionmaker[AsyncSession], parents: tuple[int, uuid.UUID], column: str, value: str
) -> None:
    await insert_row(sessions, "news_items", item_row(parents[0], **{column: value}))


UNIQUE_CASES = [
    ("news_sources", {"name": "Other name"}, "uq_news_sources_code"),
    (
        "news_items",
        {"url": "https://example.org/fed-holds?ref=x", "title_key": "other"},
        "uq_news_items_url_canonical",
    ),
    ("community_metrics", {"mentions": 1}, "pk_community_metrics"),
    ("fear_greed_daily", {"value": 50}, "pk_fear_greed_daily"),
    ("paper_observations", {"data": {"items": 4}}, "uq_paper_observations_run_id_kind_as_of"),
]


@pytest.mark.parametrize(("table", "changes", "constraint"), UNIQUE_CASES)
async def test_unique_key_holds(
    sessions: async_sessionmaker[AsyncSession],
    parents: tuple[int, uuid.UUID],
    table: str,
    changes: dict[str, Any],
    constraint: str,
) -> None:
    row = valid_row(table, *parents)
    await insert_row(sessions, table, row)
    with pytest.raises(IntegrityError, match=constraint):
        await insert_row(sessions, table, row | changes)


async def test_composite_keys_allow_other_members(
    sessions: async_sessionmaker[AsyncSession], parents: tuple[int, uuid.UUID]
) -> None:
    _, run_id = parents
    await insert_row(sessions, "paper_observations", observation_row(run_id))
    await insert_row(sessions, "paper_observations", observation_row(run_id, kind="risk"))
    await insert_row(sessions, "paper_observations", observation_row(run_id, as_of=T0 + timedelta(hours=1)))
    await insert_row(sessions, "community_metrics", metric_row())
    await insert_row(sessions, "community_metrics", metric_row(asset_symbol="ETH"))
    await insert_row(sessions, "community_metrics", metric_row(bucket=T0 + timedelta(hours=1)))
    async with sessions() as session:
        observations = (await session.execute(select(PaperObservation))).scalars().all()
        metrics = (await session.execute(select(community_metrics))).all()
    assert (len(observations), len(metrics)) == (3, 3)


FK_CASES = [
    ("news_items", "source_id", 999_999, "fk_news_items_source_id_news_sources"),
    ("news_items", "notification_id", uuid.uuid4(), "fk_news_items_notification_id_notifications"),
    ("paper_observations", "run_id", uuid.uuid4(), "fk_paper_observations_run_id_paper_runs"),
]


@pytest.mark.parametrize(("table", "column", "value", "constraint"), FK_CASES)
async def test_foreign_key_rejects_unknown_parent(
    sessions: async_sessionmaker[AsyncSession],
    parents: tuple[int, uuid.UUID],
    table: str,
    column: str,
    value: object,
    constraint: str,
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        await insert_row(sessions, table, valid_row(table, *parents) | {column: value})


async def test_deleting_a_notification_keeps_the_news_item(
    sessions: async_sessionmaker[AsyncSession], parents: tuple[int, uuid.UUID]
) -> None:
    notification_id = await add_notification(sessions)
    await insert_row(sessions, "news_items", item_row(parents[0], notification_id=notification_id))
    async with sessions() as session, session.begin():
        await session.execute(delete(Notification).where(Notification.id == notification_id))
    async with sessions() as session:
        item = (await session.execute(select(NewsItem))).scalar_one()
    assert item.notification_id is None


async def test_news_items_indexes(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'news_items'")
            )
        ).all()
    indexes = {r.indexname: r.indexdef for r in rows}
    assert "first_seen_at DESC" in indexes["ix_news_items_first_seen_at"]
    assert "(cluster_id)" in indexes["ix_news_items_cluster_id"]
    assert "USING gin (assets)" in indexes["ix_news_items_assets"]
    assert "(title_key, first_seen_at)" in indexes["ix_news_items_title_key_first_seen_at"]
    assert "UNIQUE" in indexes["uq_news_items_url_canonical"]


@pytest.fixture
async def app_engine(migrated_database: DatabaseSettings) -> AsyncIterator[AsyncEngine]:
    password = os.environ.get("TEST_DB_APP_PASSWORD")
    if not password:
        pytest.skip("TEST_DB_APP_PASSWORD not set")
    settings = DatabaseSettings(
        host=migrated_database.host,
        port=migrated_database.port,
        name=migrated_database.name,
        user=APP_ROLE,
        password=password,  # type: ignore[arg-type]
    )
    engine = create_engine(settings, application_name="tests-app-role")
    try:
        yield engine
    finally:
        await engine.dispose()


async def test_app_role_cannot_change_paper_observations(
    app_engine: AsyncEngine, parents: tuple[int, uuid.UUID]
) -> None:
    _, run_id = parents
    async with app_engine.begin() as connection:
        await connection.execute(insert(PaperObservation).values(**observation_row(run_id)))
        count = (await connection.execute(text("SELECT count(*) FROM paper_observations"))).scalar_one()
    assert count == 1
    for statement in (
        "UPDATE paper_observations SET code_version = 'changed'",
        "DELETE FROM paper_observations",
        "TRUNCATE paper_observations",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with app_engine.begin() as connection:
                await connection.execute(text(statement))


async def test_app_role_privileges_on_the_new_tables(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        rights = {
            table: tuple(
                (
                    await connection.execute(
                        text(
                            "SELECT has_table_privilege('crypto_intel_app', :t, 'SELECT'), "
                            "has_table_privilege('crypto_intel_app', :t, 'INSERT'), "
                            "has_table_privilege('crypto_intel_app', :t, 'UPDATE'), "
                            "has_table_privilege('crypto_intel_app', :t, 'DELETE')"
                        ),
                        {"t": table},
                    )
                ).one()
            )
            for table in sorted(NEW_TABLES)
        }
    # The runner upserts sources, metrics and F&G days and deletes old news items.
    assert rights.pop("paper_observations") == (True, True, False, False)
    assert all(r == (True, True, True, True) for r in rights.values()), rights


async def test_community_metrics_is_a_compressed_hypertable_with_retention(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        dimension = (
            await connection.execute(
                text(
                    "SELECT column_name, time_interval FROM timescaledb_information.dimensions "
                    "WHERE hypertable_name = 'community_metrics'"
                )
            )
        ).one()
        compressed = (
            await connection.execute(
                text(
                    "SELECT compression_enabled FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'community_metrics'"
                )
            )
        ).scalar_one()
        settings = (
            await connection.execute(
                text(
                    "SELECT segmentby, orderby FROM timescaledb_information.hypertable_compression_settings "
                    "WHERE hypertable = 'community_metrics'::regclass"
                )
            )
        ).one()
        job_rows = (
            await connection.execute(
                text(
                    "SELECT proc_name, coalesce(config->>'compress_after', config->>'drop_after') AS after "
                    "FROM timescaledb_information.jobs WHERE hypertable_name = 'community_metrics'"
                )
            )
        ).all()
    jobs = {r.proc_name: r.after for r in job_rows}
    assert (dimension.column_name, dimension.time_interval) == ("bucket", timedelta(days=7))
    assert compressed is True
    assert settings.segmentby.replace(" ", "") == "asset_symbol,source"
    assert settings.orderby == "bucket DESC"
    assert jobs == {"policy_compression": "7 days", "policy_retention": "180 days"}


async def _schema_state(settings: DatabaseSettings) -> tuple[set[str], str, int]:
    """Public tables, the Alembic revision and the number of community_metrics policy jobs."""
    engine = create_engine(settings, application_name="tests")
    try:
        async with engine.connect() as connection:
            tables = set(
                (
                    await connection.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                )
                .scalars()
                .all()
            )
            version = (await connection.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            jobs = (
                await connection.execute(
                    text(
                        "SELECT count(*) FROM timescaledb_information.jobs "
                        "WHERE hypertable_name = 'community_metrics'"
                    )
                )
            ).scalar_one()
    finally:
        await engine.dispose()
    return tables, version, jobs


async def _pause_policy_jobs(settings: DatabaseSettings) -> None:
    engine = create_engine(settings, application_name="tests")
    try:
        async with engine.begin() as connection:
            await connection.execute(PAUSE_POLICY_JOBS)
    finally:
        await engine.dispose()


# Keep this test last in the module: it leaves the database at head with the policy jobs paused again.
async def test_downgrade_to_0012_and_upgrade_to_head(migrated_database: DatabaseSettings) -> None:
    run_alembic("downgrade", "0012_paper_trading")
    try:
        tables, version, jobs = await _schema_state(migrated_database)
        assert version == "0012_paper_trading"
        assert not tables & NEW_TABLES
        assert {"paper_runs", "notifications"} <= tables
        assert jobs == 0
    finally:
        run_alembic("upgrade", "head")
        await _pause_policy_jobs(migrated_database)
    tables, version, jobs = await _schema_state(migrated_database)
    assert tables >= NEW_TABLES
    assert version != "0012_paper_trading"
    assert jobs == 2

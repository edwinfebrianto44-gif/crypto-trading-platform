"""S7 observations against the real database: the 06:45 WIB step of service paper stores one risk row per
day, append-only, in the shape of CONTRACTS-S6S7 §1, and paper-report gets the final-report lines.

Uses the synthetic market of test_paper_verify (T0 = 19 Dec 2026 07:00 WIB; the engine runs to T0 + 3 h, so
the strategy account holds the five assets at its last hourly mark).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.bus import StreamPublisher
from app.core.clock import FakeClock
from app.core.config import PaperSettings
from app.core.timefmt import WIB
from app.market.timeframes import Timeframe
from app.models import Alert, BotState, FearGreedDaily, NewsItem, NewsSource, PaperObservation, PaperRun
from app.paper import observations
from app.paper.engine import PaperEngine
from app.repositories.market import MarketRef, upsert_candles
from app.services.paper import PaperService
from tests.integration import test_migration_0013 as m13
from tests.integration import test_paper_verify as market
from tests.integration.test_paper_verify import FIRST_STEP, T0, drive, jump

pytestmark = pytest.mark.integration
prepared = market.prepared
clean_paper_tables = market.clean_paper_tables
app_engine = m13.app_engine

STEP_AT = T0 + timedelta(hours=23, minutes=50)  # 20 Dec 06:50 WIB
AS_OF = datetime(2026, 12, 19, 23, 45, tzinfo=UTC)  # 20 Dec 06:45 WIB
CODES = {
    "extreme_conditions",
    "news_negative",
    "drawdown_excess",
    "liquidity",
    "concentration",
    "volatility",
    "scenario_loss",
}


async def started(sessions: async_sessionmaker[AsyncSession]) -> FakeClock:
    clock = FakeClock(FIRST_STEP)
    await drive(PaperEngine(sessions, clock), clock, T0 + timedelta(hours=3))
    return clock


async def rows(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> list[PaperObservation]:
    async with sessions() as session:
        query = (
            select(PaperObservation).where(PaperObservation.run_id == run_id).order_by(PaperObservation.id)
        )
        return list((await session.execute(query)).scalars().all())


async def observe_step(
    sessions: async_sessionmaker[AsyncSession], redis: Redis, clock: FakeClock, run_id: uuid.UUID
) -> None:
    jump(clock, STEP_AT)
    ctx: Any = SimpleNamespace(clock=clock, session_factory=sessions, publisher=StreamPublisher(redis))
    async with sessions() as session:
        run = await session.get(PaperRun, run_id)
    assert run is not None
    await PaperService(PaperSettings())._observe(ctx, run, clock.now().astimezone(WIB))


async def test_the_daily_step_stores_one_risk_row_and_is_idempotent(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    clock = await started(sessions)
    await observe_step(sessions, redis_client, clock, prepared)
    await observe_step(sessions, redis_client, clock, prepared)  # same day: nothing new
    restarted: Any = SimpleNamespace(clock=clock, session_factory=sessions)
    await PaperService(PaperSettings())._observe(  # a restarted service: the marker is in the database
        restarted,
        await _run(sessions, prepared),
        STEP_AT.astimezone(WIB),
    )
    stored = await rows(sessions, prepared)
    assert [(row.kind, row.as_of) for row in stored] == [("risk", AS_OF)]  # day 2: no alert quality yet
    assert stored[0].code_version == observations.CODE_VERSION
    async with sessions() as session:
        marker = await session.get(BotState, f"paper:observe:{prepared}:2026-12-20")
    assert marker is not None
    assert marker.value["risk"] is True
    async with sessions() as session, session.begin():
        assert not await observations.store_observation(session, prepared, "risk", as_of=AS_OF, data={})
    assert len(await rows(sessions, prepared)) == 1


async def _run(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> PaperRun:
    async with sessions() as session:
        run = await session.get(PaperRun, run_id)
    assert run is not None
    return run


async def test_the_stored_risk_data_has_the_contract_shape(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    clock = await started(sessions)
    await observe_step(sessions, redis_client, clock, prepared)
    data = (await rows(sessions, prepared))[0].data
    assert set(data) == {"version", "as_of", "report", "metrics", "scenarios", "candidates"}
    assert data["version"] == 1
    assert data["as_of"] == "2026-12-19T23:45:00+00:00"
    report = data["report"]
    assert set(report) == {"items", "scenario", "cost_model"}
    assert report["cost_model"] == "ajaib_assumed_v1"
    assert 1 <= len(report["items"]) <= 3
    order = {"high": 0, "medium": 1, "low": 2}
    assert [order[i["level"]] for i in report["items"]] == sorted(order[i["level"]] for i in report["items"])
    for item in report["items"]:
        assert set(item) == {"code", "level", "value", "unit", "asset", "detail"}
        assert item["code"] in CODES
        assert item["level"] in order
        assert item["unit"] in ("pct", "pp", "percentile", "count", None)
        assert isinstance(item["detail"], dict)
    scenario = report["scenario"]
    assert scenario is not None
    assert set(scenario) == {
        "shock_pct",
        "value_exit_idr",
        "value_hold_idr",
        "liquidation_now_idr",
        "assumption",
    }
    assert scenario["shock_pct"] == -20.0
    exit_value, hold, now = (
        Decimal(scenario[k]) for k in ("value_exit_idr", "value_hold_idr", "liquidation_now_idr")
    )
    assert 0 < exit_value < hold
    assert exit_value < now
    assert isinstance(scenario["assumption"], bool)
    held = [a for a, info in data["metrics"]["assets"].items() if info["held"]]
    assert sorted(held) == sorted(market.ASSETS)  # bought at T0, sold only at T0 + 8 h
    assert {s["code"] for s in data["scenarios"]} >= {"price_down_20", "volatility_x2", "news_negative"}
    # The latest hourly mark written by the engine (it ran to T0 + 3 h) is the one used.
    mark_ts = datetime.fromisoformat(data["metrics"]["account"]["mark_ts"])
    assert T0 < mark_ts <= T0 + timedelta(hours=3)


async def test_negative_news_and_extreme_fear_become_the_first_risks(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    clock = await started(sessions)
    key = uuid.uuid4().hex
    async with sessions() as session, session.begin():
        source = NewsSource(
            code=f"test-{key}",
            name="Test",
            url="https://example.org/feed",
            kind="rss",
            tier="major",
            owner_group="test",
            lang="en",
            poll_interval_s=600,
            enabled=True,
            last_fetch_at=AS_OF - timedelta(minutes=10),
        )
        session.add(source)
        await session.flush()
        session.add(
            NewsItem(
                source_id=source.id,
                url=f"https://example.org/{key}",
                url_canonical=f"https://example.org/{key}",
                title="Exchange hacked",
                first_seen_at=T0 + timedelta(hours=10),  # inside the run and the 24 h before AS_OF
                lang="en",
                assets=["BTC"],
                sentiment="negative",
                impact="NEGATIVE",
                assessed_by="rules",
                relevant=True,
                confidence="high",
                verification="confirmed",
                title_key=key,
                official=False,
                rules_version=1,
            )
        )
        session.add(
            FearGreedDaily(
                day=AS_OF.date(),
                value=8,
                classification="Extreme Fear",
                source_ts=AS_OF - timedelta(hours=23),
            )
        )
    try:
        await observe_step(sessions, redis_client, clock, prepared)
        report = (await rows(sessions, prepared))[0].data["report"]
        first = [(i["code"], i["level"]) for i in report["items"][:1]]
        assert first == [("extreme_conditions", "high")]
        news = next(
            i for i in (await rows(sessions, prepared))[0].data["candidates"] if i["code"] == "news_negative"
        )
        assert (news["level"], news["value"], news["unit"]) == ("medium", 1.0, "count")
        async with sessions() as session:
            extra = await observations.final_report_checks(session, prepared, now=STEP_AT)
        assert extra["news"][0].startswith("Berita relevan terverifikasi pada aset run selama periode: 1;")
        assert extra["sentiment"][0].startswith("Fear & Greed selama run: 1 hari, terendah 8")
    finally:
        async with sessions() as session, session.begin():
            await session.execute(delete(NewsItem).where(NewsItem.title_key == key))
            await session.execute(delete(NewsSource).where(NewsSource.code == f"test-{key}"))
            await session.execute(delete(FearGreedDaily).where(FearGreedDaily.day == AS_OF.date()))


async def test_alert_quality_from_stored_alerts_and_candles(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], prepared: uuid.UUID
) -> None:
    """BTC falls about 4% from T0 + 4 h to T0 + 8 h (synthetic 1m candles); ATR14(1h) is 100 USDT."""
    btc = market.market_id(markets, "BTC")
    decided = T0 + timedelta(hours=4)
    hourly = [
        market.candle("BTCUSDT", Timeframe.H1, decided - timedelta(hours=h), 100_000.0, 100_000.0, 5.0)
        for h in range(20, 0, -1)
    ]

    def alert(
        kind: str, timeframe: str, opened: datetime, direction: str, severity: str, status: str
    ) -> Alert:
        return Alert(
            kind=kind,
            market_id=btc,
            asset="BTC",
            timeframe=timeframe,
            candle_open_time=opened,
            direction=direction,
            severity=severity,
            status=status,
            metrics={},
            decided_at=decided,
        )

    async with sessions() as session, session.begin():
        await upsert_candles(session, btc, hourly, source="rest")
        session.add_all(
            [
                alert("price_movement", "1h", T0 + timedelta(hours=3), "down", "HIGH", "SENT"),
                alert("price_movement", "15m", T0 + timedelta(hours=3, minutes=45), "down", "HIGH", "SENT"),
                alert("volume_anomaly", "1h", T0 + timedelta(hours=3), "up", "MODERATE", "SHADOW"),
            ]
        )
    async with sessions() as session:
        data = await observations.build_alert_quality(session, now=T0 + timedelta(hours=8))
    assert data["version"] == 1
    assert data["window"] == {
        "since": (T0 - timedelta(hours=20)).isoformat(),
        "until": (T0 + timedelta(hours=4)).isoformat(),
    }
    assert [(g["kind"], g["severity"], g["status"], g["n"], g["correct"]) for g in data["groups"]] == [
        ("price_movement", "HIGH", "SENT", 2, 2),
        ("volume_anomaly", "MODERATE", "SHADOW", 1, 0),
    ]
    assert data["groups"][0]["precision_pct"] == 100.0
    assert data["groups"][0]["per_day"] == 2.0
    assert data["duplicates"] == 1  # the 15m alert inside the 1h alert's candle
    assert data["unevaluated"] == 0


async def test_run_day_8_also_stores_the_alert_quality(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    clock = await started(sessions)
    moment = T0 + timedelta(days=7, hours=23, minutes=50)  # 27 Dec 06:50 WIB, run day 8
    jump(clock, moment)
    ctx: Any = SimpleNamespace(clock=clock, session_factory=sessions)
    await PaperService(PaperSettings())._observe(ctx, await _run(sessions, prepared), moment.astimezone(WIB))
    stored = await rows(sessions, prepared)
    assert sorted(row.kind for row in stored) == ["alert_quality", "risk"]
    assert {row.as_of for row in stored} == {AS_OF + timedelta(days=7)}


async def test_the_app_role_cannot_change_a_stored_observation(
    app_engine: AsyncEngine, prepared: uuid.UUID
) -> None:
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False)
    async with app_sessions() as session, session.begin():
        assert await observations.store_observation(
            session, prepared, "alert_quality", as_of=AS_OF, data={"version": 1}
        )
    for statement in (
        "UPDATE paper_observations SET data = '{}'::jsonb",
        "DELETE FROM paper_observations",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with app_engine.begin() as connection:
                await connection.execute(text(statement))


async def test_paper_report_checks_include_the_observation_lines(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, prepared: uuid.UUID
) -> None:
    from app.paper.verify import daily_check

    clock = await started(sessions)
    await observe_step(sessions, redis_client, clock, prepared)
    async with sessions() as session:
        checks = (await daily_check(session, prepared, now=STEP_AT)).as_json()
        extra = await observations.final_report_checks(session, prepared, now=STEP_AT)
    assert set(extra) == {"risk", "news", "sentiment", "alert_quality"}
    assert all(isinstance(lines, list) and lines for lines in extra.values())
    assert extra["risk"][0].startswith("Snapshot risiko harian tersimpan: 1 hari (2026-12-20 s.d. 2026-12-20")
    assert any(line.startswith("Skenario -20% (beta ke BTC) terakhir") for line in extra["risk"])
    assert extra["alert_quality"] == ["Kualitas alert pasar (Q5, hari 8-14): belum ada pengukuran tersimpan."]
    merged = checks | extra
    assert set(checks) <= set(merged)
    assert merged["risk"] == extra["risk"]

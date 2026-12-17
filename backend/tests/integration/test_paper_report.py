"""Paper-trading reports against the real database (BLUEPRINT §9 to §11, IMPLEMENTATION_PLAN §5).

A short forward run (12 hours instead of 30 days) is driven by the real engine with a fake clock over
synthetic candles: the initial purchases at T0, holds at T0 + 4 h, an X2 exit of SOL after a 15% fall at
T0 + 8 h, the hourly marks and the closing. daily_report, weekly_report, status_view and
final_report_markdown are then checked against the stored rows, and /paper goes through the bot.
"""

from __future__ import annotations

import json
import math
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.intel import queries
from app.market.candles import Candle
from app.market.timeframes import Timeframe, close_time_for, floor_open_time
from app.models import PaperEvent, PaperRun
from app.models.intel import FearGreedDaily, NewsItem, NewsSource, community_metrics
from app.models.observations import PaperObservation
from app.notifier.messages import NotificationCategory, NotificationKind, NotificationRequest
from app.notifier.paper_templates import SIMULATION_LABEL, money
from app.notifier.telegram import MAX_MESSAGE_LENGTH
from app.notifier.templates import render
from app.paper import report, store
from app.paper.config import RunConfig, config_hash
from app.paper.engine import Notice, PaperEngine
from app.paper.prices import market_ids
from app.repositories.market import MarketRef, dt_to_ms, ensure_fx_market, ms_to_dt, upsert_candles

pytestmark = pytest.mark.integration

D = Decimal
T0 = datetime(2026, 12, 19, tzinfo=UTC)  # Sabtu 07:00 WIB
T_END = T0 + timedelta(hours=12)
ASSETS = ("BTC", "ETH", "SOL", "BNB", "XRP")
BASE = {"BTC": 95_000.0, "ETH": 3_500.0, "SOL": 200.0, "BNB": 700.0, "XRP": 2.5}
DRIFT = {"BTC": 0.0005, "ETH": 0.0003, "SOL": -0.002, "BNB": 0.0004, "XRP": 0.0006}  # per hour
PHASE = {"BTC": 0.0, "ETH": 1.3, "SOL": 2.1, "BNB": 3.7, "XRP": 5.2}  # of the 20-hour wave
USDT_IDR = 16_650.0
IDX_PREMIUM = 1.002  # Indodax BTCIDR trades 0.2% above BUSD
CRASH_START, CRASH_END = T0 + timedelta(hours=4), T0 + timedelta(hours=8)
HISTORY = {
    Timeframe.D1: timedelta(days=90),
    Timeframe.H4: timedelta(days=30),
    Timeframe.H1: timedelta(days=14),
    Timeframe.M15: timedelta(days=4),
    Timeframe.M5: timedelta(days=2),
    Timeframe.M1: timedelta(minutes=10),
}
PAPER_TABLES = (
    "paper_equity",
    "paper_fills",
    "paper_decisions",
    "paper_events",
    "paper_universe_sources",
    "paper_accounts",
    "paper_runs",
)
ACCOUNT_ORDER = ["utama", "bh_ew5", "bh_btc", "bh_eth", "bh_sol", "bh_bnb", "bh_xrp", "kas"]
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
REPORT_NOW = T0 + 9 * HOUR + 5 * MINUTE  # the short run's daily report: 19 Des 16:05 WIB


@pytest.fixture
async def paper_tables(engine: AsyncEngine) -> None:
    """The shared fixtures do not empty the paper tables, and only one forward run may be active."""
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(PAPER_TABLES)} CASCADE"))


def usdt_price(asset: str, moment: datetime) -> float:
    """A steady drift (up 0.7% to 1.4% a day; SOL down 4.7%) with a 20-hour wave of 1%. SOL also loses 15%
    from T0 + 4 h to T0 + 8 h, which triggers X2 (close 3 ATR below the highest close since the entry, 4h
    trend down)."""
    hours = (moment - T0) / HOUR
    wave = 1 + 0.01 * math.sin(2 * math.pi * hours / 20 + PHASE[asset])
    price = BASE[asset] * math.exp(DRIFT[asset] * hours) * wave
    if asset == "SOL":
        progress = min(max((moment - CRASH_START) / (CRASH_END - CRASH_START), 0.0), 1.0)
        price *= 1 - 0.15 * progress
    return price


def candles_for(symbol: str, timeframe: Timeframe, price: Callable[[datetime], float]) -> list[Candle]:
    """Candles from HISTORY before T0 up to T_END. Open and close follow ``price`` at the period's ends; high
    and low come from five points of the period, so the wave leaves swing highs and lows."""
    duration = timeframe.duration_ms
    start = floor_open_time(dt_to_ms(T0 - HISTORY[timeframe]), timeframe)
    last = dt_to_ms(T_END + (10 * MINUTE if timeframe is Timeframe.M1 else timedelta(0)))
    items = []
    for open_ms in range(start, last, duration):
        points = [price(ms_to_dt(open_ms + duration * k // 4)) for k in range(5)]
        first, end = points[0], points[-1]
        volume = 100.0 + (open_ms // duration) % 7
        items.append(
            Candle(
                symbol=symbol,
                timeframe=timeframe,
                open_time=open_ms,
                close_time=close_time_for(open_ms, timeframe),
                open=first,
                high=max(points) * 1.002,
                low=min(points) * 0.998,
                close=end,
                volume=volume,
                quote_volume=volume * end,
                trades=10,
                taker_buy_base=volume / 2,
                taker_buy_quote=volume * end / 2,
            ).validate()
        )
    return items


async def seed_prices(sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef]) -> None:
    """Binance candles 1m to 1d for the five assets, USDTIDR 1m, and Indodax BTCIDR 1m."""
    async with sessions() as session, session.begin():
        fx = await ensure_fx_market(session)
        ids = await market_ids(session, list(ASSETS))
    for market in markets:

        def price(moment: datetime, asset: str = market.asset) -> float:
            return usdt_price(asset, moment)

        for timeframe in HISTORY:
            async with sessions() as session, session.begin():
                await upsert_candles(
                    session,
                    market.market_id,
                    candles_for(market.exchange_symbol, timeframe, price),
                    source="rest",
                )
    idr_market = ids["BTC"].idr
    assert idr_market is not None
    async with sessions() as session, session.begin():
        flat = candles_for("USDTIDR", Timeframe.M1, lambda moment: USDT_IDR)
        await upsert_candles(session, fx.market_id, flat, source="rest")
        idx = candles_for("BTCIDR", Timeframe.M1, lambda m: usdt_price("BTC", m) * USDT_IDR * IDX_PREMIUM)
        await upsert_candles(session, idr_market, idx, source="rest")


async def frozen_run(sessions: async_sessionmaker[AsyncSession], code_sha256: str) -> uuid.UUID:
    config = RunConfig(assets=ASSETS)
    async with sessions() as session, session.begin():
        run = PaperRun(
            code="forward-test",
            kind="forward",
            status="frozen",
            capital_idr=config.capital,
            t0=T0,
            t_end=T_END,
            assets=list(ASSETS),
            config=config.as_dict(),
            config_sha256=config_hash(config),
            code_sha256=code_sha256,
            frozen_at=T0 - timedelta(days=1),
        )
        session.add(run)
        await session.flush()
        return run.id


async def step_at(engine: PaperEngine, clock: FakeClock, moment: datetime) -> list[Notice]:
    clock.advance((moment - clock.now()).total_seconds())
    return await engine.step()


def message(kind: NotificationKind, data: dict[str, Any], now: datetime) -> str:
    out = render(NotificationRequest(kind=kind, data=data), produced_at=now)
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert SIMULATION_LABEL in out
    return out


def check_json(data: dict[str, Any]) -> None:
    assert json.loads(json.dumps(data)) == data


# --- S6/S7 observation rows (SPEC §B.1, §B.2; CONTRACTS-S6S7) ---------------------------------------------


def news_item(source: NewsSource, key: str, title: str, seen: datetime, **fields: Any) -> NewsItem:
    url = f"https://{source.code}.example/{key}"
    values: dict[str, Any] = {
        "source_id": source.id,
        "url": url,
        "url_canonical": url,
        "title": title,
        "first_seen_at": seen,
        "lang": "en",
        "sentiment": "neutral",
        "impact": "NEUTRAL",
        "assessed_by": "rules",
        "relevant": True,
        "confidence": "medium",
        "verification": "unverified",
        "title_key": key,
        "official": source.tier == "official",
        "rules_version": 1,
        **fields,
    }
    return NewsItem(**values)


async def seed_intel(sessions: async_sessionmaker[AsyncSession], now: datetime) -> None:
    """News around ``now`` (the 24 hours before it, plus one item older and one later), Fear & Greed days
    and 15-minute Bluesky buckets."""
    async with sessions() as session, session.begin():
        sources = {
            code: NewsSource(
                code=code,
                name=name,
                url=f"https://{code}.example/feed",
                kind="rss",
                tier=tier,
                owner_group=code,
                lang="en",
                poll_interval_s=300,
                enabled=True,
                last_fetch_at=now - 10 * MINUTE,
            )
            for code, name, tier in (
                ("coindesk", "CoinDesk", "crypto_media"),
                ("decrypt", "Decrypt", "crypto_media"),
                ("sec", "SEC", "official"),
            )
        }
        session.add_all(sources.values())
        await session.flush()
        confirmed = {"verification": "confirmed", "confidence": "high"}
        coindesk, decrypt, sec = sources["coindesk"], sources["decrypt"], sources["sec"]
        suit_a = news_item(
            coindesk, "suit-a", "SEC sues exchange over XRP sales", now - 3 * HOUR,
            impact="NEGATIVE", assets=["XRP"], confirmed_at=now - 2 * HOUR, **confirmed,
        )  # fmt: skip
        suit_b = news_item(
            decrypt, "suit-b", "SEC charges exchange over XRP token sales", now - 2 * HOUR,
            impact="NEGATIVE", assets=["XRP"], confirmed_at=now - 2 * HOUR, **confirmed,
        )  # fmt: skip
        session.add_all(
            [
                news_item(
                    coindesk, "exploit", "Indodax halts withdrawals after exploit", now - 23 * HOUR,
                    impact="VERY_NEGATIVE", exchanges=["indodax"], confirmed_at=now - 22 * HOUR, **confirmed,
                ),
                news_item(
                    sec, "etf", "SEC approves spot Ether ETF options", now - 5 * HOUR,
                    impact="VERY_POSITIVE", assets=["ETH"], verification="official", confidence="high",
                ),
                suit_a,
                suit_b,
                news_item(
                    decrypt, "inflows", "Bitcoin ETF inflows top $1 billion", now - HOUR,
                    impact="POSITIVE", assets=["BTC"], confirmed_at=now - HOUR, **confirmed,
                ),
                news_item(
                    coindesk, "rumour", "Exchange reportedly freezes BTC withdrawals", now - HOUR,
                    impact="NEGATIVE", assets=["BTC"],
                ),
                news_item(
                    decrypt, "late", "SOL validators halt the network", now - 4 * HOUR,
                    impact="NEGATIVE", assets=["SOL"], confirmed_at=now + HOUR, **confirmed,
                ),
                news_item(coindesk, "opinion", "Five charts for the week", now - 30 * MINUTE, relevant=False),
                news_item(
                    coindesk, "old", "Old exploit", now - 25 * HOUR, impact="VERY_NEGATIVE", assets=["XRP"],
                    confirmed_at=now - 25 * HOUR, **confirmed,
                ),
                news_item(
                    decrypt, "later", "Later exploit", now + HOUR, impact="VERY_NEGATIVE", assets=["XRP"],
                    confirmed_at=now + HOUR, **confirmed,
                ),
            ]
        )  # fmt: skip
        await session.flush()
        suit_b.cluster_id = suit_a.id  # the head keeps cluster_id NULL: its own id is the cluster
        today = now.date()
        for days, value, label, fetched in (
            (-7, 31, "Fear", timedelta(minutes=10)),
            (-1, 40, "Fear", timedelta(minutes=10)),
            (0, 25, "Extreme Fear", 2 * HOUR),  # fetched late, at 02:00 UTC
            (1, 60, "Greed", timedelta(minutes=10)),
        ):
            day = today + timedelta(days=days)
            start = datetime.combine(day, time(0), tzinfo=UTC)
            session.add(
                FearGreedDaily(
                    day=day, value=value, classification=label, source_ts=start, fetched_at=start + fetched
                )
            )
        base = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
        rows = [
            ("BTC", base - 15 * MINUTE, 5, -0.4),
            ("BTC", base - 30 * MINUTE, 12, 1.2),
            ("BTC", base - 23 * HOUR - 45 * MINUTE, 10, 0.5),
            ("BTC", base, 100, 3.0),  # still open at ``now``: stored later
            ("BTC", base - DAY, 1000, 9.0),  # starts before now - 24 h
            ("ETH", base - 15 * MINUTE, 6, None),
            ("ETH", base - 30 * MINUTE, 4, 0.3),
            ("DOGE", base - 15 * MINUTE, 50, 2.0),  # not a run asset
        ]
        await session.execute(
            insert(community_metrics),
            [
                {
                    "bucket": bucket,
                    "asset_symbol": asset,
                    "source": "bluesky",
                    "mentions": mentions,
                    "unique_authors": mentions,
                    "z": z,
                    "observed_at": bucket + 15 * MINUTE + 30 * SECOND,
                }
                for asset, bucket, mentions, z in rows
            ],
        )


def risk_data(as_of: datetime, level: str) -> dict[str, Any]:
    """A ``risk`` observation as RUN-OBS-RISK stores it (CONTRACTS-S6S7 §1)."""
    return {
        "version": 1,
        "as_of": as_of.isoformat(),
        "report": {
            "items": [
                {
                    "code": "concentration",
                    "level": level,
                    "value": 41.2,
                    "unit": "pct",
                    "asset": "BTC",
                    "detail": {},
                },
                {
                    "code": "news_negative",
                    "level": "medium",
                    "value": 1,
                    "unit": "count",
                    "asset": "XRP",
                    "detail": {},
                },
            ],
            "scenario": {
                "shock_pct": -20.0,
                "value_exit_idr": "401234.56",
                "value_hold_idr": "405000.00",
                "liquidation_now_idr": "498765.43",
                "assumption": False,
            },
            "cost_model": "ajaib_assumed_v1",
        },
        "metrics": {},
        "scenarios": [],
        "candidates": [],
    }


async def seed_risks(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, now: datetime) -> None:
    """Risk reports of yesterday and today (06:45 WIB = 23:45 UTC the day before); today's was stored only
    10 minutes before ``now``."""
    today = datetime.combine(now.date(), time(0), tzinfo=UTC) - 15 * MINUTE
    async with sessions() as session, session.begin():
        for as_of, created, level in (
            (today - DAY, today - DAY + MINUTE, "low"),
            (today, now - 10 * MINUTE, "high"),
        ):
            session.add(
                PaperObservation(
                    run_id=run_id,
                    kind="risk",
                    as_of=as_of,
                    data=risk_data(as_of, level),
                    code_version="test",
                    created_at=created,
                )
            )


async def test_intel_queries_read_the_tables_as_at_now(sessions: async_sessionmaker[AsyncSession]) -> None:
    now = REPORT_NOW
    async with sessions() as session:
        assert await queries.intel_alive(session, now=now) is False
        assert await queries.bad_news_24h(session, asset="XRP", exchanges=[], now=now) is None
        assert await queries.news_counts(session, since=now - DAY, until=now) == queries.NewsCounts(0, 0, 0)
        assert await queries.fear_greed_latest(session, now=now) is None
        assert await queries.community_24h(session, assets=ASSETS, now=now) is None
    await seed_intel(sessions, now)

    async with sessions() as session:
        counts = await queries.news_counts(session, since=now - DAY, until=now)
        top = await queries.verified_news(session, since=now - DAY, until=now)
        every = await queries.verified_news(session, since=now - DAY, until=now, limit=10)
        xrp = await queries.verified_news(session, since=now - DAY, until=now, assets=["xrp"])
        nothing = await queries.verified_news(session, since=now - DAY, until=now, assets=[])
        later = await queries.verified_news(session, since=now - DAY, until=now + 2 * HOUR, limit=10)
        bad = {
            (asset, tuple(exchanges)): await queries.bad_news_24h(
                session, asset=asset, exchanges=exchanges, now=now
            )
            for asset, exchanges in (("XRP", []), ("BTC", []), ("BTC", ["Indodax"]), ("SOL", []), ("ETH", []))
        }
        sol_later = await queries.bad_news_24h(session, asset="SOL", exchanges=[], now=now + 2 * HOUR)
        quiet = await queries.bad_news_24h(session, asset="XRP", exchanges=[], now=now + 3 * DAY)
        alive = [
            await queries.intel_alive(session, now=moment) for moment in (now, now - HOUR, now + 2 * DAY)
        ]
        fng = {
            hour: await queries.fear_greed_latest(session, now=datetime.combine(now.date(), hour, tzinfo=UTC))
            for hour in (time(0, 30), time(1, 30), time(2, 0))
        }
        latest = await queries.fear_greed_latest(session, now=now)
        community = await queries.community_24h(session, assets=["sol", "BTC", "ETH", "BTC"], now=now)

    # Clusters: the two XRP suits are one story; "opinion" is irrelevant; "late" is confirmed after now.
    assert counts == queries.NewsCounts(items=7, relevant=6, verified=4)
    assert [item.title for item in top] == [
        "Indodax halts withdrawals after exploit",
        "SEC approves spot Ether ETF options",
        "SEC charges exchange over XRP token sales",  # the newer item of its cluster
    ]
    assert [item.sources for item in top] == [("CoinDesk",), ("SEC",), ("CoinDesk", "Decrypt")]
    assert top[2].cluster_id != top[2].id
    assert (top[1].verification, top[1].assets, top[1].first_seen_at) == (
        "official",
        ("ETH",),
        now - 5 * HOUR,
    )
    assert [item.impact for item in every] == ["VERY_NEGATIVE", "VERY_POSITIVE", "NEGATIVE", "POSITIVE"]
    assert [item.title for item in xrp] == ["SEC charges exchange over XRP token sales"]
    assert nothing == []
    # Up to two hours later: "later" is seen and "late" is confirmed; newest first within a class.
    assert [(item.impact, item.title) for item in later] == [
        ("VERY_NEGATIVE", "Later exploit"),
        ("VERY_NEGATIVE", "Indodax halts withdrawals after exploit"),
        ("VERY_POSITIVE", "SEC approves spot Ether ETF options"),
        ("NEGATIVE", "SEC charges exchange over XRP token sales"),
        ("NEGATIVE", "SOL validators halt the network"),
        ("POSITIVE", "Bitcoin ETF inflows top $1 billion"),
    ]

    assert bad == {
        ("XRP", ()): True,
        ("BTC", ()): False,  # the rumour is unverified, the inflows positive
        ("BTC", ("Indodax",)): True,  # the exploit names the exchange
        ("SOL", ()): False,  # confirmed only after now
        ("ETH", ()): False,
    }
    assert sol_later is True
    assert quiet is None  # no item in the window and no fetch: the runner is not running
    assert alive == [True, False, False]

    today = now.date()
    assert {hour: view.day if view else None for hour, view in fng.items()} == {
        time(0, 30): today - DAY,  # today's value counts from 01:00 UTC
        time(1, 30): today - DAY,  # ... and was fetched at 02:00 UTC
        time(2, 0): today,
    }
    early = fng[time(0, 30)]
    assert early is not None
    assert early.value_7d is None  # no value 7 days before yesterday
    assert latest == queries.FearGreedView(
        day=today,
        value=25,
        classification="Extreme Fear",
        source="alternative.me",
        source_ts=datetime.combine(today, time(0), tzinfo=UTC),
        fetched_at=datetime.combine(today, time(2), tzinfo=UTC),
        value_7d=31,
    )

    assert community is not None
    assert community.since == now - DAY
    assert [(row.asset, row.mentions, row.z) for row in community.assets] == [
        ("BTC", 27, -0.4),
        ("ETH", 10, None),
    ]


async def test_reports_of_a_short_run(
    sessions: async_sessionmaker[AsyncSession], markets: list[MarketRef], paper_tables: None
) -> None:
    await seed_prices(sessions, markets)
    clock = FakeClock(T0 - 5 * MINUTE)
    engine = PaperEngine(sessions, clock)
    run_id = await frozen_run(sessions, engine.code_sha256)

    async with sessions() as session:
        before = await report.status_view(session, now=clock.now())
    assert (before["run"]["status"], before["run"]["day"], before["accounts"]) == ("frozen", 0, [])

    notices: list[Notice] = []
    for moment in (
        T0 + 10 * SECOND,  # start: accounts and the initial decisions
        T0 + 2 * MINUTE + 10 * SECOND,  # initial fills, mark at T0
        T0 + 4 * HOUR + 30 * SECOND,  # decisions at T0 + 4 h: hold
        T0 + 8 * HOUR + 30 * SECOND,  # decisions at T0 + 8 h: SOL exits (X2)
        T0 + 8 * HOUR + 2 * MINUTE + 10 * SECOND,  # the exit's fill
        T0 + 9 * HOUR + 5 * MINUTE,  # marks up to T0 + 9 h
    ):
        notices += await step_at(engine, clock, moment)
    # The five initial buys are listed in the start message, not sent one by one.
    assert Counter(notice.kind for notice in notices) == {"trade": 1, "started": 1}
    sale = next(n for n in notices if n.kind == "trade" and n.data["side"] == "sell")
    assert (sale.data["asset"], sale.data["reasons"][0]) == ("SOL", "X2")
    now = clock.now()

    async with sessions() as session:
        daily = await report.daily_report(session, run_id, now=now)
        weekly = await report.weekly_report(session, run_id, now=now)
        status = await report.status_view(session, now=now)
        accounts = {account.code: account for account in await store.accounts(session, run_id)}
        last_marks = {code: (await store.equity(session, a.id))[-1] for code, a in accounts.items()}
        fills = await store.run_fills(session, run_id)
        with pytest.raises(LookupError):
            await report.daily_report(session, uuid.uuid4(), now=now)
    for data in (daily, weekly, status):
        check_json(data)
    utama_fills = [f for f in fills if f.account_id == accounts["utama"].id]
    sol_buy, sol_sell = [f for f in utama_fills if f.asset == "SOL"]

    # Daily report: the run, the accounts at the last common hour, the strategy account.
    assert (daily["run"]["status"], daily["run"]["day"], daily["run"]["days"]) == ("running", 1, 1)
    assert daily["as_of"] == (T0 + 9 * HOUR).isoformat()
    assert [a["code"] for a in daily["accounts"]] == ACCOUNT_ORDER
    for view in daily["accounts"]:
        mark = last_marks[view["code"]]
        assert view["ts"] == mark.ts.isoformat()
        assert D(view["market_value_idr"]) == mark.market_value_idr
        assert D(view["liquidation_value_idr"]) == mark.liquidation_value_idr
        assert D(view["pnl_idr"]) == mark.liquidation_value_idr - D("500000")
    values = {a["code"]: D(a["liquidation_value_idr"]) for a in daily["accounts"]}
    for view in daily["accounts"]:  # 1 + accounts worth more; equal values share a rank
        assert view["rank"] == 1 + sum(1 for value in values.values() if value > values[view["code"]])
    assert daily["rank"]["position"] == next(a["rank"] for a in daily["accounts"] if a["code"] == "utama")
    assert daily["rank"]["of"] == 8
    sleeves = {s["asset"]: s for s in daily["utama"]["sleeves"]}
    assert list(sleeves) == list(ASSETS)
    assert not sleeves["SOL"]["holding"]
    assert D(sleeves["SOL"]["cash_idr"]) == sol_sell.cash_idr
    assert all(sleeves[asset]["holding"] for asset in ("BTC", "ETH", "BNB", "XRP"))
    total = sum(D(s["market_value_idr"]) for s in sleeves.values())
    assert total == last_marks["utama"].market_value_idr

    decisions = daily["decisions"]
    assert decisions["counts"] == {"hold": 9, "enter": 5, "exit": 1, "skip": 0}
    assert (decisions["waiting"], decisions["late"]) == (0, 0)
    assert len(decisions["trades"]) == 6
    assert "SOL" in {item["asset"] for item in decisions["almost"]}
    for item in decisions["almost"]:
        assert all(r["met"] == r["total"] - 1 or r["blocked"] for r in item["rules"])
    assert len(daily["trades"]) == 6
    sold = next(row for row in daily["trades"] if row["side"] == "sell")
    assert D(sold["pnl_idr"]) == sol_sell.cash_idr - sol_buy.cash_idr < 0
    assert D(sold["costs_idr"]) == sol_sell.fee_idr + sol_sell.tax_idr + sol_sell.slippage_idr
    assert daily["benchmark_fills"] == 10

    briefing = {row["asset"]: row for row in daily["market"]["assets"]}
    assert list(briefing) == list(ASSETS)
    held = last_marks["bh_ew5"].positions
    for asset, row in briefing.items():
        assert row["price_source"] == "hourly_mark"
        assert D(row["price_idr"]) == D(held[asset]["mid_idr"])
        assert set(row["trends"]) == {"5m", "15m", "1h", "4h", "1d"}
        assert row["missing"] == []
        assert all(p["passed"] >= 3 and p["timeframe"] in ("1h", "4h", "1d") for p in row["patterns"])
    assert (briefing["SOL"]["trends"]["1d"], briefing["BTC"]["trends"]["1d"]) == ("down", "up")
    market = daily["market"]
    assert market["fear_greed"] == {"available": False}
    assert (market["news"], market["community"], market["risks"]) == (None, None, None)
    out = message(NotificationKind.PAPER_DAILY, daily, now)
    assert "Hari 1/1" in out
    assert (
        "Fear &amp; Greed: belum tersedia\n"
        "Percakapan Bluesky 24 jam: belum tersedia\n"
        "Berita terverifikasi 24 jam: belum tersedia (modul berita belum berjalan).\n"
        "Risiko utama: belum tersedia (belum ada laporan risiko hari ini).\n\n"
        "<b>Nilai akun</b>"
    ) in out

    # The S6/S7 observations: news, Fear & Greed, Bluesky buckets and the day's risk report.
    assert now == REPORT_NOW
    await seed_intel(sessions, now)
    await seed_risks(sessions, run_id, now)
    async with sessions() as session:
        observed = await report.daily_report(session, run_id, now=now)
        earlier = await report.daily_report(session, run_id, now=now - 15 * MINUTE)
    check_json(observed)
    market = observed["market"]
    assert market["fear_greed"] == {
        "available": True,
        "value": 25,
        "classification": "Extreme Fear",
        "day": now.date().isoformat(),
        "value_7d": 31,
        "source": "alternative.me",
    }
    assert (market["news"]["verified_24h"], market["news"]["relevant_24h"]) == (4, 6)
    assert market["news"]["items"] == [
        {
            "title": "Indodax halts withdrawals after exploit",
            "impact": "VERY_NEGATIVE",
            "sources": ["CoinDesk"],
            "first_seen_at": (now - 23 * HOUR).isoformat(),
            "assets": [],
            "verification": "confirmed",
        },
        {
            "title": "SEC approves spot Ether ETF options",
            "impact": "VERY_POSITIVE",
            "sources": ["SEC"],
            "first_seen_at": (now - 5 * HOUR).isoformat(),
            "assets": ["ETH"],
            "verification": "official",
        },
        {
            "title": "SEC charges exchange over XRP token sales",
            "impact": "NEGATIVE",
            "sources": ["CoinDesk", "Decrypt"],
            "first_seen_at": (now - 2 * HOUR).isoformat(),
            "assets": ["XRP"],
            "verification": "confirmed",
        },
    ]
    assert market["community"] == {
        "assets": [
            {"asset": "BTC", "mentions_24h": 27, "z": -0.4},
            {"asset": "ETH", "mentions_24h": 10, "z": None},
        ],
        "since": (now - DAY).isoformat(),
    }
    today_as_of = datetime(2026, 12, 18, 23, 45, tzinfo=UTC)  # 19 Des 06:45 WIB
    assert market["risks"] == {**risk_data(today_as_of, "high")["report"], "as_of": today_as_of.isoformat()}
    assert earlier["market"]["risks"] is None  # today's report was stored at now - 10 min; yesterday's is old
    assert earlier["market"]["fear_greed"]["value"] == 25
    out = message(NotificationKind.PAPER_DAILY, observed, now)
    assert (
        "Fear &amp; Greed: 25/100 (Extreme Fear) · 7 hari lalu 31 · sumber Alternative.me\n"
        "Percakapan Bluesky 24 jam: BTC 27 (z −0,4) · ETH 10 (z -) · data tipis, bukan sinyal\n\n"  # noqa: RUF001
        "<b>Berita terverifikasi 24 jam</b> (maks. 3 · 4 terverifikasi dari 6 relevan)\n"
        "• [sangat negatif] Indodax halts withdrawals after exploit · CoinDesk · 17:05 WIB\n"
        "• [sangat positif] SEC approves spot Ether ETF options · SEC · 11:05 WIB · ETH\n"
        "• [negatif] SEC charges exchange over XRP token sales · CoinDesk + Decrypt · 14:05 WIB · XRP\n\n"
        "<b>Risiko utama</b> (akun simulasi utama · 06:45 WIB)\n"
        "1. Konsentrasi BTC: 41,2% (tinggi)\n"
        "2. Berita negatif XRP: 1 (sedang)\n"
        "Skenario −20% (beta ke BTC): jika keluar Rp401.235 · jika tahan Rp405.000 · "  # noqa: RUF001
        "biaya asumsi ajaib_assumed_v1\n\n"
        "<b>Nilai akun</b>"
    ) in out

    # Weekly report.
    trips = weekly["round_trips"]
    assert (trips["count"], trips["wins"], trips["losses"], trips["open_legs"]) == (1, 0, 1, 4)
    assert trips["wilson_hi_pct"] == pytest.approx(79.345, abs=0.001)
    assert D(trips["total_pnl_idr"]) == sol_sell.cash_idr - sol_buy.cash_idr
    costs = weekly["costs"]
    assert D(costs["all"]["fee_idr"]) == sum(f.fee_idr for f in fills)
    assert D(costs["all"]["tax_idr"]) == sum(f.tax_idr for f in fills) == sol_sell.tax_idr
    assert D(costs["all"]["slippage_idr"]) == sum(f.slippage_idr for f in fills)
    strategy = costs["utama_strategy"]
    assert D(strategy["total_idr"]) == sol_sell.fee_idr + sol_sell.tax_idr + sol_sell.slippage_idr
    assert (strategy["fills_per_sleeve"], strategy["max_fills_per_sleeve"]) == ({"SOL": 1}, 1)
    comparison = {row["asset"]: row for row in weekly["sleeves"]}
    sol = comparison["SOL"]
    assert D(sol["difference_idr"]) == D(sol["utama_idr"]) - D(sol["benchmark_idr"])
    assert D(sol["utama_idr"]) == sol_sell.cash_idr
    assert all(D(comparison[a]["difference_idr"]) == 0 for a in ("BTC", "ETH", "BNB", "XRP"))
    [exit_row] = weekly["exits"]
    assert (exit_row["asset"], exit_row["exit_time"]) == ("SOL", sol_sell.fill_time.isoformat())
    assert exit_row["changes_pct"] == {"24h": None, "72h": None, "7d": None, "end": None}
    assert weekly["whipsaws"] == 0
    coverage = weekly["coverage"]
    assert (coverage["scheduled"], coverage["due"], coverage["on_time"], coverage["pct"]) == (
        15,
        15,
        15,
        100.0,
    )
    quality = weekly["data_quality"]
    assert [row["market"] for row in quality["candles_1m"]] == [*ASSETS, "USDTIDR"]
    assert {row["pct"] for row in quality["candles_1m"]} == {100.0}
    spreads = {row["asset"]: row for row in quality["idx_vs_busd"]}
    assert spreads["BTC"]["samples"] == 9  # marks T0 + 1 h to T0 + 9 h; nothing held at T0
    assert spreads["BTC"]["median_pct"] == pytest.approx(0.2, abs=1e-6)
    assert spreads["ETH"]["samples"] == 0
    assert set(quality["missing_marks"].values()) == {0}
    assert (quality["incidents"], quality["fill_cancelled"]) == (0, 0)
    assert weekly["accounting"]["problems"] == []
    assert weekly["accounting"]["checked"] == 16  # 5 + 5 sleeves, 5 single-asset benchmarks, kas
    assert weekly["look_ahead"] == {
        "decisions": 25,
        "cutoff_after_decision": 0,
        "fills_not_after_processing": 0,
    }
    for view in weekly["accounts"]:
        assert view["drawdown_market"] is not None
        assert view["sharpe"] is None  # fewer than 20 daily returns
    message(NotificationKind.PAPER_WEEKLY, weekly, now)

    # /paper
    assert status["run"]["id"] == str(run_id)
    assert len(status["accounts"]) == 8
    assert [d["decision_time"] for d in status["recent_decisions"]] == [(T0 + 8 * HOUR).isoformat()] * 5
    assert {d["asset"]: d["action"] for d in status["recent_decisions"]}["SOL"] == "exit"
    message(NotificationKind.REPLY_PAPER, status, now)

    # Closing and the final report.
    closing = await step_at(engine, clock, T_END + 3 * MINUTE)
    assert [notice.kind for notice in closing] == ["closed"]
    end = clock.now()
    all_passed = {f"H{n}": True for n in range(1, 8)}
    async with sessions() as session:
        final = await report.weekly_report(session, run_id, now=end)
        markdown = await report.final_report_markdown(session, run_id, now=end)
        checked = await report.final_report_markdown(session, run_id, now=end, checks=all_passed)
        utama_end = (await store.equity(session, accounts["utama"].id))[-1]
    assert final["run"]["status"] == "closed"
    assert final["exits"][0]["changes_pct"]["end"] is not None
    assert markdown.startswith("# Laporan akhir paper trading 30 hari\n")
    assert SIMULATION_LABEL in markdown
    for number in range(1, 16):
        assert f"\n## {number}. " in markdown, number
    assert money(utama_end.liquidation_value_idr) in markdown
    assert "**BELUM DITENTUKAN**" in markdown
    assert (
        "status paling tinggi INSUFFICIENT EVIDENCE" in markdown
        or "paling tinggi INSUFFICIENT EVIDENCE" in markdown
    )
    gates = {
        line.split(" | ")[0].strip("| "): line for line in markdown.splitlines() if line.startswith("| ")
    }
    assert gates["H1 Akuntansi"].endswith("| belum dihitung |")
    assert gates["E1 Periode penuh"].endswith("| gagal |")  # 0.5 days instead of 30
    assert gates["E2 Cakupan keputusan"].endswith("| lulus |")
    assert gates["Q4 Berita"].endswith("| tidak terukur |")
    assert "Dari 1 round trip ditutup (0 menang)" in markdown
    assert "Sharpe tidak terukur: belum ada return harian." in markdown
    assert "**INSUFFICIENT EVIDENCE**" in checked
    assert "BELUM DITENTUKAN" not in checked


async def test_paper_command_through_the_bot(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, paper_tables: None
) -> None:
    from tests.integration.test_portfolio_flow import Bot

    clock = FakeClock(T0 - timedelta(days=1))
    bot = Bot(sessions, redis_client, clock)
    reply = await bot.send("/paper")
    assert reply.kind is NotificationKind.REPLY_PAPER
    assert reply.category is NotificationCategory.REPLY
    assert reply.data["run"] is None
    assert "Belum ada run paper trading" in render(reply, produced_at=clock.now())

    run_id = await frozen_run(sessions, "code-sha")
    async with sessions() as session:
        events = (await session.execute(select(func.count()).select_from(PaperEvent))).scalar_one()
    reply = await bot.send("/paper")
    assert reply.data["run"]["id"] == str(run_id)
    assert reply.data["run"]["status"] == "frozen"
    out = render(reply, produced_at=clock.now())
    assert "dibekukan, menunggu T0" in out
    assert out.endswith("Akun simulasi dibuat saat T0.")
    async with sessions() as session:
        run = await session.get(PaperRun, run_id)
        assert run is not None
        assert run.status == "frozen"  # read only
        assert (await session.execute(select(func.count()).select_from(PaperEvent))).scalar_one() == events

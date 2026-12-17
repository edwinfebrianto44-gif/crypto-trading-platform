"""Risk agent runtime (M7) against the database: a held position, stored candles and prices, one row per
level change (dedupe on restart), shadow requests, INSUFFICIENT data, the reminder and the 4 h precision."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.bus import StreamPublisher
from app.core.clock import FakeClock
from app.core.config import RiskSettings
from app.market.timeframes import Timeframe, floor_open_time, last_closed_open_time
from app.models import BotState, FxRate, Portfolio, PortfolioAlert
from app.notifier.analysis_templates import ANALYSIS_RENDERERS
from app.notifier.messages import NotificationKind, NotificationRequest, Priority
from app.repositories.market import MarketRef, dt_to_ms, ms_to_dt
from app.risk.commands import replay_events, replay_report
from app.risk.levels import RiskLevel
from app.risk.runner import RiskRunner, evaluate
from app.ta.levels import Level, LevelSet
from tests.integration.test_bot_flow import outbox
from tests.integration.test_portfolio_flow import Bot

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 16, 7, 30, tzinfo=UTC)  # 14:30 WIB
RATE = 16000
SPOT = 100.25
HOUR = timedelta(hours=1)


class FakeLevels:
    """levels_for with supports at 95 and 85 USDT (2 touches) and a resistance at 105."""

    def __init__(self) -> None:
        self.price = 100.0
        self.calls = 0

    async def __call__(self, session: AsyncSession, market: MarketRef, now: datetime) -> LevelSet | None:
        self.calls += 1
        levels = (
            Level(85.0, "support", 2, 1.0, ("swing_1h",), 0),
            Level(95.0, "support", 2, 1.0, ("swing_1h",), 0),
            Level(105.0, "resistance", 1, 1.0, ("pivot_r1",), 0),
        )
        return LevelSet(self.price, 1.0, None, None, levels[2], None, None, None, levels)


async def no_levels(session: AsyncSession, market: MarketRef, now: datetime) -> LevelSet | None:
    return None


async def insert_candles(
    sessions: async_sessionmaker[AsyncSession],
    exchange: str,
    symbol: str,
    timeframe: Timeframe,
    rows: list[dict[str, Any]],
) -> None:
    async with sessions() as session, session.begin():
        market_id = (
            await session.execute(
                text("SELECT id FROM markets WHERE exchange = :e AND exchange_symbol = :s"),
                {"e": exchange, "s": symbol},
            )
        ).scalar_one()
        duration = timedelta(milliseconds=timeframe.duration_ms)
        await session.execute(
            text(
                "INSERT INTO candles (market_id, timeframe, open_time, close_time, open, high, low, close, "
                "volume, quote_volume, taker_buy_quote, source) VALUES (:m, :tf, :o, :ct, :open, :high, "
                ":low, :close, :volume, :qv, :tbq, 'rest')"
            ),
            [
                {
                    "m": market_id,
                    "tf": timeframe.value,
                    "o": row["open_time"],
                    "ct": row["open_time"] + duration,
                    "open": row["open"],
                    "high": row["high"],
                    "low": row["low"],
                    "close": row["close"],
                    "volume": row.get("volume", 10.0),
                    "qv": row.get("qv"),
                    "tbq": row.get("tbq"),
                }
                for row in rows
            ],
        )


def bar(
    open_time: datetime,
    open_: float,
    close: float,
    *,
    volume: float = 10.0,
    sell: float = 0.5,
    taker: bool = True,
    low: float | None = None,
) -> dict[str, Any]:
    quote = volume * close
    return {
        "open_time": open_time,
        "open": open_,
        "high": max(open_, close) + 0.5,
        "low": min(low, open_, close) if low is not None else min(open_, close) - 0.5,
        "close": close,
        "volume": volume,
        "qv": quote if taker else None,
        "tbq": quote * (1 - sell) if taker else None,
    }


def rising(
    last_open: datetime,
    step: timedelta,
    count: int,
    start: float,
    end: float,
    wiggle: float,
    *,
    taker: bool = True,
) -> list[dict[str, Any]]:
    rows = []
    previous = start
    for i in range(count):
        close = start + (end - start) * i / (count - 1) + wiggle * math.sin(i)
        rows.append(bar(last_open - (count - 1 - i) * step, previous, close, taker=taker))
        previous = close
    return rows


async def history(
    sessions: async_sessionmaker[AsyncSession], asset: str, now: datetime, *, taker: bool = True
) -> float:
    """600 1h, 300 4h and 31 1d closed candles rising to about 100 USDT; returns the last 1h close."""
    ms = dt_to_ms(now)
    h1 = rising(ms_to_dt(last_closed_open_time(ms, Timeframe.H1)), HOUR, 600, 80, 100, 0.3, taker=taker)
    h4 = rising(ms_to_dt(last_closed_open_time(ms, Timeframe.H4)), 4 * HOUR, 300, 60, 100, 0.5, taker=taker)
    d1 = rising(ms_to_dt(last_closed_open_time(ms, Timeframe.D1)), 24 * HOUR, 31, 70, 100, 1.0, taker=taker)
    for timeframe, rows in ((Timeframe.H1, h1), (Timeframe.H4, h4), (Timeframe.D1, d1)):
        await insert_candles(sessions, "binance", f"{asset}USDT", timeframe, rows)
    return float(h1[-1]["close"])


async def prices(sessions: async_sessionmaker[AsyncSession], asset: str, usdt: float, now: datetime) -> None:
    """Fresh 1m candles: Binance (BUSD reference) and Indodax (IDX) at the same IDR price, and USDT/IDR."""
    minute = ms_to_dt(floor_open_time(dt_to_ms(now), Timeframe.M1) - 60_000)
    await insert_candles(
        sessions, "binance", f"{asset}USDT", Timeframe.M1, [bar(minute, usdt, usdt, taker=False)]
    )
    idr = usdt * RATE
    await insert_candles(
        sessions, "indodax", f"{asset}IDR", Timeframe.M1, [bar(minute, idr, idr, taker=False)]
    )
    async with sessions() as session, session.begin():
        session.add(
            FxRate(
                observed_at=now - timedelta(seconds=30), pair="USDT/IDR", source="binance", rate=Decimal(RATE)
            )
        )


async def alerts(sessions: async_sessionmaker[AsyncSession]) -> list[PortfolioAlert]:
    async with sessions() as session:
        query = select(PortfolioAlert).order_by(PortfolioAlert.evaluated_at, PortfolioAlert.created_at)
        return list((await session.execute(query)).scalars())


async def risk_requests(redis: Redis) -> list[NotificationRequest]:
    kinds = {NotificationKind.RISK_LEVEL_CHANGED.value, NotificationKind.RISK_REMINDER.value}
    return [
        NotificationRequest.model_validate(e.payload)
        for e in await outbox(redis)
        if e.payload.get("kind") in kinds
    ]


def rendered(request: NotificationRequest, now: datetime) -> str:
    return "\n".join(ANALYSIS_RENDERERS[request.kind](request.data, now))


def runner(
    sessions: async_sessionmaker[AsyncSession], redis: Redis, clock: FakeClock, levels: Any
) -> RiskRunner:
    return RiskRunner(sessions, redis, StreamPublisher(redis), clock, RiskSettings(), levels)


async def held_btc(
    sessions: async_sessionmaker[AsyncSession], redis: Redis, clock: FakeClock
) -> tuple[Bot, float]:
    """BTC held at 1.6M IDR per BTC (quantity 1), with candles and fresh prices; returns the USDT price."""
    bot = Bot(sessions, redis, clock)
    await bot.send("/beli BTC 1600000 qty=1")
    last = await history(sessions, "BTC", clock.now())
    # 100.25 is exact in binary, so k = IDR price / USDT price is exactly the rate.
    await prices(sessions, "BTC", SPOT, clock.now())
    return bot, last


async def test_level_change_is_recorded_once_and_requested_in_shadow(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: Any
) -> None:
    clock = FakeClock(T0)
    levels = FakeLevels()
    _, last = await held_btc(sessions, redis_client, clock)

    assert await runner(sessions, redis_client, clock, levels).run_once() == 1
    [first] = await alerts(sessions)
    assert (first.kind, first.level, first.previous_level, first.status) == (
        "risk_level",
        "NORMAL",
        None,
        "recorded",
    )
    assert first.rules_version == 1
    assert len(first.checklist) == 10
    assert len(first.scenarios) == 4
    assert first.price_refs["k"] == "16000"
    assert first.price_refs["k_source"] == "busd"
    assert await risk_requests(redis_client) == []  # NORMAL is stored only
    assert levels.calls == 1

    # A light check in the same hour (fresh runner, as after a restart) changes nothing.
    assert await runner(sessions, redis_client, clock, levels).run_once() == 0
    assert levels.calls == 1

    # The next 1h candle falls through S1 (95) on heavy selling: the stored Bearish level breaks.
    clock.advance(3600)
    levels.price = 90.0
    drop = ms_to_dt(last_closed_open_time(dt_to_ms(clock.now()), Timeframe.H1))
    await insert_candles(
        sessions, "binance", "BTCUSDT", Timeframe.H1, [bar(drop, last, 90.0, volume=30.0, sell=0.8)]
    )
    await prices(sessions, "BTC", 90.0, clock.now())
    assert await runner(sessions, redis_client, clock, levels).run_once() == 1
    second = (await alerts(sessions))[-1]
    assert (second.kind, second.level, second.previous_level, second.status) == (
        "risk_level",
        "HIGH",
        "NORMAL",
        "notified",
    )
    answers = {item["code"]: item["answer"] for item in second.checklist}
    assert answers["candle_close_drop"] == answers["selling_pressure"] == answers["risk_off"] == "yes"
    assert answers["verified_bad_news"] == answers["liquidity_worse"] == "unknown"
    [request] = await risk_requests(redis_client)
    assert request.kind is NotificationKind.RISK_LEVEL_CHANGED
    assert request.priority is Priority.P1
    assert (request.dedupe_key, request.group_key, request.level_rank) == ("risk:BTC", "risk:BTC", 3)
    assert request.shadow is None  # the orchestrator keeps it in shadow unless NOTIFY_PUSH_KINDS lists it
    assert (request.data["level"], request.data["previous_level"]) == ("HIGH", "NORMAL")
    assert request.data["level_since"] == clock.now().isoformat()
    message = rendered(request, clock.now())
    assert "HIGH RISK" in message
    assert "Bukan perintah jual" in message
    assert "jual sekarang" not in message.lower()

    # Restart: the same pass again stores nothing and publishes nothing.
    assert await runner(sessions, redis_client, clock, levels).run_once() == 0
    assert len(await alerts(sessions)) == 2
    assert len(await risk_requests(redis_client)) == 1
    async with sessions() as session:
        stored = await session.scalar(select(BotState.value).where(BotState.key == "risk:state:utama:BTC"))
    assert stored is not None
    assert stored["level"] == "HIGH"


async def test_reminder_after_24_hours_and_precision_after_4_hours(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: Any
) -> None:
    clock = FakeClock(T0)
    levels = FakeLevels()
    _, last = await held_btc(sessions, redis_client, clock)
    await runner(sessions, redis_client, clock, levels).run_once()
    clock.advance(3600)
    alerted_at = clock.now()
    levels.price = 90.0
    drop = ms_to_dt(last_closed_open_time(dt_to_ms(alerted_at), Timeframe.H1))
    rows = [bar(drop, last, 90.0, volume=30.0, sell=0.8)]
    await insert_candles(sessions, "binance", "BTCUSDT", Timeframe.H1, rows)
    await prices(sessions, "BTC", 90.0, alerted_at)
    assert await runner(sessions, redis_client, clock, levels).run_once() == 1
    after = []
    for hour, (close, low) in enumerate(((88.0, 87.5), (81.0, 80.0), (83.0, 82.5), (85.0, 84.5)), start=1):
        after.append(bar(drop + hour * HOUR, (after or rows)[-1]["close"], close, low=low))
    await insert_candles(sessions, "binance", "BTCUSDT", Timeframe.H1, after)

    clock.advance(24 * 3600 + 60)
    levels.price = 85.0
    await prices(sessions, "BTC", 85.0, clock.now())
    await runner(sessions, redis_client, clock, levels).run_once()
    reminders = [r for r in await risk_requests(redis_client) if r.kind is NotificationKind.RISK_REMINDER]
    assert len(reminders) == 1
    [reminder] = reminders
    assert reminder.priority is Priority.P2
    assert reminder.dedupe_key == "remind:BTC:2026-12-17"
    assert reminder.data["level_since"] == alerted_at.isoformat()
    message = rendered(reminder, clock.now())
    assert "/catat BTC" in message
    assert "jual sekarang" not in message.lower()

    high = next(a for a in await alerts(sessions) if a.level == "HIGH")
    assert high.outcome_4h is not None
    assert high.outcome_4h["fell_further"] is True
    assert high.outcome_4h["candles"] == 4
    assert high.outcome_4h["low_idr"] == "1280000"

    # Once per WIB day: another pass the same day sends no second reminder.
    clock.advance(60)
    await prices(sessions, "BTC", 85.0, clock.now())
    await runner(sessions, redis_client, clock, levels).run_once()
    assert (
        len([r for r in await risk_requests(redis_client) if r.kind is NotificationKind.RISK_REMINDER]) == 1
    )


async def test_missing_data_is_insufficient_and_stored_only(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: Any
) -> None:
    clock = FakeClock(T0)
    bot = Bot(sessions, redis_client, clock)
    await bot.send("/beli SOL 50000 qty=1")  # no candles and no prices at all
    await bot.send("/beli ETH 1600000 qty=1")  # candles without taker data, no supports, no book, no news
    await history(sessions, "BTC", clock.now())  # the benchmark of question 6
    await history(sessions, "ETH", clock.now(), taker=False)
    await prices(sessions, "ETH", SPOT, clock.now())

    assert await runner(sessions, redis_client, clock, no_levels).run_once() == 2
    rows = {row.asset_symbol: row for row in await alerts(sessions)}
    assert {(row.kind, row.level, row.status) for row in rows.values()} == {
        ("data_gap", "INSUFFICIENT", "recorded")
    }
    assert rows["SOL"].checklist == []  # the gate failed: no question was evaluated
    assert await risk_requests(redis_client) == []

    async with sessions() as session:
        portfolio = (await session.execute(select(Portfolio).where(Portfolio.code == "utama"))).scalar_one()
        sol = await evaluate(session, portfolio, "SOL", now=clock.now(), full=True, levels_for=no_levels)
        eth = await evaluate(session, portfolio, "ETH", now=clock.now(), full=True, levels_for=no_levels)
    assert sol.gate.missing == ("price_missing", "warmup", "warmup_4h")
    assert eth.gate.ok
    assert eth.data["unknown_questions"] == [  # type: ignore[typeddict-item]
        "support_break",
        "selling_pressure",
        "verified_bad_news",
        "liquidity_worse",
    ]
    request = NotificationRequest(kind=NotificationKind.RISK_LEVEL_CHANGED, data=dict(eth.data))
    message = rendered(request, clock.now())
    assert "BELUM CUKUP BUKTI" in message
    assert "pertanyaan 2: support terverifikasi belum ada" in message
    assert "Tidak ada peringatan penurunan yang bisa disimpulkan dari data ini." in message
    assert "jual sekarang" not in message.lower()
    assert Decimal(rows["ETH"].price_refs["k"]) == RATE


async def test_replay_over_stored_candles_prints_counts_per_day_and_samples(
    sessions: async_sessionmaker[AsyncSession], redis_client: Redis, markets: Any
) -> None:
    clock = FakeClock(T0)
    _, last = await held_btc(sessions, redis_client, clock)
    clock.advance(3600)
    drop = ms_to_dt(last_closed_open_time(dt_to_ms(clock.now()), Timeframe.H1))
    await insert_candles(
        sessions, "binance", "BTCUSDT", Timeframe.H1, [bar(drop, last, 90.0, volume=30.0, sell=0.8)]
    )
    async with sessions() as session:
        events = await replay_events(session, end=clock.now(), days=1, assets=["BTC"])
    assert events, "the first replayed hour sets a level"
    assert events[0].trigger == "level"
    assert events[0].previous is None
    assert events[-1].at == clock.now().replace(minute=0, second=0)
    assert events[-1].level in (RiskLevel.HIGH, RiskLevel.CRITICAL)  # the close broke the Bearish level
    lines = replay_report(events)
    assert lines[0] == "day (WIB)   P0  P1  P2  stored"
    assert any(line.startswith("2026-12-16") for line in lines)
    assert any("BTC" in line and "->" in line for line in lines)
    assert await risk_requests(redis_client) == []  # the replay sends nothing

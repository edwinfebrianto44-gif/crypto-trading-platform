"""USDT/IDR feed for paper trading, without I/O: settings, the monitoring default and the ``fx_sync`` wiring
(market creation with retry, 1m first, heartbeat only after new 1m candles, poll schedule)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, NoReturn

import pytest

from app.core.clock import FakeClock
from app.core.config import IngestorSettings, NotifierSettings, load_settings
from app.core.resilience.watchdog import Watchdog
from app.market.sync import SyncResult
from app.market.timeframes import Timeframe
from app.repositories.market import FX_SYMBOL, MarketRef
from app.services import ingestor
from app.services.ingestor import BOOK_SOURCE, FX_SOURCE, FX_SOURCE_KEY, IDR_SOURCE, SOURCE, IngestorService

NOW = datetime(2026, 12, 8, 12, 30, 20, tzinfo=UTC)
FX = MarketRef(market_id=42, asset="USDT", exchange_symbol=FX_SYMBOL)
# Rounds start five seconds after the minute: from 12:30:20 the next one is at 12:31:05.
NEXT_ROUND_S = 45.0


class FakeSession:
    """Stands in for both ``session_factory()`` and ``session.begin()``."""

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self


class FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    async def hset(self, key: str, mapping: dict[str, str]) -> int:
        self.hashes.setdefault(key, {}).update(mapping)
        return len(mapping)


class FakeSync:
    """Stands in for CandleSync: records each series and reports ``fetched`` new candles for it."""

    def __init__(self, fetched: dict[Timeframe, int], calls: list[tuple[MarketRef, Timeframe]]) -> None:
        self.fetched = fetched
        self.calls = calls
        self.on_progress: Callable[[], None] = lambda: None

    async def sync(self, market: MarketRef, timeframe: Timeframe) -> SyncResult:
        self.calls.append((market, timeframe))
        self.on_progress()
        return SyncResult(fetched=self.fetched.get(timeframe, 0), requests=1)


def make_ctx(session_factory: Callable[[], FakeSession] = FakeSession) -> SimpleNamespace:
    clock = FakeClock(NOW)
    return SimpleNamespace(
        session_factory=session_factory,
        redis=FakeRedis(),
        clock=clock,
        watchdog=Watchdog(clock),
        stopping=asyncio.Event(),
    )


@pytest.fixture
def ensured(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Replaces the database write; returns the sessions it was called with."""
    sessions: list[object] = []

    async def fake_ensure(session: object) -> MarketRef:
        sessions.append(session)
        return FX

    monkeypatch.setattr(ingestor, "ensure_fx_market", fake_ensure)
    return sessions


def test_fx_feed_is_on_by_default_and_can_be_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INGEST_FX_ENABLED", raising=False)
    assert load_settings(IngestorSettings).fx_enabled is True
    monkeypatch.setenv("INGEST_FX_ENABLED", "false")
    assert load_settings(IngestorSettings).fx_enabled is False


def test_every_ingestor_data_source_is_monitored_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTIFY_MONITORED_SOURCES", raising=False)
    assert {SOURCE, BOOK_SOURCE, IDR_SOURCE, FX_SOURCE} <= set(load_settings(NotifierSettings).sources)
    assert FX_SOURCE_KEY == "src:binance.fx"


@pytest.mark.parametrize(
    ("fetched", "heartbeat"),
    [
        (
            {Timeframe.M1: 3, Timeframe.H1: 1},
            {"ts": f"{NOW.timestamp():.3f}", "last_market": FX_SYMBOL},
        ),
        ({Timeframe.H1: 1, Timeframe.D1: 1}, None),  # no new 1m candle: the feed did not move
    ],
)
async def test_fx_loop_syncs_1m_first_and_beats_only_after_new_1m_candles(
    monkeypatch: pytest.MonkeyPatch,
    ensured: list[object],
    fetched: dict[Timeframe, int],
    heartbeat: dict[str, str] | None,
) -> None:
    ctx = make_ctx()
    rest = object()
    built: list[dict[str, Any]] = []
    calls: list[tuple[MarketRef, Timeframe]] = []
    waited: list[float] = []

    def make_sync(**kwargs: Any) -> FakeSync:
        built.append(kwargs)
        return FakeSync(fetched, calls)

    async def stop_after_round(*events: asyncio.Event, timeout: float) -> None:
        waited.append(timeout)
        ctx.stopping.set()

    monkeypatch.setattr(ingestor, "CandleSync", make_sync)
    monkeypatch.setattr(ingestor, "_wait_any", stop_after_round)
    await IngestorService(IngestorSettings())._fx_loop(ctx, rest)  # type: ignore[arg-type]

    assert len(ensured) == 1
    # The REST client passed in is the shared one, so the weight bucket and circuit breaker are shared too.
    assert built == [{"rest": rest, "sessions": ctx.session_factory, "clock": ctx.clock}]
    assert calls == [(FX, Timeframe.M1), (FX, Timeframe.H1), (FX, Timeframe.D1)]
    assert ctx.redis.hashes.get(FX_SOURCE_KEY) == heartbeat
    assert waited == [pytest.approx(NEXT_ROUND_S)]
    assert ctx.watchdog.registered() == []


async def test_market_creation_is_retried_while_the_database_fails(
    monkeypatch: pytest.MonkeyPatch, ensured: list[object]
) -> None:
    attempts: list[int] = []

    def flaky_sessions() -> FakeSession:
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise ConnectionRefusedError("database is starting")
        return FakeSession()

    waited: list[float] = []

    async def no_wait(*events: asyncio.Event, timeout: float) -> None:
        waited.append(timeout)

    monkeypatch.setattr(ingestor, "_wait_any", no_wait)
    ctx = make_ctx(flaky_sessions)
    assert await IngestorService(IngestorSettings())._ensure_fx_market(ctx) == FX  # type: ignore[arg-type]
    assert len(attempts) == 2
    assert len(ensured) == 1
    assert waited == [pytest.approx(NEXT_ROUND_S)]  # the retry follows the poll schedule
    assert ctx.watchdog.registered() == []


async def test_fx_loop_ends_without_polling_when_stopped_before_the_market_exists(
    monkeypatch: pytest.MonkeyPatch, ensured: list[object]
) -> None:
    def broken_sessions() -> FakeSession:
        raise ConnectionRefusedError("database is down")

    def no_sync(**kwargs: Any) -> NoReturn:
        pytest.fail("nothing may be synced before the market exists")

    ctx = make_ctx(broken_sessions)

    async def stop(*events: asyncio.Event, timeout: float) -> None:
        ctx.stopping.set()

    monkeypatch.setattr(ingestor, "_wait_any", stop)
    monkeypatch.setattr(ingestor, "CandleSync", no_sync)
    await IngestorService(IngestorSettings())._fx_loop(ctx, object())  # type: ignore[arg-type]
    assert ensured == []
    assert ctx.watchdog.registered() == []

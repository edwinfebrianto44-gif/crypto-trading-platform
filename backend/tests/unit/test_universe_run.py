"""WP-UNIVERSE-RUN without a database: Binance discovery endpoints, the ingestor's watchlist reload (off by
default: no extra query, no restart), the router entry for /watchlist and the scanner input mapping."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.connectors.binance.rest import (
    BOOK_TICKER_ALL_WEIGHT,
    EXCHANGE_INFO_WEIGHT,
    TICKER_24HR_ALL_WEIGHT,
    BinanceRequestError,
    BinanceRestClient,
    is_binance_failure,
)
from app.core.clock import FakeClock, SystemClock
from app.core.config import IngestorSettings, OpportunitySettings, UniverseSettings
from app.core.resilience.circuit_breaker import CircuitBreaker, InMemoryCircuitStore
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.opportunity.runner import primary_price, reference_levels, setup_input
from app.opportunity.scanner import eligible, plan
from app.portfolio.prices import Price
from app.repositories.market import MarketRef
from app.services import ingestor as ingestor_module
from app.services.ingestor import IngestorService, _until_wib
from app.ta.engine_core import TaSignal
from app.ta.paper import AJAIB_ASSUMED
from app.telegram.router import BOT_COMMANDS, PORTFOLIO_COMMANDS
from app.universe import runner as universe_runner
from app.universe.discovery import first_open_from_klines
from app.universe.filters import load_rules
from app.universe.runner import UniverseDiscovery
from tests.unit import test_universe_discovery as discovery_fixtures

# --- Binance discovery endpoints ------------------------------------------------------------------------


class Spent:
    def __init__(self) -> None:
        self.weights: list[int] = []


def make_rest(handler: Callable[[httpx.Request], httpx.Response]) -> tuple[BinanceRestClient, Spent]:
    clock = SystemClock()
    spent = Spent()
    bucket = TokenBucket(
        "w", InMemoryBucketStore(), TokenBucketConfig(capacity=200, refill_per_s=1), clock=clock
    )
    original = bucket.acquire

    async def acquire(weight: int, **kwargs: Any) -> Any:
        spent.weights.append(weight)
        return await original(weight, **kwargs)

    bucket.acquire = acquire  # type: ignore[method-assign,assignment]
    breaker = CircuitBreaker("b", InMemoryCircuitStore(), clock=clock, is_failure=is_binance_failure)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return BinanceRestClient(
        http, base_url="https://example.test", weight_bucket=bucket, breaker=breaker
    ), spent


async def test_all_symbol_endpoints_return_the_body_and_spend_their_weight() -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={"path": request.url.path})

    rest, spent = make_rest(handler)
    assert await rest.exchange_info() == {"path": "/api/v3/exchangeInfo"}
    assert await rest.ticker_24hr() == {"path": "/api/v3/ticker/24hr"}
    assert await rest.book_ticker() == {"path": "/api/v3/ticker/bookTicker"}
    assert seen == [
        ("/api/v3/exchangeInfo", {}),
        ("/api/v3/ticker/24hr", {}),
        ("/api/v3/ticker/bookTicker", {}),
    ]
    assert (
        spent.weights == [EXCHANGE_INFO_WEIGHT, TICKER_24HR_ALL_WEIGHT, BOOK_TICKER_ALL_WEIGHT] == [20, 80, 4]
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [([[1_502_928_000_000, "1", "2", "0.5", "1.5", "10"]], 1_502_928_000_000), ([], None)],
)
async def test_first_daily_open(body: Any, expected: int | None) -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/klines"
        seen.append(dict(request.url.params))
        return httpx.Response(200, json=body)

    rest, spent = make_rest(handler)
    assert await rest.first_daily_open("BTCUSDT") == expected
    assert seen == [{"symbol": "BTCUSDT", "interval": "1d", "startTime": "0", "limit": "1"}]
    assert spent.weights == [2]


async def test_first_daily_open_rejects_a_row_without_open_time() -> None:
    rest, _ = make_rest(lambda request: httpx.Response(200, json=[["x"]]))
    with pytest.raises(BinanceRequestError):
        await rest.first_daily_open("BTCUSDT")


# --- ingestor: watchlist reload ---------------------------------------------------------------------------

BTC = MarketRef(1, "BTC", "BTCUSDT")
ETH = MarketRef(2, "ETH", "ETHUSDT")
BTC_IDR = MarketRef(3, "BTC", "BTCIDR")
LOOPS = (
    "_sync_loop",
    "_writer_loop",
    "_fx_loop",
    "_stream_loop",
    "_book_stream_loop",
    "_book_sample_loop",
    "_depth_loop",
    "_price_check_loop",
    "_idr_loop",
    "_discovery_loop",
)


class Watchdog:
    def register(self, name: str, max_silence_s: float) -> None: ...
    def beat(self, name: str) -> None: ...
    def unregister(self, name: str) -> None: ...


class Harness:
    """Every ingestor loop replaced by a recorder; the database calls of ``run`` are counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, versions: list[str] | None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.queries: list[str] = []
        self.markets = {"binance": [BTC], "indodax": [BTC_IDR]}
        self.versions = versions
        for name in LOOPS:
            monkeypatch.setattr(IngestorService, name, self._recorder(name))
        monkeypatch.setattr(ingestor_module, "active_markets", self._active_markets)
        monkeypatch.setattr(ingestor_module, "coingecko_ids", self._coingecko_ids)
        monkeypatch.setattr(ingestor_module, "watchlist_version", self._version)
        monkeypatch.setattr(ingestor_module, "PriceChecker", lambda **kwargs: SimpleNamespace(**kwargs))

    def _recorder(self, name: str) -> Any:
        async def loop(service: IngestorService, ctx: Any, *args: Any, **kwargs: Any) -> None:
            self.calls.append((name, args))
            await ctx.stopping.wait()

        return loop

    async def _active_markets(self, session: Any, exchange: str) -> list[MarketRef]:
        self.queries.append(f"active_markets:{exchange}")
        return list(self.markets[exchange])

    async def _coingecko_ids(self, session: Any) -> dict[str, str]:
        self.queries.append("coingecko_ids")
        return {}

    async def _version(self, session: Any) -> str:
        self.queries.append("watchlist_version")
        if self.versions is None:
            raise AssertionError("watchlist_version must not be called with UNIVERSE_ENABLED=false")
        return self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]

    def started(self, name: str) -> list[tuple[Any, ...]]:
        return [args for loop, args in self.calls if loop == name]

    async def run(self, service: IngestorService, *, seconds: float, during: Any = None) -> None:
        @asynccontextmanager
        async def session() -> AsyncIterator[object]:
            yield object()

        ctx = SimpleNamespace(
            session_factory=session,
            redis=SimpleNamespace(register_script=lambda script: None),
            clock=SystemClock(),
            watchdog=Watchdog(),
            stopping=asyncio.Event(),
            settings=SimpleNamespace(
                runtime=SimpleNamespace(watchdog_max_silence_s=120.0, watchlist_file=Path("unused.yaml"))
            ),
            publisher=None,
            service_name="ingestor",
        )
        task = asyncio.create_task(service.run(ctx))  # type: ignore[arg-type]
        await asyncio.sleep(seconds / 2)
        if during is not None:
            during()
        await asyncio.sleep(seconds / 2)
        ctx.stopping.set()
        await asyncio.wait_for(task, timeout=5)


def fast(enabled: bool) -> UniverseSettings:
    return UniverseSettings.model_construct(enabled=enabled, reload_interval_s=0.02)


async def test_reload_disabled_makes_no_extra_query_and_starts_every_loop_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, versions=None)
    service = IngestorService(IngestorSettings(), UniverseSettings(enabled=False))
    await harness.run(service, seconds=0.3, during=lambda: harness.markets["binance"].append(ETH))
    # Exactly the queries of the service before M8; no watchlist_version at start or later.
    assert harness.queries == ["active_markets:binance", "active_markets:indodax", "coingecko_ids"]
    for name in (
        "_sync_loop",
        "_writer_loop",
        "_fx_loop",
        "_stream_loop",
        "_book_stream_loop",
        "_depth_loop",
    ):
        assert len(harness.started(name)) == 1, name
    assert len(harness.started("_idr_loop")) == 2  # idr_live and idr_sync
    assert harness.started("_discovery_loop") == []
    assert harness.started("_stream_loop")[0] == (["BTCUSDT"],)


async def test_reload_default_settings_are_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UNIVERSE_ENABLED", raising=False)
    harness = Harness(monkeypatch, versions=None)
    await harness.run(IngestorService(IngestorSettings()), seconds=0.1)
    assert "watchlist_version" not in harness.queries


async def test_unchanged_watchlist_restarts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(monkeypatch, versions=["v1"])
    await harness.run(IngestorService(IngestorSettings(), fast(True)), seconds=0.4)
    polls = harness.queries.count("watchlist_version")
    assert polls >= 5  # polled all the time ...
    for name in ("_sync_loop", "_stream_loop", "_book_stream_loop", "_book_sample_loop", "_depth_loop"):
        assert len(harness.started(name)) == 1, name  # ... but nothing restarted
    assert len(harness.started("_idr_loop")) == 2
    assert harness.queries.count("active_markets:binance") == 1
    assert len(harness.started("_discovery_loop")) == 1


async def test_changed_watchlist_restarts_the_market_loops_with_the_new_markets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, versions=["v1"])

    def change() -> None:
        harness.markets["binance"] = [BTC, ETH]
        harness.versions = ["v2"]

    await harness.run(IngestorService(IngestorSettings(), fast(True)), seconds=0.6, during=change)
    streams = harness.started("_stream_loop")
    assert [args[0] for args in streams] == [["BTCUSDT"], ["BTCUSDT", "ETHUSDT"]]
    assert len(harness.started("_sync_loop")) == 2
    assert len(harness.started("_book_stream_loop")) == 2
    assert len(harness.started("_idr_loop")) == 4
    # The writer, the USDT/IDR loop and the discovery loop keep running.
    for name in ("_writer_loop", "_fx_loop", "_discovery_loop"):
        assert len(harness.started(name)) == 1, name
    # The writer's symbol map was updated in place.
    writer_map = harness.started("_writer_loop")[0][0]
    assert set(writer_map) == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.parametrize(
    ("now", "newest", "expected"),
    [
        (datetime(2026, 12, 17, 23, 0, tzinfo=UTC), None, False),  # 06:00 WIB: not due yet
        (datetime(2026, 12, 18, 0, 0, tzinfo=UTC), None, True),  # 07:00 WIB, never ran
        (datetime(2026, 12, 18, 0, 0, tzinfo=UTC), date(2026, 12, 17), True),  # yesterday's snapshot only
        (datetime(2026, 12, 18, 0, 0, tzinfo=UTC), date(2026, 12, 18), False),  # ran today
    ],
)
async def test_discovery_missed(
    monkeypatch: pytest.MonkeyPatch, now: datetime, newest: date | None, expected: bool
) -> None:
    async def latest(session: Any, venue: str = "binance") -> date | None:
        return newest

    @asynccontextmanager
    async def session() -> AsyncIterator[object]:
        yield object()

    monkeypatch.setattr(ingestor_module, "latest_snapshot_date", latest)
    service = IngestorService(IngestorSettings(), UniverseSettings(enabled=True))
    ctx = SimpleNamespace(clock=FakeClock(now), session_factory=session)
    assert await service._discovery_missed(ctx) is expected  # type: ignore[arg-type]


class FixtureRest:
    def __init__(self, rejected: frozenset[str]) -> None:
        self.rejected = rejected

    async def exchange_info(self) -> Any:
        return discovery_fixtures._load("binance_exchange_info.json")

    async def ticker_24hr(self) -> Any:
        return discovery_fixtures._load("binance_ticker_24hr.json")

    async def book_ticker(self) -> Any:
        return discovery_fixtures._load("binance_book_ticker.json")

    async def first_daily_open(self, symbol: str) -> int | None:
        if symbol in self.rejected:
            raise BinanceRequestError("/api/v3/klines", 400, "Invalid symbol.")
        body = discovery_fixtures._load("binance_first_klines.json").get(symbol)
        return None if body is None else first_open_from_klines(body)


async def test_discovery_dry_run_survives_a_rejected_first_kline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing(session: Any, **kwargs: Any) -> Any:
        return frozenset()

    async def no_rows(session: Any, **kwargs: Any) -> list[Any]:
        return []

    class Session:
        @asynccontextmanager
        async def begin(self) -> AsyncIterator[None]:
            yield None

    @asynccontextmanager
    async def sessions() -> AsyncIterator[Session]:
        yield Session()

    monkeypatch.setattr(universe_runner, "watch_entries", no_rows)
    monkeypatch.setattr(universe_runner, "holding_assets", nothing)
    monkeypatch.setattr(universe_runner, "paper_run_assets", nothing)
    rules = load_rules(discovery_fixtures.UNIVERSE_FILE, UniverseSettings())
    clock = FakeClock(datetime(2026, 12, 15, 0, 0, tzinfo=UTC))  # 07:00 WIB on the recording day
    runner = UniverseDiscovery(
        sessions,  # type: ignore[arg-type]
        clock,
        FixtureRest(frozenset({"ZECUSDT"})),
        rules,
        seed=frozenset({"BTC"}),
    )
    candidates = {c.asset: c for c in await runner.run_once(apply=False)}
    assert candidates["ZEC"].filters_failed == ("listing_age",)
    assert not candidates["ZEC"].included
    assert candidates["BTC"].included
    assert candidates["ETH"].rank == 2


def test_until_wib() -> None:
    # 23:00 UTC = 06:00 WIB -> 30 minutes to 06:30 WIB; 06:30 WIB itself -> one day.
    assert _until_wib(datetime(2026, 12, 17, 23, 0, tzinfo=UTC), "06:30") == 1800.0
    assert _until_wib(datetime(2026, 12, 17, 23, 30, tzinfo=UTC), "06:30") == 86_400.0


# --- router -------------------------------------------------------------------------------------------------


def test_watchlist_is_a_listed_portfolio_command() -> None:
    assert "watchlist" in dict(BOT_COMMANDS)
    assert "watchlist" in PORTFOLIO_COMMANDS


# --- scanner input ------------------------------------------------------------------------------------------

H1_OPEN = int(datetime(2026, 12, 17, 3, tzinfo=UTC).timestamp() * 1000)


def ta_row(**overrides: Any) -> TaSignal:
    context: dict[str, Any] = {
        "detector": "ta20",
        "kind": "reversal",
        "candle": {"open": 99.0, "high": 101.0, "low": 98.0, "close": 100.0, "volume": 5.0},
        "indicators": {"atr14": 2.0},
        "levels": {
            "atr_1h": 2.0,
            "support": {"price": 99.5},
            "support2": None,
            "resistance": {"price": 104.0},
            "resistance2": {"price": 108.0},
            "support_atr": 0.25,
        },
        "checks": {"near_sr": {"passed": True, "value": 0.25}, "regime": {"passed": None, "value": None}},
        "warmup": {"stable": True},
    }
    values: dict[str, Any] = {
        "market_id": 1,
        "timeframe": "1h",
        "open_time_ms": H1_OPEN,
        "name": "pattern.hammer",
        "detector_version": 1,
        "direction": "bullish",
        "params_hash": "x",
        "context": context,
        "checks_passed": 1,
    }
    values.update(overrides)
    return TaSignal(**values)


def test_setup_input_maps_a_ta20_row_and_the_plan_is_valid() -> None:
    setup = setup_input(BTC, ta_row(), idr_factor=Decimal(16_000))
    assert setup is not None
    assert (setup.close, setup.pattern_low, setup.atr, setup.support, setup.resistance2) == (
        100.0,
        98.0,
        2.0,
        99.5,
        108.0,
    )
    assert eligible(setup, timeframes=frozenset({"1h", "4h"}))
    found = plan(setup, costs=AJAIB_ASSUMED, settings=OpportunitySettings())
    assert 0 < found.invalidation < found.zone_low <= found.zone_high <= found.chase_limit
    assert found.expires_at == datetime(2026, 12, 17, 8, tzinfo=UTC)  # close 04:00 + 4 x 1h
    assert reference_levels(found) == [
        {"name": "R1", "price_idr": str(found.r1)},
        {"name": "R2", "price_idr": str(found.r2)},
    ]


@pytest.mark.parametrize(
    "row",
    [
        ta_row(name="regime.trend_up"),
        ta_row(context={"detector": "other"}),
        ta_row(context={"detector": "ta20", "candle": {"close": 1.0}}),
    ],
)
def test_setup_input_skips_other_rows(row: TaSignal) -> None:
    assert setup_input(BTC, row, idr_factor=Decimal(1)) is None


def test_primary_price_prefers_fresh_idx_then_fresh_busd() -> None:
    now = datetime(2026, 12, 17, 4, tzinfo=UTC)
    fresh, old = now - timedelta(seconds=30), now - timedelta(minutes=10)
    idx = Price("IDX", Decimal(1_600_000), fresh)
    busd = Price("BUSD", Decimal(1_610_000), fresh)
    assert primary_price({"IDX": idx, "BUSD": busd}, now) is idx
    assert primary_price({"IDX": Price("IDX", Decimal(1), old), "BUSD": busd}, now) is busd
    assert primary_price({"IDX": Price("IDX", Decimal(1), old)}, now) is None

"""Paper-trading asset selection against fake CoinGecko, Binance and Indodax APIs (httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.paper.universe import (
    DEFAULT_EXCLUDED_CATEGORIES,
    Candidate,
    Selection,
    SelectionConfig,
    SelectionError,
    select_assets,
)

NOW = datetime(2026, 12, 18, tzinfo=UTC)  # 24 hours before T0 (Saturday 19 Dec 2026, 07:00 WIB)
KEY = "CG-fixtureDemoKey0123456789abc"

# CoinGecko /coins/markets, largest first. Fixture values, not market data.
# (rank, CoinGecko id, symbol as CoinGecko writes it, name, market cap in USD)
TOP: list[tuple[int, str, str, str, int]] = [
    (1, "bitcoin", "btc", "Bitcoin", 948_120_331_207),
    (2, "ethereum", "eth", "Ethereum", 178_302_118_559),
    (3, "tether", "usdt", "Tether", 171_004_221_090),
    (4, "ripple", "xrp", "XRP", 47_311_880_412),
    (5, "binancecoin", "bnb", "BNB", 46_120_993_001),
    (6, "usd-coin", "usdc", "USDC", 44_870_310_877),
    (7, "staked-ether", "steth", "Lido Staked Ether", 30_220_014_633),
    (8, "hyperliquid", "hype", "Hyperliquid", 14_101_877_120),
    (9, "wrapped-bitcoin", "wbtc", "Wrapped Bitcoin", 12_330_500_118),
    (10, "cardano", "ada", "Cardano", 11_640_090_310),
    (11, "fresh-chain", "fresh", "Fresh Chain", 10_903_441_276),  # fictional, on Binance for 100 days
    (12, "solana", "sol", "Solana", 10_410_772_900),
    (13, "tron", "trx", "TRON", 9_822_110_049),
    (14, "dogecoin", "doge", "Dogecoin", 9_105_660_718),
    (15, "leo-token", "leo", "LEO Token", 7_630_118_402),
    (16, "bridged-ether-fixture", "eth", "Bridged Ether (fixture)", 7_210_004_556),  # a second "ETH"
    (17, "monero", "xmr", "Monero", 6_904_320_871),
]

# Category members, including coins outside the top list. WBTC is in two excluded categories.
MEMBERS: dict[str, list[str]] = {
    "stablecoins": ["tether", "usd-coin", "ethena-usde", "dai", "usds"],
    "wrapped-tokens": ["wrapped-bitcoin", "weth", "wrapped-steth"],
    "liquid-staking-tokens": ["staked-ether", "wrapped-steth", "rocket-pool-eth"],
    "liquid-restaking-tokens": ["wrapped-eeth", "kelp-dao-restaked-eth"],
    "bridged-tokens": ["wrapped-bitcoin", "binance-bridged-usdt-bnb-smart-chain"],
    "bridged-stablecoins": ["binance-bridged-usdt-bnb-smart-chain", "bridged-usdc-polygon-pos-bridge"],
    "tokenized-products": ["blackrock-usd-institutional-digital-liquidity-fund"],
    "tokenized-stock": ["tesla-xstock"],
    "tokenized-gold": ["tether-gold", "pax-gold"],
    "tokenized-commodities": ["tether-gold", "pax-gold"],
}
OTHER_CATEGORIES = ["layer-1", "meme-token", "real-world-assets-rwa", "xstocks-ecosystem"]

# Binance 24 h quote volume (USDT). BTC, ETH, SOL, XRP, HYPE, BNB, DOGE and TRX as in the 14 Dec 2026 dry run.
VOLUMES: dict[str, str] = {
    "BTCUSDT": "783412093.51000000",
    "ETHUSDT": "379204551.10000000",
    "SOLUSDT": "124087342.77000000",
    "XRPUSDT": "47013220.05000000",
    "HYPEUSDT": "40122870.31000000",
    "BNBUSDT": "30388410.92000000",
    "DOGEUSDT": "21070016.44000000",
    "TRXUSDT": "19004321.86000000",
    "USDCUSDT": "5120044387.20000000",
    "FRESHUSDT": "25300020.00000000",
    "WBTCUSDT": "12403300.00000000",
    "ADAUSDT": "8604112.70000000",  # below US$10 million
    "XMRUSDT": "0.00000000",  # delisted: status BREAK
    "ETHBTC": "1650.12000000",
    "USDTIDR": "468114022177.00",
}
STATUSES: dict[str, str] = {symbol: "TRADING" for symbol in VOLUMES} | {"XMRUSDT": "BREAK"}
# Open time of the first Binance daily candle (fixture values).
LISTED: dict[str, datetime] = {
    "BTCUSDT": datetime(2017, 8, 17, tzinfo=UTC),
    "ETHUSDT": datetime(2017, 8, 17, tzinfo=UTC),
    "BNBUSDT": datetime(2017, 11, 6, tzinfo=UTC),
    "XRPUSDT": datetime(2018, 5, 4, tzinfo=UTC),
    "SOLUSDT": datetime(2020, 8, 11, tzinfo=UTC),
    "TRXUSDT": datetime(2018, 6, 11, tzinfo=UTC),
    "DOGEUSDT": datetime(2019, 7, 5, tzinfo=UTC),
    "FRESHUSDT": NOW - timedelta(days=100),
}
# Indodax /api/pairs as (traded currency, base currency). HYPE trades against USDT only.
INDODAX: list[tuple[str, str]] = [
    ("btc", "idr"),
    ("eth", "idr"),
    ("usdt", "idr"),
    ("xrp", "idr"),
    ("bnb", "idr"),
    ("usdc", "idr"),
    ("wbtc", "idr"),
    ("ada", "idr"),
    ("fresh", "idr"),
    ("sol", "idr"),
    ("trx", "idr"),
    ("doge", "idr"),
    ("xmr", "idr"),
    ("hype", "usdt"),
    ("btc", "usdt"),
]

SELECTED = ["BTC", "ETH", "XRP", "BNB", "SOL"]
KLINE_SYMBOLS = ["BTCUSDT", "ETHUSDT", "XRPUSDT", "BNBUSDT", "FRESHUSDT", "SOLUSDT", "TRXUSDT", "DOGEUSDT"]
SOURCES = [
    "coingecko.categories",
    "coingecko.markets",
    *(f"coingecko.category:{category}" for category in DEFAULT_EXCLUDED_CATEGORIES),
    "binance.ticker_24hr",
    "binance.exchange_info",
    "indodax.pairs",
    *(f"binance.klines:{symbol}" for symbol in KLINE_SYMBOLS),
]


def market_row(
    rank: int | None, coin_id: str, symbol: str, name: str, market_cap: int | None
) -> dict[str, Any]:
    return {
        "id": coin_id,
        "symbol": symbol,
        "name": name,
        "image": f"https://coin-images.coingecko.com/coins/images/1/large/{coin_id}.png",
        "current_price": 1.0,
        "market_cap": market_cap,
        "market_cap_rank": rank,
        "total_volume": 1_000_000,
        "last_updated": "2026-12-17T23:58:41.512Z",
    }


def route_of(request: httpx.Request) -> str:
    """The RawSource name the selection gives this request."""
    host, path, params = request.url.host, request.url.path, request.url.params
    if host == "api.coingecko.com" and path == "/api/v3/coins/categories/list":
        return "coingecko.categories"
    if host == "api.coingecko.com" and path == "/api/v3/coins/markets":
        return f"coingecko.category:{params['category']}" if "category" in params else "coingecko.markets"
    if host == "data-api.binance.vision" and path == "/api/v3/ticker/24hr":
        return "binance.ticker_24hr"
    if host == "data-api.binance.vision" and path == "/api/v3/exchangeInfo":
        return "binance.exchange_info"
    if host == "data-api.binance.vision" and path == "/api/v3/klines":
        return f"binance.klines:{params['symbol']}"
    if host == "indodax.com" and path == "/api/pairs":
        return "indodax.pairs"
    return f"unknown {request.url}"


INVALID_SYMBOL = {"code": -1121, "msg": "Invalid symbol."}


class FakeApis:
    """CoinGecko, Binance and Indodax behind one MockTransport handler, answering like the real endpoints."""

    def __init__(self) -> None:
        self.top = [market_row(*row) for row in TOP]
        self.categories = [*DEFAULT_EXCLUDED_CATEGORIES, *OTHER_CATEGORIES]
        self.members = {category: list(ids) for category, ids in MEMBERS.items()}
        self.volumes = dict(VOLUMES)
        self.statuses = dict(STATUSES)
        self.listed = dict(LISTED)
        self.indodax = list(INDODAX)
        self.overrides: dict[str, httpx.Response | Exception] = {}
        self.requests: list[tuple[str, httpx.Request]] = []
        self.events: list[str] = []  # routes requested and pauses, in order
        self.sent: dict[str, bytes] = {}  # body sent per route

    def __call__(self, request: httpx.Request) -> httpx.Response:
        route = route_of(request)
        self.requests.append((route, request))
        self.events.append(route)
        override = self.overrides.get(route)
        if isinstance(override, Exception):
            raise override
        response = override if override is not None else self.answer(route, request)
        self.sent[route] = response.content
        return response

    async def sleep(self, seconds: float) -> None:
        self.events.append(f"sleep {seconds:g}")
        await asyncio.sleep(0)

    def answer(self, route: str, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if route == "coingecko.categories":
            return httpx.Response(
                200, json=[{"category_id": c, "name": c.replace("-", " ").title()} for c in self.categories]
            )
        if route == "coingecko.markets":
            return httpx.Response(200, json=self.top)
        if route.startswith("coingecko.category:"):
            known = {row["id"]: row for row in self.top}
            members = self.members.get(params["category"], [])
            rows = [known.get(i) or market_row(None, i, i[:4], i.title(), None) for i in members]
            return httpx.Response(200, json=rows)
        if route == "binance.ticker_24hr":
            return httpx.Response(200, json=[ticker_row(s, v) for s, v in self.volumes.items()])
        if route == "binance.exchange_info":
            symbols = json.loads(params["symbols"])
            if any(symbol not in self.statuses for symbol in symbols):
                return httpx.Response(400, json=INVALID_SYMBOL)
            return httpx.Response(200, json=exchange_info([(s, self.statuses[s]) for s in symbols]))
        if route.startswith("binance.klines:"):
            if (params["interval"], params["startTime"], params["limit"]) != ("1d", "0", "1"):
                return httpx.Response(400, json={"code": -1100, "msg": "unexpected parameters"})
            if params["symbol"] not in self.listed:
                return httpx.Response(400, json=INVALID_SYMBOL)
            return httpx.Response(200, json=[kline_row(self.listed[params["symbol"]])])
        if route == "indodax.pairs":
            return httpx.Response(200, json=[indodax_row(traded, base) for traded, base in self.indodax])
        return httpx.Response(404, text="not found")


def ticker_row(symbol: str, quote_volume: str) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "priceChange": "-72.10000000",
        "priceChangePercent": "-0.151",
        "lastPrice": "1.00000000",
        "volume": "16420.51000000",
        "quoteVolume": quote_volume,
        "openTime": 1797465600000,
        "closeTime": 1797551999999,
        "count": 3044427,
    }


def exchange_info(statuses: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "timezone": "UTC",
        "serverTime": 1797552000000,
        "rateLimits": [
            {"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 6000}
        ],
        "exchangeFilters": [],
        "symbols": [
            {
                "symbol": symbol,
                "status": status,
                "baseAsset": symbol.removesuffix("USDT"),
                "quoteAsset": "USDT",
                "isSpotTradingAllowed": status == "TRADING",
            }
            for symbol, status in statuses
        ],
    }


def kline_row(opened_at: datetime) -> list[Any]:
    open_ms = int(opened_at.timestamp() * 1000)
    return [
        open_ms,
        "1.00",
        "1.10",
        "0.90",
        "1.05",
        "100.0",
        open_ms + 86_399_999,
        "105.0",
        10,
        "50.0",
        "52.5",
        "0",
    ]


def indodax_row(traded: str, base: str) -> dict[str, Any]:
    return {
        "id": f"{traded}{base}",
        "symbol": f"{traded}{base}".upper(),
        "base_currency": base,
        "traded_currency": traded,
        "traded_currency_unit": traded.upper(),
        "description": f"{traded.upper()}/{base.upper()}",
        "ticker_id": f"{traded}_{base}",
        "is_maintenance": 0,
        "is_market_suspended": 0,
    }


async def run(fake: FakeApis, config: SelectionConfig | None = None) -> Selection:
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        return await select_assets(http, config or SelectionConfig(), now=NOW, sleep=fake.sleep)


def by_id(selection: Selection) -> dict[str, Candidate]:
    return {candidate.coingecko_id: candidate for candidate in selection.candidates}


async def test_selects_the_largest_assets_that_pass_every_check() -> None:
    selection = await run(FakeApis())

    assert selection.selected == SELECTED
    assert [(c.market_cap_rank, c.symbol, c.status) for c in selection.candidates] == [
        (1, "BTC", "selected"),
        (2, "ETH", "selected"),
        (3, "USDT", "category:stablecoins"),
        (4, "XRP", "selected"),
        (5, "BNB", "selected"),
        (6, "USDC", "category:stablecoins"),
        (7, "STETH", "category:liquid-staking-tokens"),
        (8, "HYPE", "no_indodax_idr_pair"),
        (9, "WBTC", "category:wrapped-tokens"),  # also in bridged-tokens; the first configured one is named
        (10, "ADA", "binance_volume_below_min"),
        (11, "FRESH", "history_too_short"),
        (12, "SOL", "selected"),
        (13, "TRX", "eligible"),
        (14, "DOGE", "eligible"),
        (15, "LEO", "no_binance_pair"),
        (16, "ETH", "duplicate_symbol"),
        (17, "XMR", "binance_not_trading"),
    ]
    coins = by_id(selection)
    assert coins["bitcoin"] == Candidate(
        market_cap_rank=1,
        symbol="BTC",
        coingecko_id="bitcoin",
        name="Bitcoin",
        market_cap_usd=948_120_331_207.0,
        binance_symbol="BTCUSDT",
        binance_volume_usd=783_412_093.51,
        binance_status="TRADING",
        indodax_pair="BTCIDR",
        first_daily_open=date(2017, 8, 17),
        status="selected",
    )
    # Each exclusion records what was found up to the failing check; later checks stay empty.
    usdc = coins["usd-coin"]
    assert (usdc.binance_symbol, usdc.binance_volume_usd, usdc.indodax_pair) == (None, None, None)
    ada = coins["cardano"]
    assert (ada.binance_volume_usd, ada.binance_status, ada.indodax_pair) == (8_604_112.70, "TRADING", None)
    hype = coins["hyperliquid"]
    assert (hype.binance_status, hype.indodax_pair, hype.first_daily_open) == ("TRADING", None, None)
    assert coins["monero"].binance_status == "BREAK"
    assert coins["fresh-chain"].first_daily_open == date(2026, 9, 9)
    assert coins["bridged-ether-fixture"].binance_symbol is None
    assert selection.as_of == NOW
    assert selection.config == SelectionConfig()


async def test_every_response_is_kept_verbatim_with_its_hash() -> None:
    fake = FakeApis()
    selection = await run(fake)

    assert [source.name for source in selection.sources] == SOURCES
    assert [source.url for source in selection.sources] == [str(request.url) for _, request in fake.requests]
    for source in selection.sources:
        sent = fake.sent[source.name]
        assert source.status == 200
        assert source.body.encode() == sent
        assert source.sha256 == hashlib.sha256(sent).hexdigest()
        assert source.fetched_at.tzinfo is UTC
    fetched = [source.fetched_at for source in selection.sources]
    assert fetched == sorted(fetched)


async def test_requests_follow_the_documented_endpoints() -> None:
    fake = FakeApis()
    await run(fake)
    requests = dict(fake.requests)

    assert all(request.method == "GET" for _, request in fake.requests)
    assert requests["coingecko.categories"].url.query == b""
    assert dict(requests["coingecko.markets"].url.params) == {
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": "60",
        "page": "1",
    }
    assert dict(requests["coingecko.category:tokenized-gold"].url.params) == {
        "vs_currency": "usd",
        "category": "tokenized-gold",
        "order": "market_cap_desc",
        "per_page": "250",
        "page": "1",
    }
    assert requests["binance.ticker_24hr"].url.query == b""
    # A URL-encoded JSON array of the pairs still in the running after the CoinGecko checks and the ticker.
    info = requests["binance.exchange_info"].url
    assert info.query.startswith(b"symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%2C")
    assert json.loads(info.params["symbols"]) == [
        "BTCUSDT",
        "ETHUSDT",
        "XRPUSDT",
        "BNBUSDT",
        "HYPEUSDT",
        "ADAUSDT",
        "FRESHUSDT",
        "SOLUSDT",
        "TRXUSDT",
        "DOGEUSDT",
        "XMRUSDT",
    ]
    assert dict(requests["binance.klines:SOLUSDT"].url.params) == {
        "symbol": "SOLUSDT",
        "interval": "1d",
        "startTime": "0",
        "limit": "1",
    }
    assert requests["indodax.pairs"].url.query == b""


async def test_only_the_highest_ranked_coin_per_symbol_is_considered() -> None:
    fake = FakeApis()
    # A bridged USDT missing from every category: the symbol belongs to Tether, which is excluded.
    fake.top.append(
        market_row(18, "tether-bridged-fixture", "USDT", "Bridged Tether (fixture)", 6_000_000_000)
    )
    fake.volumes["USDTUSDT"] = "900000000.00000000"
    selection = await run(fake)

    assert by_id(selection)["tether-bridged-fixture"].status == "duplicate_symbol"
    assert by_id(selection)["bridged-ether-fixture"].status == "duplicate_symbol"
    assert selection.selected == SELECTED


@pytest.mark.parametrize(("listed_days_ago", "fifth"), [(365, "SOL"), (364, "TRX")])
async def test_history_must_reach_min_history_days_back(listed_days_ago: int, fifth: str) -> None:
    fake = FakeApis()
    fake.listed["SOLUSDT"] = NOW - timedelta(days=listed_days_ago)
    selection = await run(fake)

    assert selection.selected == ["BTC", "ETH", "XRP", "BNB", fifth]
    solana = by_id(selection)["solana"]
    assert solana.first_daily_open == (NOW - timedelta(days=listed_days_ago)).date()
    assert solana.status == ("selected" if fifth == "SOL" else "history_too_short")


async def test_unknown_category_ids_stop_the_selection_before_other_calls() -> None:
    fake = FakeApis()
    fake.categories.remove("bridged-stablecoins")
    fake.categories.remove("tokenized-commodities")
    with pytest.raises(SelectionError, match=r"not found: bridged-stablecoins, tokenized-commodities$"):
        await run(fake)
    assert [route for route, _ in fake.requests] == ["coingecko.categories"]


@pytest.mark.parametrize(
    "route", ["coingecko.categories", "coingecko.markets", "coingecko.category:liquid-restaking-tokens"]
)
async def test_coingecko_rate_limit_fails_the_selection(route: str) -> None:
    fake = FakeApis()
    fake.overrides[route] = httpx.Response(
        429,
        headers={"retry-after": "60"},
        json={"status": {"error_code": 429, "error_message": "You've exceeded the Rate Limit."}},
    )
    with pytest.raises(SelectionError, match=f"^{re.escape(route)}: HTTP 429") as excinfo:
        await run(fake)
    assert excinfo.value.retry_after_s == 60.0
    assert fake.requests[-1][0] == route  # nothing else is called after the failure


@pytest.mark.parametrize(
    ("route", "status", "body"),
    [
        ("coingecko.categories", 200, "<!DOCTYPE html><title>Just a moment...</title>"),
        (
            "coingecko.categories",
            200,
            '{"status": {"error_code": 10002, "error_message": "API Key Missing"}}',
        ),
        ("coingecko.markets", 200, '[{"id": "bitcoin", "symbol": "btc", "market_cap_rank": 1'),
        (
            "coingecko.markets",
            200,
            '[{"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "market_cap": 1}]',
        ),
        ("coingecko.markets", 200, "[]"),
        ("coingecko.markets", 503, "upstream unavailable"),
        ("coingecko.category:stablecoins", 200, '[{"symbol": "usdt"}]'),
        ("coingecko.category:wrapped-tokens", 200, "[]"),
        ("binance.ticker_24hr", 200, ""),
        ("binance.ticker_24hr", 200, '[{"symbol": "BTCUSDT", "quoteVolume": "n/a"}]'),
        ("binance.exchange_info", 200, '{"timezone": "UTC", "symbols": []}'),
        (
            "binance.exchange_info",
            200,
            '{"timezone": "UTC", "symbols": [{"symbol": "BTCUSDT", "status": "TRADING"}]}',
        ),
        ("binance.exchange_info", 400, '{"code": -1121, "msg": "Invalid symbol."}'),
        ("indodax.pairs", 200, "<html><title>Attention Required! | Cloudflare</title></html>"),
        ("indodax.pairs", 200, '{"error": "maintenance"}'),
        ("indodax.pairs", 403, "Request blocked"),
        ("binance.klines:SOLUSDT", 200, "[]"),
        ("binance.klines:SOLUSDT", 200, '[["1597104000000", "1.0"]]'),
    ],
)
async def test_failed_or_malformed_sources_fail_the_selection(route: str, status: int, body: str) -> None:
    fake = FakeApis()
    fake.overrides[route] = httpx.Response(status, text=body)
    with pytest.raises(SelectionError, match=f"^{re.escape(route)}: "):
        await run(fake)
    assert fake.requests[-1][0] == route


async def test_markets_with_duplicate_ids_are_malformed() -> None:
    fake = FakeApis()
    fake.top.append(dict(fake.top[0], market_cap_rank=18))
    with pytest.raises(
        SelectionError, match=r"^coingecko\.markets: coin ids listed more than once: bitcoin$"
    ):
        await run(fake)


@pytest.mark.parametrize(
    ("route", "error"),
    [
        ("indodax.pairs", httpx.ConnectError("connection reset by peer")),
        ("binance.ticker_24hr", httpx.ReadTimeout("timed out")),
    ],
)
async def test_network_errors_fail_the_selection(route: str, error: Exception) -> None:
    fake = FakeApis()
    fake.overrides[route] = error
    with pytest.raises(SelectionError, match=f"^{re.escape(route)}: "):
        await run(fake)


async def test_fewer_passing_assets_than_needed_fail_the_selection() -> None:
    fake = FakeApis()
    fake.indodax = [("btc", "idr"), ("eth", "idr"), ("xrp", "idr"), ("sol", "usdt")]
    with pytest.raises(
        SelectionError, match=r"^only 3 of 17 candidates pass every check, 5 needed"
    ) as excinfo:
        await run(fake)
    message = str(excinfo.value)
    assert "passed: BTC, ETH, XRP;" in message
    assert "no_indodax_idr_pair=6" in message  # HYPE, BNB, FRESH, SOL, TRX, DOGE


@pytest.mark.parametrize("key", [None, KEY])
async def test_coingecko_key_is_sent_as_a_header_only_and_never_kept(key: str | None) -> None:
    fake = FakeApis()
    config = SelectionConfig(coingecko_api_key=key)
    selection = await run(fake, config)

    for route, request in fake.requests:
        expected = key if route.startswith("coingecko.") else None
        assert request.headers.get("x-cg-demo-api-key") == expected
        assert KEY not in str(request.url)
    assert all(KEY not in source.url for source in selection.sources)
    assert selection.config.coingecko_api_key is None
    assert selection.config == replace(config, coingecko_api_key=None)
    assert KEY not in repr(selection)
    assert KEY not in repr(config)


@pytest.mark.parametrize(("pause_s", "pause_event"), [(15.0, "sleep 15"), (0.0, None)])
async def test_coingecko_calls_are_spaced_by_the_configured_pause(
    pause_s: float, pause_event: str | None
) -> None:
    fake = FakeApis()
    await run(fake, SelectionConfig(coingecko_pause_s=pause_s))

    coingecko = [event for event in fake.events if event.startswith("coingecko.")]
    assert len(coingecko) == 12
    expected: list[str] = []
    for index, route in enumerate(coingecko):
        if index and pause_event:
            expected.append(pause_event)
        expected.append(route)
    # The pauses sit between CoinGecko calls only: none before the first, none around Binance or Indodax.
    assert fake.events[: len(expected)] == expected
    assert not any(event.startswith("sleep") for event in fake.events[len(expected) :])


async def test_default_sleep_is_used_when_none_is_injected() -> None:
    fake = FakeApis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        selection = await select_assets(http, SelectionConfig(coingecko_pause_s=0.001), now=NOW)
    assert selection.selected == SELECTED


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"count": 0}, "count"),
        ({"top_n": 4}, "top_n"),
        ({"top_n": 251}, "top_n"),
        ({"min_binance_volume_usd": -1.0}, "min_binance_volume_usd"),
        ({"min_history_days": -1}, "min_history_days"),
        ({"quote": "usdt"}, "quote"),
        ({"excluded_categories": ("stablecoins", "stablecoins")}, "excluded_categories"),
        ({"excluded_categories": ("",)}, "excluded_categories"),
        ({"coingecko_pause_s": -1.0}, "coingecko_pause_s"),
        ({"coingecko_base": "http://api.coingecko.com/api/v3"}, "coingecko_base"),
    ],
)
def test_invalid_configs_are_rejected(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        SelectionConfig(**changes)


async def test_now_must_be_timezone_aware() -> None:
    fake = FakeApis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        with pytest.raises(ValueError, match="timezone-aware"):
            await select_assets(http, SelectionConfig(), now=datetime(2026, 12, 18), sleep=fake.sleep)
    assert fake.requests == []

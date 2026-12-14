"""Data-driven selection of the paper-trading assets (docs/paper-trading/BLUEPRINT.md section 4).

The selection runs on the production laptop 24 hours before T0 (the dev PC cannot reach CoinGecko or
Indodax). Only public GET endpoints are called:

1. CoinGecko ``/coins/categories/list``: every excluded category id must exist. The ids come from a recorded
   response (docs/paper-trading/evidence/research-2026-12-14.md section 4), so they are checked at run time.
2. CoinGecko ``/coins/markets``: the ``top_n`` coins by market cap.
3. CoinGecko ``/coins/markets?category=<id>``, one call per excluded category (the endpoint takes one id).
   Page 1 (250 coins, largest market cap first) is enough: a coin among the ``top_n`` largest overall is
   among the ``top_n`` largest of every category it belongs to.
4. Binance market data: ``/api/v3/ticker/24hr`` (all symbols, one call) for the 24 h quote volume of
   ``<SYMBOL>USDT``, ``/api/v3/exchangeInfo`` for the trading status, and ``/api/v3/klines`` (the first daily
   candle) for the length of the history.
5. Indodax ``/api/pairs``: the symbol needs an IDR pair.

Candidates are walked in market-cap order. Each gets the first check it fails as its status, and the first
``count`` that pass every check are selected. Symbols are compared in upper case. When CoinGecko lists two
coins with the same symbol, only the higher-ranked one is considered: exchange pairs are named by symbol and
cannot be attributed to the other coin.

Every response is kept verbatim with its SHA-256, so the selection can be checked again later. A failed or
malformed source raises ``SelectionError``: nothing is guessed, and the caller retries later. The keyless
CoinGecko API allows about 5 calls per minute, so CoinGecko calls are spaced by ``coingecko_pause_s``
(default: 12 calls with 15 s pauses, about 3 minutes). The optional Demo key is sent as a header, never in a
URL, and is not kept in the returned ``Selection``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

DEFAULT_EXCLUDED_CATEGORIES: tuple[str, ...] = (
    "stablecoins",
    "wrapped-tokens",
    "liquid-staking-tokens",
    "liquid-restaking-tokens",
    "bridged-tokens",
    "bridged-stablecoins",
    "tokenized-products",
    "tokenized-stock",
    "tokenized-gold",
    "tokenized-commodities",
)
# /coins/markets accepts per_page from 1 to 250.
COINGECKO_MAX_PER_PAGE = 250

_COINGECKO_KEY_HEADER = "x-cg-demo-api-key"
_INDODAX_QUOTE = "idr"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SNIPPET_CHARS = 200

Params = Mapping[str, str | int]


class SelectionError(Exception):
    """A source failed or returned unusable data, or too few assets passed. Nothing was selected.

    ``retry_after_s`` carries the server's Retry-After delay when it sent one (for example with HTTP 429).
    """

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


@dataclass(frozen=True, slots=True)
class SelectionConfig:
    count: int = 5
    top_n: int = 60
    # Threshold of decision #6 in the upgrade plan (24 h quote volume of the USDT pair).
    min_binance_volume_usd: float = 10_000_000.0
    min_history_days: int = 365
    quote: str = "USDT"
    excluded_categories: tuple[str, ...] = DEFAULT_EXCLUDED_CATEGORIES
    coingecko_base: str = "https://api.coingecko.com/api/v3"
    # Optional Demo key, sent as the x-cg-demo-api-key header. Hidden from repr and dropped from Selection.
    coingecko_api_key: str | None = field(default=None, repr=False)
    # The keyless API allows about 5 calls per minute per IP.
    coingecko_pause_s: float = 15.0
    binance_base: str = "https://data-api.binance.vision"
    indodax_base: str = "https://indodax.com"

    def __post_init__(self) -> None:
        if self.count < 1:
            raise ValueError("count must be at least 1")
        if not self.count <= self.top_n <= COINGECKO_MAX_PER_PAGE:
            raise ValueError(f"top_n must be between count and {COINGECKO_MAX_PER_PAGE}")
        if not (math.isfinite(self.min_binance_volume_usd) and self.min_binance_volume_usd >= 0):
            raise ValueError("min_binance_volume_usd must be a finite number >= 0")
        if self.min_history_days < 0:
            raise ValueError("min_history_days must be >= 0")
        if not (self.quote.isascii() and self.quote.isalnum() and self.quote.isupper()):
            raise ValueError("quote must be an upper-case symbol such as USDT")
        categories = self.excluded_categories
        if not all(categories) or len(set(categories)) != len(categories):
            raise ValueError("excluded_categories must be distinct, non-empty ids")
        if not (math.isfinite(self.coingecko_pause_s) and self.coingecko_pause_s >= 0):
            raise ValueError("coingecko_pause_s must be a finite number >= 0")
        bases = {
            "coingecko_base": self.coingecko_base,
            "binance_base": self.binance_base,
            "indodax_base": self.indodax_base,
        }
        for name, url in bases.items():
            if not url.startswith("https://"):
                raise ValueError(f"{name} must be an https:// URL")


@dataclass(frozen=True, slots=True)
class RawSource:
    """One HTTP response as received.

    ``url`` is the request URL (API keys travel in headers, never in URLs); ``fetched_at`` is the UTC time
    the response arrived (system clock); ``body`` is the response text and ``sha256`` the hex digest of the
    body bytes.
    """

    name: str
    url: str
    status: int
    fetched_at: datetime
    body: str
    sha256: str


@dataclass(frozen=True, slots=True)
class Candidate:
    """One of the ``top_n`` coins and what the checks found.

    ``status`` is "selected", "eligible" (passed every check after ``count`` assets were already selected),
    or the first check that failed, in this order: "category:<id>", "duplicate_symbol", "no_binance_pair",
    "binance_not_trading", "binance_volume_below_min", "no_indodax_idr_pair", "history_too_short". Fields of
    checks that were not reached are None.
    """

    market_cap_rank: int
    symbol: str  # upper case
    coingecko_id: str
    name: str
    market_cap_usd: float
    binance_symbol: str | None  # for example BTCUSDT, when Binance lists the pair
    binance_volume_usd: float | None  # 24 h quote volume in USDT
    binance_status: str | None  # exchangeInfo status, for example TRADING or BREAK
    indodax_pair: str | None  # Indodax symbol, for example BTCIDR
    first_daily_open: date | None  # UTC open date of the first Binance daily candle
    status: str


@dataclass(frozen=True, slots=True)
class Selection:
    selected: list[str]  # symbols, in market-cap order
    candidates: list[Candidate]  # every top-n coin, in market-cap order
    sources: list[RawSource]  # every response, in the order fetched
    config: SelectionConfig  # as used, without the CoinGecko API key
    as_of: datetime  # UTC


async def select_assets(
    http: httpx.AsyncClient,
    config: SelectionConfig,
    *,
    now: datetime,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Selection:
    """Select ``config.count`` assets with the procedure in the module docstring.

    ``now`` (timezone-aware) is the time of the selection; Binance history is measured back from it.
    ``sleep`` is awaited between CoinGecko calls. Raises ``SelectionError`` when a source fails or returns
    unusable data, when an excluded category id does not exist, or when fewer than ``count`` coins pass.
    """
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    as_of = now.astimezone(UTC)
    fetch = _Fetcher(http, config, sleep)

    await _check_category_ids(fetch, config)
    coins = await _top_coins(fetch, config)
    await _exclude_categories(fetch, config, coins)
    _exclude_duplicate_symbols(coins)
    await _check_binance(fetch, config, coins)
    await _check_indodax(fetch, coins)
    await _check_history(fetch, config, coins, as_of)

    passed = _pending(coins)
    if len(passed) < config.count:
        excluded = Counter(coin.reason for coin in coins if coin.reason is not None)
        raise SelectionError(
            f"only {len(passed)} of {len(coins)} candidates pass every check, {config.count} needed; "
            f"passed: {', '.join(coin.symbol for coin in passed) or 'none'}; "
            f"excluded: {', '.join(f'{reason}={n}' for reason, n in sorted(excluded.items()))}"
        )
    chosen = passed[: config.count]
    chosen_ids = {coin.coingecko_id for coin in chosen}
    return Selection(
        selected=[coin.symbol for coin in chosen],
        candidates=[coin.candidate(chosen_ids) for coin in coins],
        sources=fetch.sources,
        config=replace(config, coingecko_api_key=None),
        as_of=as_of,
    )


@dataclass(slots=True)
class _Coin:
    market_cap_rank: int
    symbol: str
    coingecko_id: str
    name: str
    market_cap_usd: float
    reason: str | None = None  # first failed check; None while every check so far passed
    binance_symbol: str | None = None
    binance_volume_usd: float | None = None
    binance_status: str | None = None
    indodax_pair: str | None = None
    first_daily_open: date | None = None

    def candidate(self, chosen_ids: set[str]) -> Candidate:
        if self.reason is not None:
            status = self.reason
        else:
            status = "selected" if self.coingecko_id in chosen_ids else "eligible"
        return Candidate(
            market_cap_rank=self.market_cap_rank,
            symbol=self.symbol,
            coingecko_id=self.coingecko_id,
            name=self.name,
            market_cap_usd=self.market_cap_usd,
            binance_symbol=self.binance_symbol,
            binance_volume_usd=self.binance_volume_usd,
            binance_status=self.binance_status,
            indodax_pair=self.indodax_pair,
            first_daily_open=self.first_daily_open,
            status=status,
        )


class _Fetcher:
    """GET requests that keep every response. CoinGecko calls are spaced by the configured pause."""

    def __init__(
        self, http: httpx.AsyncClient, config: SelectionConfig, sleep: Callable[[float], Awaitable[None]]
    ) -> None:
        self._http = http
        self._config = config
        self._sleep = sleep
        self._coingecko_calls = 0
        self.sources: list[RawSource] = []

    async def coingecko(self, source: str, path: str, params: Params | None = None) -> Any:
        if self._coingecko_calls and self._config.coingecko_pause_s > 0:
            await self._sleep(self._config.coingecko_pause_s)
        self._coingecko_calls += 1
        key = self._config.coingecko_api_key
        headers = {_COINGECKO_KEY_HEADER: key} if key else None
        return await self._get(source, _join(self._config.coingecko_base, path), params, headers)

    async def binance(self, source: str, path: str, params: Params | None = None) -> Any:
        return await self._get(source, _join(self._config.binance_base, path), params, None)

    async def indodax(self, source: str, path: str) -> Any:
        return await self._get(source, _join(self._config.indodax_base, path), None, None)

    async def _get(
        self, source: str, url: str, params: Params | None, headers: Mapping[str, str] | None
    ) -> Any:
        try:
            response = await self._http.get(url, params=params, headers=headers)
        except httpx.TimeoutException:
            raise SelectionError(f"{source}: timeout") from None
        except httpx.RequestError as exc:
            raise SelectionError(f"{source}: {type(exc).__name__}: {exc}") from None
        self.sources.append(
            RawSource(
                name=source,
                url=str(response.request.url),
                status=response.status_code,
                fetched_at=datetime.now(UTC),
                body=response.text,
                sha256=hashlib.sha256(response.content).hexdigest(),
            )
        )
        if response.status_code != httpx.codes.OK:
            raise SelectionError(
                f"{source}: HTTP {response.status_code}: {_snippet(response.text)}",
                retry_after_s=_retry_after(response),
            )
        try:
            return json.loads(response.content)
        except ValueError:
            raise SelectionError(f"{source}: response is not JSON: {_snippet(response.text)}") from None


async def _check_category_ids(fetch: _Fetcher, config: SelectionConfig) -> None:
    source = "coingecko.categories"
    body = await fetch.coingecko(source, "/coins/categories/list")
    known = {_text(source, row, "category_id") for row in _array(source, body, "categories")}
    missing = [category for category in config.excluded_categories if category not in known]
    if missing:
        raise SelectionError(f"{source}: excluded category ids not found: {', '.join(missing)}")


async def _top_coins(fetch: _Fetcher, config: SelectionConfig) -> list[_Coin]:
    source = "coingecko.markets"
    params: dict[str, str | int] = {
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": config.top_n,
        "page": 1,
    }
    body = await fetch.coingecko(source, "/coins/markets", params)
    coins = [
        _Coin(
            market_cap_rank=_rank(source, row),
            symbol=_text(source, row, "symbol").upper(),
            coingecko_id=_text(source, row, "id"),
            name=_text(source, row, "name"),
            market_cap_usd=_number(source, row, "market_cap"),
        )
        for row in _array(source, body, "coins")
    ]
    counts = Counter(coin.coingecko_id for coin in coins)
    duplicates = sorted(coin_id for coin_id, n in counts.items() if n > 1)
    if duplicates:
        raise SelectionError(f"{source}: coin ids listed more than once: {', '.join(duplicates)}")
    coins.sort(key=lambda coin: coin.market_cap_rank)
    return coins[: config.top_n]


async def _exclude_categories(fetch: _Fetcher, config: SelectionConfig, coins: list[_Coin]) -> None:
    """The reason names the first configured category that contains the coin."""
    category_of: dict[str, str] = {}
    for category in config.excluded_categories:
        source = f"coingecko.category:{category}"
        params: dict[str, str | int] = {
            "vs_currency": "usd",
            "category": category,
            "order": "market_cap_desc",
            "per_page": COINGECKO_MAX_PER_PAGE,
            "page": 1,
        }
        body = await fetch.coingecko(source, "/coins/markets", params)
        # An empty answer would let every member through, so it fails instead of meaning "no members".
        for row in _array(source, body, "coins"):
            category_of.setdefault(_text(source, row, "id"), category)
    for coin in coins:
        if coin.coingecko_id in category_of:
            coin.reason = f"category:{category_of[coin.coingecko_id]}"


def _exclude_duplicate_symbols(coins: list[_Coin]) -> None:
    """A symbol belongs to its highest-ranked coin, even when that coin is excluded for another reason."""
    owners: set[str] = set()
    for coin in coins:
        if coin.symbol in owners and coin.reason is None:
            coin.reason = "duplicate_symbol"
        owners.add(coin.symbol)


async def _check_binance(fetch: _Fetcher, config: SelectionConfig, coins: list[_Coin]) -> None:
    """Pair listed (24 h ticker), pair trading (exchangeInfo), 24 h quote volume."""
    source = "binance.ticker_24hr"
    tickers = {
        _text(source, row, "symbol"): row
        for row in _array(source, await fetch.binance(source, "/api/v3/ticker/24hr"), "tickers")
    }
    listed: list[tuple[_Coin, str, float]] = []
    for coin in _pending(coins):
        pair = f"{coin.symbol}{config.quote}"
        if pair not in tickers:
            coin.reason = "no_binance_pair"
            continue
        volume = _number(source, tickers[pair], "quoteVolume")
        coin.binance_symbol, coin.binance_volume_usd = pair, volume
        listed.append((coin, pair, volume))
    if not listed:
        return

    source = "binance.exchange_info"
    # One unknown symbol fails the whole request (HTTP 400), so only symbols seen in the ticker are sent.
    symbols = [pair for _, pair, _ in listed]
    params = {"symbols": json.dumps(symbols, separators=(",", ":"))}
    body = await fetch.binance(source, "/api/v3/exchangeInfo", params)
    rows = body.get("symbols") if isinstance(body, dict) else None
    statuses = {
        _text(source, row, "symbol"): _text(source, row, "status") for row in _array(source, rows, "symbols")
    }
    missing = [symbol for symbol in symbols if symbol not in statuses]
    if missing:
        raise SelectionError(f"{source}: no status for {', '.join(missing)}")
    for coin, pair, volume in listed:
        coin.binance_status = statuses[pair]
        if statuses[pair] != "TRADING":
            coin.reason = "binance_not_trading"
        elif volume < config.min_binance_volume_usd:
            coin.reason = "binance_volume_below_min"


async def _check_indodax(fetch: _Fetcher, coins: list[_Coin]) -> None:
    source = "indodax.pairs"
    idr_pairs: dict[str, Any] = {}
    for row in _array(source, await fetch.indodax(source, "/api/pairs"), "pairs"):
        traded = _text(source, row, "traded_currency")
        if _text(source, row, "base_currency").lower() == _INDODAX_QUOTE:
            idr_pairs.setdefault(traded.upper(), row)
    for coin in _pending(coins):
        if coin.symbol in idr_pairs:
            coin.indodax_pair = _text(source, idr_pairs[coin.symbol], "symbol")
        else:
            coin.reason = "no_indodax_idr_pair"


async def _check_history(
    fetch: _Fetcher, config: SelectionConfig, coins: list[_Coin], as_of: datetime
) -> None:
    minimum = timedelta(days=config.min_history_days)
    for coin in _pending(coins):
        pair = f"{coin.symbol}{config.quote}"
        source = f"binance.klines:{pair}"
        params: dict[str, str | int] = {"symbol": pair, "interval": "1d", "startTime": 0, "limit": 1}
        opened_at = _first_open(source, await fetch.binance(source, "/api/v3/klines", params))
        coin.first_daily_open = opened_at.date()
        if as_of - opened_at < minimum:
            coin.reason = "history_too_short"


def _pending(coins: list[_Coin]) -> list[_Coin]:
    """Coins that passed every check so far, in market-cap order."""
    return [coin for coin in coins if coin.reason is None]


def _join(base: str, path: str) -> str:
    return f"{base.rstrip('/')}{path}"


def _array(source: str, value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise SelectionError(f"{source}: expected a JSON array of {what}, got: {_dump(value)}")
    if not value:
        raise SelectionError(f"{source}: no {what}")
    return value


def _text(source: str, row: Any, key: str) -> str:
    value = row.get(key) if isinstance(row, dict) else None
    if not isinstance(value, str) or not value:
        raise SelectionError(f"{source}: entry without a valid {key!r}: {_dump(row)}")
    return value


def _rank(source: str, row: Any) -> int:
    value = row.get("market_cap_rank") if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SelectionError(f"{source}: entry without a valid 'market_cap_rank': {_dump(row)}")
    return value


def _number(source: str, row: Any, key: str) -> float:
    """A finite number >= 0. Binance sends numbers as strings, CoinGecko as JSON numbers."""
    value = row.get(key) if isinstance(row, dict) else None
    number = math.nan
    if isinstance(value, str | int | float) and not isinstance(value, bool):
        with suppress(ValueError):
            number = float(value)
    if not (math.isfinite(number) and number >= 0):
        raise SelectionError(f"{source}: entry without a valid {key!r}: {_dump(row)}")
    return number


def _first_open(source: str, body: Any) -> datetime:
    """Open time of the first kline row (``[open_time_ms, open, high, ...]``)."""
    first = body[0] if isinstance(body, list) and body else None
    open_ms = first[0] if isinstance(first, list) and first else None
    if not isinstance(open_ms, bool) and isinstance(open_ms, int) and open_ms >= 0:
        with suppress(OverflowError):
            return _EPOCH + timedelta(milliseconds=open_ms)
    raise SelectionError(f"{source}: no daily candle with a valid open time: {_dump(body)}")


def _retry_after(response: httpx.Response) -> float | None:
    """Retry-After in seconds; the HTTP-date form is ignored."""
    try:
        seconds = float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _dump(value: Any) -> str:
    return _snippet(json.dumps(value))


def _snippet(text: str) -> str:
    return " ".join(text[:_SNIPPET_CHARS].split())

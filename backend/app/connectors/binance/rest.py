"""Binance REST market data client: klines and order book depth snapshots.

Every request passes a shared request-weight bucket and a circuit breaker. Binance answers 429 when the
weight limit is exceeded and 418 when an IP keeps sending after 429 (temporary ban); both carry
``Retry-After``. They are transient for the retry logic, but a 418 also opens the circuit so no process
keeps hitting a banned IP.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import structlog

from app.core.resilience.backoff import TransientError
from app.market.candles import Candle, CandleValidationError, parse_rest_kline
from app.market.orderbook import OrderBook, parse_depth

if TYPE_CHECKING:
    from app.core.resilience.circuit_breaker import CircuitBreaker
    from app.core.resilience.rate_limiter import TokenBucket
    from app.market.timeframes import Timeframe

log = structlog.get_logger(__name__)

KLINES_WEIGHT = 2
KLINES_MAX_LIMIT = 1000
# Universe discovery (M8): request weights of the all-symbol endpoints (Binance docs, Dec 2026).
EXCHANGE_INFO_WEIGHT = 20
TICKER_24HR_ALL_WEIGHT = 80
BOOK_TICKER_ALL_WEIGHT = 4
# GET /api/v3/depth request weight by ``limit`` (upper bound of each tier, weight).
DEPTH_WEIGHTS = ((100, 5), (500, 25), (1000, 50), (5000, 250))
DEPTH_MAX_LIMIT = DEPTH_WEIGHTS[-1][0]
_WEIGHT_WARNING_RATIO = 0.8
_BINANCE_WEIGHT_LIMIT = 6000


class BinanceRequestError(Exception):
    """Request rejected (HTTP 4xx other than 429/418); retrying will not help."""

    def __init__(self, path: str, status: int, message: str) -> None:
        super().__init__(f"binance {path} failed with HTTP {status}: {message}")
        self.status = status


def depth_weight(limit: int) -> int:
    for upper, weight in DEPTH_WEIGHTS:
        if limit <= upper:
            return weight
    raise ValueError(f"depth limit {limit} above {DEPTH_MAX_LIMIT}")


def is_binance_failure(exc: Exception) -> bool:
    """Errors that count against the circuit breaker (the service, not our request, is the problem)."""
    return isinstance(exc, TransientError)


class BinanceRestClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        base_url: str,
        weight_bucket: TokenBucket,
        breaker: CircuitBreaker,
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._bucket = weight_bucket
        self._breaker = breaker
        self.invalid_rows = 0

    async def klines(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start_ms: int,
        end_ms: int,
        limit: int = KLINES_MAX_LIMIT,
    ) -> list[Candle]:
        """Closed and open candles with ``start_ms <= open_time <= end_ms`` (at most ``limit``)."""
        params = {
            "symbol": symbol,
            "interval": timeframe.value,
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": min(limit, KLINES_MAX_LIMIT),
        }
        rows = await self._get("/api/v3/klines", params, weight=KLINES_WEIGHT)
        if not isinstance(rows, list):
            raise TransientError("binance /api/v3/klines returned a non-list body")
        result: list[Candle] = []
        for row in rows:
            try:
                result.append(parse_rest_kline(symbol, timeframe, row))
            except CandleValidationError as exc:
                # Skipped rows become holes that gap repair recognises as unfillable.
                self.invalid_rows += 1
                log.warning(
                    "invalid kline from binance skipped", detail=str(exc), total_invalid=self.invalid_rows
                )
        return result

    async def depth(self, symbol: str, *, limit: int) -> OrderBook:
        """Order book snapshot with up to ``limit`` levels per side. Raises ``BookValidationError``."""
        if not 1 <= limit <= DEPTH_MAX_LIMIT:
            raise ValueError(f"depth limit must be 1..{DEPTH_MAX_LIMIT}")
        body = await self._get(
            "/api/v3/depth", {"symbol": symbol, "limit": limit}, weight=depth_weight(limit)
        )
        return parse_depth(symbol, body)

    # --- universe discovery (M8): raw JSON bodies, parsed by app.universe.discovery ---------------------

    async def exchange_info(self) -> Any:
        """``GET /api/v3/exchangeInfo`` for every symbol (weight 20)."""
        return await self._get("/api/v3/exchangeInfo", {}, weight=EXCHANGE_INFO_WEIGHT)

    async def ticker_24hr(self) -> Any:
        """``GET /api/v3/ticker/24hr`` for every symbol (weight 80)."""
        return await self._get("/api/v3/ticker/24hr", {}, weight=TICKER_24HR_ALL_WEIGHT)

    async def book_ticker(self) -> Any:
        """``GET /api/v3/ticker/bookTicker`` for every symbol (weight 4)."""
        return await self._get("/api/v3/ticker/bookTicker", {}, weight=BOOK_TICKER_ALL_WEIGHT)

    async def first_daily_open(self, symbol: str) -> int | None:
        """Open time (ms) of the first 1d candle of ``symbol`` (the listing day); None without candles."""
        body = await self._get(
            "/api/v3/klines",
            {"symbol": symbol, "interval": "1d", "startTime": 0, "limit": 1},
            weight=KLINES_WEIGHT,
        )
        if not isinstance(body, list):
            raise TransientError("binance /api/v3/klines returned a non-list body")
        if not body:
            return None
        first = body[0]
        open_ms = first[0] if isinstance(first, list) and first else None
        if isinstance(open_ms, bool) or not isinstance(open_ms, int) or open_ms < 0:
            raise BinanceRequestError("/api/v3/klines", 200, f"first row without an open time: {first!r:.80}")
        return open_ms

    async def _get(self, path: str, params: dict[str, Any], *, weight: int) -> Any:
        await self._bucket.acquire(weight, max_wait_s=120)
        return await self._breaker.call(lambda: self._request(path, params))

    async def _request(self, path: str, params: dict[str, Any]) -> Any:
        try:
            response = await self._http.get(f"{self._base}{path}", params=params)
        except httpx.TimeoutException:
            raise TransientError(f"binance {path}: timeout") from None
        except httpx.TransportError as exc:
            raise TransientError(f"binance {path}: {type(exc).__name__}: {exc}") from None

        used = response.headers.get("x-mbx-used-weight-1m")
        if used and used.isdigit() and int(used) > _BINANCE_WEIGHT_LIMIT * _WEIGHT_WARNING_RATIO:
            log.warning("binance request weight high for this IP", used_weight_1m=int(used))

        if response.status_code == 200:
            return response.json()
        retry_after = _retry_after(response)
        if response.status_code in (418, 429):
            kind = "IP banned for exceeding rate limits" if response.status_code == 418 else "rate limited"
            raise TransientError(
                f"binance {path}: HTTP {response.status_code} ({kind})", retry_after_s=retry_after
            )
        if response.status_code >= 500:
            raise TransientError(f"binance {path}: HTTP {response.status_code}", retry_after_s=retry_after)
        raise BinanceRequestError(path, response.status_code, response.text[:200])


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None

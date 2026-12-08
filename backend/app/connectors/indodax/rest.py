"""Indodax public REST client: OHLC history for IDR markets.

Endpoint ``GET /tradingview/history_v2?symbol=BTCIDR&tf=1&from=<s>&to=<s>`` (official public API docs,
"OHLC History"). Observed behaviour, which this client is built around:
- bars carry ``Time`` (open time, seconds), ``Open``/``High``/``Low``/``Close`` (numbers) and ``Volume``
  (base asset, string); quote volume, trade count and taker volumes are not reported (stored as NULL);
- periods without trades are returned as zero-volume bars, so a healthy series has no holes;
- the still-open current bar is included; it is dropped here;
- one response covers at most a fixed time span and returns the most recent part of a longer range
  (measured 2026-12-08: 9 days for 1m, 5m and 15m; 27 days for 1h; about 552 days for 4h; 10 years for
  1d). Requests are therefore made in windows that fit inside that span (``MAX_SPAN_MS``), which also gives
  the "first candles after start" contract of ``CandleSync``;
- weekly bars start on Thursday (epoch-aligned), unlike Binance (Monday); 1w is therefore not collected.

Public API limit: 180 requests per minute. Requests pass a shared token bucket and a circuit breaker.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import structlog

from app.core.resilience.backoff import TransientError
from app.market.candles import Candle, CandleValidationError
from app.market.timeframes import DAY_MS, Timeframe, close_time_for, floor_open_time

if TYPE_CHECKING:
    from app.core.clock import Clock
    from app.core.resilience.circuit_breaker import CircuitBreaker
    from app.core.resilience.rate_limiter import TokenBucket

log = structlog.get_logger(__name__)

TIMEFRAME_CODES: dict[Timeframe, str] = {
    Timeframe.M1: "1",
    Timeframe.M5: "5",  # works, although the documented list starts at 15
    Timeframe.M15: "15",
    Timeframe.H1: "60",
    Timeframe.H4: "240",
    Timeframe.D1: "1D",
}
INDODAX_TIMEFRAMES: tuple[Timeframe, ...] = tuple(TIMEFRAME_CODES)
PAGE_BARS = 5000
# Window per request, below the span one response covers (see module docstring), with a margin.
MAX_SPAN_MS: dict[Timeframe, int] = {
    Timeframe.M1: 8 * DAY_MS,
    Timeframe.M5: 8 * DAY_MS,
    Timeframe.M15: 8 * DAY_MS,
    Timeframe.H1: 25 * DAY_MS,
    Timeframe.H4: 500 * DAY_MS,
    Timeframe.D1: 3000 * DAY_MS,
}
# The endpoint rejects ``from`` before 2000-01-01.
_EARLIEST_MS = 946_684_800_000


class IndodaxRequestError(Exception):
    """Request rejected (HTTP 4xx other than 403/429); retrying will not help."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"indodax request failed with HTTP {status}: {message}")
        self.status = status


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise CandleValidationError(f"not a number: {value!r}") from None


def parse_bar(symbol: str, timeframe: Timeframe, bar: Any) -> Candle:
    if not isinstance(bar, dict):
        raise CandleValidationError(f"unexpected indodax bar: {bar!r}"[:200])
    try:
        open_time = int(bar["Time"]) * 1000
        values = (_num(bar["Open"]), _num(bar["High"]), _num(bar["Low"]), _num(bar["Close"]))
        volume = _num(bar["Volume"])
    except (KeyError, TypeError, ValueError) as exc:
        raise CandleValidationError(f"malformed indodax bar: {exc!r}") from None
    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time_for(open_time, timeframe),
        open=values[0],
        high=values[1],
        low=values[2],
        close=values[3],
        volume=volume,
        quote_volume=None,
        trades=None,
        taker_buy_base=None,
        taker_buy_quote=None,
    ).validate()


class IndodaxRestClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        base_url: str,
        bucket: TokenBucket,
        breaker: CircuitBreaker,
        clock: Clock,
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._bucket = bucket
        self._breaker = breaker
        self._clock = clock
        self.invalid_rows = 0

    async def klines(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start_ms: int,
        end_ms: int,
        limit: int = PAGE_BARS,
    ) -> list[Candle]:
        """The first (at most ``limit``) closed candles with ``start_ms <= open_time <= end_ms``.

        Empty windows (before the listing date) are skipped until data is found or ``end_ms`` is reached.
        """
        code = TIMEFRAME_CODES.get(timeframe)
        if code is None:
            raise ValueError(f"indodax has no {timeframe} candles aligned like Binance")
        duration = timeframe.duration_ms
        now_ms = int(self._clock.time() * 1000)
        end = min(end_ms, floor_open_time(now_ms, timeframe) - duration)  # last closed candle
        start = floor_open_time(max(start_ms, _EARLIEST_MS), timeframe)
        if start < start_ms:
            start += duration
        page = max(1, min(limit, PAGE_BARS, MAX_SPAN_MS[timeframe] // duration))
        while start <= end:
            window_end = min(end, start + (page - 1) * duration)
            bars = await self._get(
                "/tradingview/history_v2",
                # ``to`` up to the end of the last bar's period, whether the bound is inclusive or not.
                {
                    "symbol": symbol,
                    "tf": code,
                    "from": start // 1000,
                    "to": (window_end + duration - 1) // 1000,
                },
            )
            result: list[Candle] = []
            for bar in bars:
                try:
                    candle = parse_bar(symbol, timeframe, bar)
                except CandleValidationError as exc:
                    self.invalid_rows += 1
                    log.warning(
                        "invalid bar from indodax skipped", detail=str(exc), total_invalid=self.invalid_rows
                    )
                    continue
                if start <= candle.open_time <= window_end:
                    result.append(candle)
            if result:
                result.sort(key=lambda c: c.open_time)
                return result[:page]
            start = window_end + duration
        return []

    async def _get(self, path: str, params: dict[str, Any]) -> list[Any]:
        await self._bucket.acquire(1, max_wait_s=120)
        return await self._breaker.call(lambda: self._request(path, params))

    async def _request(self, path: str, params: dict[str, Any]) -> list[Any]:
        try:
            response = await self._http.get(f"{self._base}{path}", params=params)
        except httpx.TimeoutException:
            raise TransientError(f"indodax {path}: timeout") from None
        except httpx.TransportError as exc:
            raise TransientError(f"indodax {path}: {type(exc).__name__}: {exc}") from None

        if response.status_code == 200:
            try:
                body = response.json()
            except ValueError:
                raise TransientError(f"indodax {path}: response is not JSON") from None
            if not isinstance(body, list):
                raise TransientError(f"indodax {path}: unexpected response {str(body)[:100]}")
            return body
        retry_after = _retry_after(response)
        # 403 is how Cloudflare in front of Indodax throttles or blocks; treat it like 429.
        if response.status_code in (403, 429) or response.status_code >= 500:
            raise TransientError(f"indodax {path}: HTTP {response.status_code}", retry_after_s=retry_after)
        raise IndodaxRequestError(response.status_code, response.text[:200])


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None

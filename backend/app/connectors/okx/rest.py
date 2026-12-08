"""OKX public REST client: best bid/ask per spot pair, the comparison price for Binance (blueprint §4.3).

``GET /api/v5/market/ticker?instId=BTC-USDT`` (public, no key; 20 requests per 2 s per IP). OKX answers
HTTP 200 with a non-zero ``code`` for rejected requests: ``51001`` unknown instrument (permanent),
``50011`` rate limited (transient).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from app.core.resilience.backoff import TransientError

if TYPE_CHECKING:
    from app.core.resilience.circuit_breaker import CircuitBreaker
    from app.core.resilience.rate_limiter import TokenBucket

_RATE_LIMITED = "50011"


class OkxRequestError(Exception):
    """Request rejected by OKX (unknown instrument, bad parameter); retrying will not help."""


@dataclass(frozen=True, slots=True)
class Quote:
    bid: float
    ask: float
    ts_ms: int

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2


def parse_ticker(data: Any) -> Quote:
    try:
        row = data["data"][0]
        bid, ask, ts = float(row["bidPx"]), float(row["askPx"]), int(row["ts"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise TransientError(f"okx ticker: unexpected response {str(data)[:120]}") from None
    if not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid < ask):
        raise TransientError(f"okx ticker: invalid quote bid={bid} ask={ask}")
    return Quote(bid=bid, ask=ask, ts_ms=ts)


class OkxRestClient:
    def __init__(
        self, http: httpx.AsyncClient, *, base_url: str, bucket: TokenBucket, breaker: CircuitBreaker
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._bucket = bucket
        self._breaker = breaker

    async def ticker(self, inst_id: str) -> Quote:
        await self._bucket.acquire(1, max_wait_s=30)
        return await self._breaker.call(lambda: self._request(inst_id))

    async def _request(self, inst_id: str) -> Quote:
        path = "/api/v5/market/ticker"
        try:
            response = await self._http.get(f"{self._base}{path}", params={"instId": inst_id})
        except httpx.TimeoutException:
            raise TransientError(f"okx {path}: timeout") from None
        except httpx.TransportError as exc:
            raise TransientError(f"okx {path}: {type(exc).__name__}: {exc}") from None
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientError(f"okx {path}: HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise TransientError(f"okx {path}: HTTP {response.status_code}, response is not JSON") from None
        code = str(body.get("code", "")) if isinstance(body, dict) else ""
        if code == _RATE_LIMITED:
            raise TransientError(f"okx {path}: rate limited")
        if response.status_code != 200 or code != "0":
            raise OkxRequestError(
                f"okx {path} {inst_id}: HTTP {response.status_code} code {code}: {body}"[:300]
            )
        return parse_ticker(body)

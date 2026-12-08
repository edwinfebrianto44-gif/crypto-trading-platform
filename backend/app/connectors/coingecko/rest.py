"""CoinGecko public REST client: aggregated USD prices (blueprint §4.1, §4.3).

``GET /api/v3/simple/price?ids=...&vs_currencies=usd&include_last_updated_at=true`` with every watched
asset plus ``tether`` in one call, so Binance USDT prices can be converted to USD. The keyless public API
is rate limited (HTTP 429 with ``Retry-After``) and its answers are cached for 30 to 60 seconds; the
ingestor calls it every 5 minutes (about 8,600 calls a month, within the free Demo plan's 10,000).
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


class CoinGeckoRequestError(Exception):
    """Request rejected (HTTP 4xx other than 429); retrying will not help."""


@dataclass(frozen=True, slots=True)
class AggregatePrice:
    usd: float
    updated_at_s: int


def parse_simple_price(body: Any) -> dict[str, AggregatePrice]:
    """Valid prices by CoinGecko ID; IDs without a usable price are left out."""
    if not isinstance(body, dict):
        raise TransientError(f"coingecko: unexpected response {str(body)[:120]}")
    prices: dict[str, AggregatePrice] = {}
    for coin_id, entry in body.items():
        try:
            usd, updated = float(entry["usd"]), int(entry["last_updated_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(usd) and usd > 0:
            prices[str(coin_id)] = AggregatePrice(usd=usd, updated_at_s=updated)
    return prices


class CoinGeckoClient:
    def __init__(
        self, http: httpx.AsyncClient, *, base_url: str, bucket: TokenBucket, breaker: CircuitBreaker
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._bucket = bucket
        self._breaker = breaker

    async def simple_price(self, ids: list[str]) -> dict[str, AggregatePrice]:
        await self._bucket.acquire(1, max_wait_s=60)
        return await self._breaker.call(lambda: self._request(ids))

    async def _request(self, ids: list[str]) -> dict[str, AggregatePrice]:
        path = "/api/v3/simple/price"
        params = {
            "ids": ",".join(sorted(set(ids))),
            "vs_currencies": "usd",
            "include_last_updated_at": "true",
            "precision": "full",
        }
        try:
            response = await self._http.get(f"{self._base}{path}", params=params)
        except httpx.TimeoutException:
            raise TransientError(f"coingecko {path}: timeout") from None
        except httpx.TransportError as exc:
            raise TransientError(f"coingecko {path}: {type(exc).__name__}: {exc}") from None
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientError(
                f"coingecko {path}: HTTP {response.status_code}", retry_after_s=_retry_after(response)
            )
        if response.status_code != 200:
            raise CoinGeckoRequestError(
                f"coingecko {path}: HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            body = response.json()
        except ValueError:
            raise TransientError(f"coingecko {path}: response is not JSON") from None
        return parse_simple_price(body)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None

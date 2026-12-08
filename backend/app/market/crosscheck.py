"""Cross-source price check (blueprint §4.3): Binance against OKX and CoinGecko.

Deviation is ``other / binance - 1`` in basis points, Binance being the mid of its latest order book. A check
is divergent (``PRICE_DIVERGENCE``) when ``|deviation| > max(minimum, 3 x typical Binance spread)``. The
minimum is 0.5% for OKX and 1% for CoinGecko, whose aggregate is cached and up to about 100 s old. Measured on
2026-12-09 in a calm market: OKX within 2 bps of Binance, CoinGecko within 16 bps. Starting values, to be
calibrated.

CoinGecko quotes USD; Binance quotes USDT. The CoinGecko price is converted with its own USDT price.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from app.repositories.market import MarketRef

MIN_DIVERGENCE_BPS = {"okx": 50.0, "coingecko": 100.0}
SPREAD_MULTIPLE = 3.0
# A check older than this no longer describes the market (OKX every 30 s, CoinGecko every 5 min).
MAX_CHECK_AGE_S = {"okx": 120.0, "coingecko": 900.0}
SOURCES = tuple(MIN_DIVERGENCE_BPS)


@dataclass(frozen=True, slots=True)
class PriceCheck:
    market_id: int
    ts: datetime
    source: str
    price: float
    reference_price: float
    deviation_bps: float
    threshold_bps: float

    @property
    def divergent(self) -> bool:
        return abs(self.deviation_bps) > self.threshold_bps


def split_pair(market: MarketRef) -> tuple[str, str] | None:
    """(base, quote) of a Binance symbol such as BTCUSDT; None if it does not start with the asset."""
    symbol = market.exchange_symbol
    if not symbol.startswith(market.asset) or len(symbol) == len(market.asset):
        return None
    return market.asset, symbol[len(market.asset) :]


def threshold_bps(source: str, typical_spread_bps: float | None) -> float:
    spread_part = SPREAD_MULTIPLE * typical_spread_bps if typical_spread_bps else 0.0
    return max(MIN_DIVERGENCE_BPS[source], spread_part)


def make_check(
    market_id: int,
    *,
    source: str,
    ts: datetime,
    price: float,
    reference_price: float,
    typical_spread_bps: float | None,
) -> PriceCheck:
    return PriceCheck(
        market_id=market_id,
        ts=ts,
        source=source,
        price=price,
        reference_price=reference_price,
        deviation_bps=(price / reference_price - 1) * 10_000,
        threshold_bps=threshold_bps(source, typical_spread_bps),
    )

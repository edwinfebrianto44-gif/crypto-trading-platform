"""Order book sampling for the ingestor.

- ``LatestBooks`` keeps the newest partial book per symbol from the WebSocket stream. The sampler stores
  only books younger than ``max_age_s``, and a book's receive time is its row key, so a stalled stream
  produces no rows instead of repeated stale ones.
- ``next_depth_limit`` picks the REST snapshot size per symbol: 1000 levels (weight 50) when they reach
  the widest depth band (+-2%) on both sides, otherwise 5000 levels (weight 250). Deep, tightly quoted
  books such as BTCUSDT need 5000; thinner ones do not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.market.orderbook import DEPTH_BANDS_PCT

if TYPE_CHECKING:
    from datetime import datetime

    from app.core.clock import Clock
    from app.market.orderbook import OrderBook

DEPTH_LIMITS = (1000, 5000)


@dataclass(frozen=True, slots=True)
class ReceivedBook:
    book: OrderBook
    received_at: datetime
    received_monotonic: float


@dataclass(slots=True)
class LatestBooks:
    clock: Clock
    max_age_s: float = 10.0
    _books: dict[str, ReceivedBook] = field(default_factory=dict)

    def update(self, book: OrderBook) -> None:
        self._books[book.symbol] = ReceivedBook(book, self.clock.now(), self.clock.monotonic())

    def fresh(self) -> list[ReceivedBook]:
        now = self.clock.monotonic()
        return [b for b in self._books.values() if now - b.received_monotonic <= self.max_age_s]


def _reaches(book: OrderBook, levels: int, pct: float) -> bool:
    """Whether the first ``levels`` levels of each side reach ``pct`` from mid (or hold the whole side)."""
    mid = (book.bids[0][0] + book.asks[0][0]) / 2
    bids, asks = book.bids[:levels], book.asks[:levels]
    bid_ok = len(book.bids) < levels or bids[-1][0] <= mid * (1 - pct / 100)
    ask_ok = len(book.asks) < levels or asks[-1][0] >= mid * (1 + pct / 100)
    return bid_ok and ask_ok


def next_depth_limit(book: OrderBook) -> int:
    widest = DEPTH_BANDS_PCT[-1]
    for limit in DEPTH_LIMITS[:-1]:
        if _reaches(book, limit, widest):
            return limit
    return DEPTH_LIMITS[-1]

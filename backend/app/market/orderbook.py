"""Order book snapshots: parsing, validation, and spread/depth metrics.

Both Binance sources share one payload shape (``lastUpdateId``, ``bids``, ``asks`` as ``[price, qty]``
strings): the REST ``/api/v3/depth`` response and the ``<symbol>@depth20@1000ms`` partial book stream.

Depth within a band (for example +-1% of mid) is only reported when the snapshot reaches the band edge or
holds the whole side of the book. A truncated snapshot that stops inside the band gives ``None``, never a
number that silently undercounts liquidity.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Any

DEPTH_BANDS_PCT = (1.0, 2.0)


class BookValidationError(ValueError):
    pass


Level = tuple[float, float]


@dataclass(frozen=True, slots=True)
class OrderBook:
    symbol: str
    bids: tuple[Level, ...]  # best (highest) price first
    asks: tuple[Level, ...]  # best (lowest) price first
    last_update_id: int

    def validate(self) -> OrderBook:
        problems: list[str] = []
        if not self.bids or not self.asks:
            problems.append("empty side")
        for side, levels, descending in (("bid", self.bids, True), ("ask", self.asks, False)):
            if not all(math.isfinite(p) and math.isfinite(q) and p > 0 and q > 0 for p, q in levels):
                problems.append(f"non-positive or non-finite {side} level")
                continue
            prices = [p for p, _ in levels]
            ordered = all(a > b for a, b in itertools.pairwise(prices))
            if descending and not ordered:
                problems.append("bids not strictly descending")
            ascending = all(a < b for a, b in itertools.pairwise(prices))
            if not descending and not ascending:
                problems.append("asks not strictly ascending")
        if not problems and self.bids[0][0] >= self.asks[0][0]:
            problems.append("crossed book (best bid >= best ask)")
        if problems:
            raise BookValidationError(f"{self.symbol} book {self.last_update_id}: {'; '.join(problems)}")
        return self


@dataclass(frozen=True, slots=True)
class BookMetrics:
    best_bid: float
    best_ask: float
    best_bid_qty: float
    best_ask_qty: float
    mid: float
    spread_bps: float
    bid_levels: int
    ask_levels: int
    # Quote-currency notional of every level in the snapshot (top 20 for the stream, up to 5000 for REST).
    bid_notional: float
    ask_notional: float
    # How far the snapshot reaches from mid, in percent.
    bid_reach_pct: float
    ask_reach_pct: float
    bid_depth_1pct: float | None
    ask_depth_1pct: float | None
    bid_depth_2pct: float | None
    ask_depth_2pct: float | None

    @property
    def covers_all_bands(self) -> bool:
        return None not in (
            self.bid_depth_1pct,
            self.ask_depth_1pct,
            self.bid_depth_2pct,
            self.ask_depth_2pct,
        )


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise BookValidationError(f"not a number: {value!r}") from None


def _levels(raw: Any, side: str) -> tuple[Level, ...]:
    if not isinstance(raw, list):
        raise BookValidationError(f"{side} is not a list")
    levels: list[Level] = []
    for entry in raw:
        if not isinstance(entry, list | tuple) or len(entry) < 2:
            raise BookValidationError(f"malformed {side} level: {entry!r}"[:200])
        levels.append((_num(entry[0]), _num(entry[1])))
    return tuple(levels)


def parse_depth(symbol: str, data: Any) -> OrderBook:
    """REST depth response or partial book stream ``data``."""
    if not isinstance(data, dict):
        raise BookValidationError(f"{symbol}: depth payload is not an object")
    try:
        last_update_id = int(data["lastUpdateId"])
    except (KeyError, TypeError, ValueError):
        raise BookValidationError(f"{symbol}: missing lastUpdateId") from None
    return OrderBook(
        symbol=symbol,
        bids=_levels(data.get("bids"), "bids"),
        asks=_levels(data.get("asks"), "asks"),
        last_update_id=last_update_id,
    ).validate()


def _band_depth(levels: tuple[Level, ...], edge: float, *, bids: bool, complete: bool) -> float | None:
    reached = levels[-1][0] <= edge if bids else levels[-1][0] >= edge
    if not (reached or complete):
        return None
    inside = (p * q for p, q in levels if (p >= edge if bids else p <= edge))
    return math.fsum(inside)


def book_metrics(book: OrderBook, *, requested_levels: int) -> BookMetrics:
    """Metrics for a validated book. A side with fewer levels than requested is the whole book side."""
    best_bid, best_bid_qty = book.bids[0]
    best_ask, best_ask_qty = book.asks[0]
    mid = (best_bid + best_ask) / 2
    complete_bids = len(book.bids) < requested_levels
    complete_asks = len(book.asks) < requested_levels
    depth: dict[str, float | None] = {}
    for pct in DEPTH_BANDS_PCT:
        depth[f"bid_{pct:g}"] = _band_depth(
            book.bids, mid * (1 - pct / 100), bids=True, complete=complete_bids
        )
        depth[f"ask_{pct:g}"] = _band_depth(
            book.asks, mid * (1 + pct / 100), bids=False, complete=complete_asks
        )
    return BookMetrics(
        best_bid=best_bid,
        best_ask=best_ask,
        best_bid_qty=best_bid_qty,
        best_ask_qty=best_ask_qty,
        mid=mid,
        spread_bps=(best_ask - best_bid) / mid * 10_000,
        bid_levels=len(book.bids),
        ask_levels=len(book.asks),
        bid_notional=math.fsum(p * q for p, q in book.bids),
        ask_notional=math.fsum(p * q for p, q in book.asks),
        bid_reach_pct=(mid - book.bids[-1][0]) / mid * 100,
        ask_reach_pct=(book.asks[-1][0] - mid) / mid * 100,
        bid_depth_1pct=depth["bid_1"],
        ask_depth_1pct=depth["ask_1"],
        bid_depth_2pct=depth["bid_2"],
        ask_depth_2pct=depth["ask_2"],
    )

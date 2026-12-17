"""Universe rules (M8, SPEC §B.7): which Binance pairs may enter the dynamic watchlist.

The filters run in ``FILTER_ORDER`` and a pair records the first one it fails (SPEC: "first failure
recorded"); later filters are not evaluated for it. Only pairs quoted in ``UniverseRules.quote`` are
evaluated: the snapshot keeps one row per asset and venue, so the quote picks the pair that represents the
asset.

1. ``status``: the pair is ``TRADING``.
2. ``spot``: spot trading is allowed.
3. ``stable_or_pegged``: the base is no stablecoin, fiat- or gold-backed, wrapped or staked token (list).
4. ``stock_token``: the base is no tokenized stock or ETF (list, e.g. ``NVDAB``).
5. ``leveraged``: the base is no leveraged token, i.e. another listed base plus a suffix (``BTCUP``,
   ``ETHBEAR``). ``JUP`` and ``SYRUP`` end in ``UP``, but ``J`` and ``SYR`` are no listed bases.
6. ``symbol``: the base is a valid asset symbol (2-15 of A-Z, 0-9, the rule of ``app/schemas/watchlist.py``
   and ``NotificationRequest.holding_asset``); Binance also lists one-letter bases (``S``) and bases written
   in Chinese characters.
7. ``volume``: 24 h quote volume >= ``min_quote_volume_usd`` (USDT counted as USD; unknown fails).
8. ``spread``: best bid/ask spread <= ``max_spread_bps`` of the mid price (unknown or crossed book fails).
9. ``listing_age``: whole days since the first daily candle >= ``min_listing_days`` (unknown fails; skipped
   when the minimum is 0).
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from app.schemas.universe import load_universe_file

if TYPE_CHECKING:
    from pathlib import Path

    from app.core.config import UniverseSettings

ASSET_SYMBOL = re.compile(r"[A-Z0-9]{2,15}")
_QUOTE = re.compile(r"[A-Z0-9]{2,10}")
_SUFFIX = re.compile(r"[A-Z]{2,10}")


class Filter(StrEnum):
    STATUS = "status"
    SPOT = "spot"
    STABLE_OR_PEGGED = "stable_or_pegged"
    STOCK_TOKEN = "stock_token"  # noqa: S105 - filter name (tokenized stock), not a credential
    LEVERAGED = "leveraged"
    SYMBOL = "symbol"
    VOLUME = "volume"
    SPREAD = "spread"
    LISTING_AGE = "listing_age"


FILTER_ORDER: tuple[Filter, ...] = tuple(Filter)
# A pair failing one of these has no usable market data or no valid asset symbol, so it is never included,
# not even for a holding, user entry, seed or paper-run asset.
HARD_FILTERS: frozenset[Filter] = frozenset({Filter.STATUS, Filter.SPOT, Filter.SYMBOL})


@dataclass(frozen=True, slots=True)
class UniverseRules:
    quote: str
    stable_or_pegged: frozenset[str]
    stock_tokens: frozenset[str]
    leveraged_suffixes: tuple[str, ...]
    min_quote_volume_usd: float
    max_spread_bps: float
    min_listing_days: int
    top_n: int

    def __post_init__(self) -> None:
        if not _QUOTE.fullmatch(self.quote):
            raise ValueError("quote must be an upper-case symbol such as USDT")
        if not self.leveraged_suffixes or not all(_SUFFIX.fullmatch(s) for s in self.leveraged_suffixes):
            raise ValueError("leveraged_suffixes must be upper-case suffixes such as UP")
        if not (math.isfinite(self.min_quote_volume_usd) and self.min_quote_volume_usd >= 0):
            raise ValueError("min_quote_volume_usd must be a finite number >= 0")
        if not (math.isfinite(self.max_spread_bps) and self.max_spread_bps > 0):
            raise ValueError("max_spread_bps must be a finite number > 0")
        if self.min_listing_days < 0:
            raise ValueError("min_listing_days must be >= 0")
        if self.top_n < 1:
            raise ValueError("top_n must be at least 1")


def load_rules(path: Path, settings: UniverseSettings) -> UniverseRules:
    """Symbol lists from ``config/universe.yaml``, thresholds from the ``UNIVERSE_*`` settings."""
    spec = load_universe_file(path)
    return UniverseRules(
        quote=spec.quote,
        stable_or_pegged=frozenset(spec.stable_or_pegged),
        stock_tokens=frozenset(spec.stock_tokens),
        leveraged_suffixes=tuple(spec.leveraged_suffixes),
        min_quote_volume_usd=settings.min_quote_volume_usd,
        max_spread_bps=settings.max_spread_bps,
        min_listing_days=settings.min_listing_days,
        top_n=settings.top_n,
    )


@dataclass(frozen=True, slots=True)
class PairInfo:
    """One exchange pair as reported. ``quote_volume`` is the 24 h volume in the quote asset; ``bid``/``ask``
    the best prices (None: not reported); ``first_open_ms`` the open time of the first daily candle (None:
    not fetched)."""

    symbol: str
    base: str
    quote: str
    status: str
    spot: bool
    quote_volume: float | None
    bid: float | None
    ask: float | None
    first_open_ms: int | None


def spread_bps(bid: float | None, ask: float | None) -> float | None:
    """``(ask - bid) / mid`` in basis points; None without two positive prices or with a crossed book."""
    if bid is None or ask is None:
        return None
    if not (math.isfinite(bid) and math.isfinite(ask)) or bid <= 0 or ask < bid:
        return None
    return (ask - bid) / ((ask + bid) / 2) * 10_000


def listing_age_days(first_open_ms: int | None, today: date) -> int | None:
    """Whole days from the UTC date of the first daily candle to ``today``; a later first candle counts
    as 0."""
    if first_open_ms is None:
        return None
    listed = datetime.fromtimestamp(first_open_ms / 1000, UTC).date()
    return max(0, (today - listed).days)


def is_leveraged(base: str, suffixes: Collection[str], listed_bases: Collection[str]) -> bool:
    """True for ``<listed base><suffix>``, e.g. ``BTCUP`` when ``BTC`` is a listed base."""
    for suffix in suffixes:
        if base.endswith(suffix) and len(base) > len(suffix) and base[: -len(suffix)] in listed_bases:
            return True
    return False


def first_failure(
    pair: PairInfo, rules: UniverseRules, *, today: date, listed_bases: Collection[str]
) -> Filter | None:
    """The first filter of ``FILTER_ORDER`` that ``pair`` fails, or None when it passes all of them.

    ``listed_bases``: every base asset of the exchange (any quote or status), for the leveraged-token rule.
    """
    if pair.status != "TRADING":
        return Filter.STATUS
    if not pair.spot:
        return Filter.SPOT
    if pair.base in rules.stable_or_pegged:
        return Filter.STABLE_OR_PEGGED
    if pair.base in rules.stock_tokens:
        return Filter.STOCK_TOKEN
    if is_leveraged(pair.base, rules.leveraged_suffixes, listed_bases):
        return Filter.LEVERAGED
    if not ASSET_SYMBOL.fullmatch(pair.base):
        return Filter.SYMBOL
    if pair.quote_volume is None or pair.quote_volume < rules.min_quote_volume_usd:
        return Filter.VOLUME
    spread = spread_bps(pair.bid, pair.ask)
    if spread is None or spread > rules.max_spread_bps:
        return Filter.SPREAD
    if rules.min_listing_days > 0:
        age = listing_age_days(pair.first_open_ms, today)
        if age is None or age < rules.min_listing_days:
            return Filter.LISTING_AGE
    return None

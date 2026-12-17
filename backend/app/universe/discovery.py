"""Universe discovery from exchange responses (M8, SPEC §B.7); no I/O.

The runner fetches Binance ``/api/v3/exchangeInfo``, ``/api/v3/ticker/24hr`` and
``/api/v3/ticker/bookTicker`` (all symbols), then:

1. ``pairs = pairs_from_binance(exchange_info, ticker_24h, book_ticker)``;
2. ``pairs_needing_first_open(pairs, rules, today=...)``: the pairs that passed every filter before the
   listing age; for each it fetches ``/api/v3/klines?symbol=<S>&interval=1d&startTime=0&limit=1`` (weight 2)
   and parses the body with ``first_open_from_klines`` (the value never changes, so it can be cached);
3. ``evaluate(with_first_opens(pairs, opens), rules, today=..., always=...)``: one ``Candidate`` per evaluated
   pair, to be stored in ``universe_snapshots``;
4. ``idr_pairs_from_indodax(ticker_all)`` (Indodax ``/api/ticker_all``) for the ``<ASSET>IDR`` markets.

Parsing follows ``app/paper/universe.py``: a response of the wrong shape raises ``DiscoveryError`` and nothing
is guessed. A missing or unparsable number of one pair becomes None, which fails that pair's filter.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from app.universe.filters import (
    ASSET_SYMBOL,
    HARD_FILTERS,
    Filter,
    PairInfo,
    UniverseRules,
    first_failure,
    listing_age_days,
    spread_bps,
)

BINANCE = "binance"
INDODAX = "indodax"
INDODAX_QUOTE = "idr"
_SNIPPET_CHARS = 200


class DiscoveryError(Exception):
    """An exchange response has the wrong shape; the discovery of this day did not happen."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """One evaluated pair, as stored in ``universe_snapshots``.

    ``rank``: position by quote volume among the pairs that passed every filter (1 = highest), else None.
    ``filters_failed``: the first failed filter (SPEC: first failure recorded), empty when all passed.
    ``included``: in the top ``top_n``, or an ``always`` asset whose pair is tradable (no ``HARD_FILTERS``
    failure). ``quote_volume_usd`` is the quote volume with USDT counted as USD.
    """

    venue: str
    asset: str
    exchange_symbol: str
    rank: int | None
    quote_volume_usd: float | None
    spread_bps: float | None
    listing_age_days: int | None
    filters_failed: tuple[str, ...]
    included: bool


def pairs_from_binance(exchange_info: Any, ticker_24h: Any, book_ticker: Any) -> list[PairInfo]:
    """Every ``exchangeInfo`` symbol (any quote or status) with its 24 h quote volume and best bid/ask.

    Ticker and book rows of symbols missing from ``exchangeInfo`` are ignored; ``first_open_ms`` is None.
    """
    entries = exchange_info.get("symbols") if isinstance(exchange_info, dict) else None
    if not isinstance(entries, list) or not entries:
        raise DiscoveryError(f"exchangeInfo: no symbol list: {_snippet(exchange_info)}")
    tickers = _rows_by_symbol("ticker/24hr", ticker_24h)
    books = _rows_by_symbol("bookTicker", book_ticker)
    pairs: list[PairInfo] = []
    seen: set[str] = set()
    for entry in entries:
        symbol = _text("exchangeInfo", entry, "symbol")
        if symbol in seen:
            raise DiscoveryError(f"exchangeInfo: symbol {symbol} listed twice")
        seen.add(symbol)
        ticker, book = tickers.get(symbol), books.get(symbol)
        pairs.append(
            PairInfo(
                symbol=symbol,
                base=_text("exchangeInfo", entry, "baseAsset"),
                quote=_text("exchangeInfo", entry, "quoteAsset"),
                status=_text("exchangeInfo", entry, "status"),
                spot=_spot_allowed(entry),
                quote_volume=_number(ticker, "quoteVolume"),
                bid=_number(book, "bidPrice"),
                ask=_number(book, "askPrice"),
                first_open_ms=None,
            )
        )
    return pairs


def first_open_from_klines(body: Any) -> int | None:
    """Open time (ms) of the first row of a ``/api/v3/klines`` answer; None for an empty answer."""
    if not isinstance(body, list):
        raise DiscoveryError(f"klines: expected a JSON array, got: {_snippet(body)}")
    if not body:
        return None
    first = body[0]
    open_ms = first[0] if isinstance(first, list) and first else None
    if isinstance(open_ms, bool) or not isinstance(open_ms, int) or open_ms < 0:
        raise DiscoveryError(f"klines: first row without a valid open time: {_snippet(first)}")
    return open_ms


def with_first_opens(pairs: Sequence[PairInfo], first_opens: Mapping[str, int]) -> list[PairInfo]:
    """``pairs`` with ``first_open_ms`` set from ``first_opens`` (by exchange symbol)."""
    return [
        replace(pair, first_open_ms=first_opens[pair.symbol]) if pair.symbol in first_opens else pair
        for pair in pairs
    ]


def pairs_needing_first_open(pairs: Sequence[PairInfo], rules: UniverseRules, *, today: date) -> list[str]:
    """Symbols that passed every filter before the listing age and have no ``first_open_ms`` yet."""
    if rules.min_listing_days == 0:
        return []
    listed = _listed_bases(pairs)
    return [
        pair.symbol
        for pair in pairs
        if pair.quote == rules.quote
        and pair.first_open_ms is None
        and first_failure(pair, rules, today=today, listed_bases=listed) is Filter.LISTING_AGE
    ]


def evaluate(
    pairs: Sequence[PairInfo], rules: UniverseRules, *, today: date, always: frozenset[str]
) -> list[Candidate]:
    """One candidate per pair quoted in ``rules.quote``: ranked ones first, then by volume (highest first).

    ``always``: assets that are always included (holdings, user entries, seed and paper-run assets) when their
    pair is tradable, whatever the other filters say. ``today`` is the snapshot date for the listing age.
    """
    listed = _listed_bases(pairs)
    quoted = [pair for pair in pairs if pair.quote == rules.quote]
    duplicates = sorted(base for base, count in Counter(pair.base for pair in quoted).items() if count > 1)
    if duplicates:
        raise DiscoveryError(f"more than one {rules.quote} pair for {', '.join(duplicates)}")
    failures = {pair.symbol: first_failure(pair, rules, today=today, listed_bases=listed) for pair in quoted}
    passing = sorted(
        (pair for pair in quoted if failures[pair.symbol] is None),
        key=lambda pair: (-(pair.quote_volume or 0.0), pair.symbol),
    )
    ranks = {pair.symbol: rank for rank, pair in enumerate(passing, start=1)}
    candidates: list[Candidate] = []
    for pair in quoted:
        failure = failures[pair.symbol]
        rank = ranks.get(pair.symbol)
        top = rank is not None and rank <= rules.top_n
        forced = pair.base in always and (failure is None or failure not in HARD_FILTERS)
        candidates.append(
            Candidate(
                venue=BINANCE,
                asset=pair.base,
                exchange_symbol=pair.symbol,
                rank=rank,
                quote_volume_usd=pair.quote_volume,
                spread_bps=spread_bps(pair.bid, pair.ask),
                listing_age_days=listing_age_days(pair.first_open_ms, today),
                filters_failed=() if failure is None else (failure.value,),
                included=top or forced,
            )
        )
    candidates.sort(key=_candidate_order)
    return candidates


def idr_pairs_from_indodax(ticker_all: Any) -> frozenset[str]:
    """Assets with a priced Indodax IDR pair in ``/api/ticker_all`` (``{"tickers": {"btc_idr": {...}}}``).

    Returns upper-case asset symbols (``btc_idr`` -> ``BTC``; the market symbol is ``f"{asset}IDR"``).
    Pairs with another quote, without a positive ``last`` price (never traded) or with an invalid symbol are
    left out.
    """
    tickers = ticker_all.get("tickers") if isinstance(ticker_all, dict) else None
    if not isinstance(tickers, dict) or not tickers:
        raise DiscoveryError(f"indodax ticker_all: no tickers object: {_snippet(ticker_all)}")
    assets: set[str] = set()
    for pair_id, row in tickers.items():
        base, separator, quote = str(pair_id).lower().partition("_")
        if not separator or quote != INDODAX_QUOTE:
            continue
        asset = base.upper()
        last = _number(row, "last")
        if ASSET_SYMBOL.fullmatch(asset) and last is not None and last > 0:
            assets.add(asset)
    return frozenset(assets)


def indodax_symbol(asset: str) -> str:
    """Market symbol of an Indodax IDR pair, as in ``config/watchlist.yaml`` (``BTC`` -> ``BTCIDR``)."""
    return f"{asset}IDR"


def _listed_bases(pairs: Iterable[PairInfo]) -> frozenset[str]:
    return frozenset(pair.base for pair in pairs)


def _candidate_order(candidate: Candidate) -> tuple[int, float, str]:
    if candidate.rank is not None:
        return (0, float(candidate.rank), candidate.exchange_symbol)
    if candidate.quote_volume_usd is not None:
        return (1, -candidate.quote_volume_usd, candidate.exchange_symbol)
    return (2, 0.0, candidate.exchange_symbol)


def _rows_by_symbol(source: str, rows: Any) -> dict[str, Any]:
    if not isinstance(rows, list):
        raise DiscoveryError(f"{source}: expected a JSON array, got: {_snippet(rows)}")
    return {_text(source, row, "symbol"): row for row in rows}


def _spot_allowed(entry: Mapping[str, Any]) -> bool:
    """``isSpotTradingAllowed``; without it, ``SPOT`` in ``permissions`` or one of ``permissionSets``."""
    flag = entry.get("isSpotTradingAllowed")
    if isinstance(flag, bool):
        return flag
    permissions = entry.get("permissions")
    if isinstance(permissions, list) and "SPOT" in permissions:
        return True
    sets = entry.get("permissionSets")
    return isinstance(sets, list) and any(isinstance(names, list) and "SPOT" in names for names in sets)


def _text(source: str, row: Any, key: str) -> str:
    value = row.get(key) if isinstance(row, dict) else None
    if not isinstance(value, str) or not value:
        raise DiscoveryError(f"{source}: entry without a valid {key!r}: {_snippet(row)}")
    return value


def _number(row: Any, key: str) -> float | None:
    """A finite number >= 0 (Binance and Indodax send numbers as strings), else None."""
    value = row.get(key) if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    number = math.nan
    with suppress(ValueError, OverflowError):
        number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _snippet(value: Any) -> str:
    return " ".join(repr(value)[:_SNIPPET_CHARS].split())

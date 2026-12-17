"""Universe discovery on recorded Binance responses and the Indodax fixture (M8, SPEC §B.7)
(app/universe/discovery.py; fixtures in tests/unit/data/universe, see README.md there)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.core.config import UniverseSettings
from app.universe.discovery import (
    BINANCE,
    Candidate,
    DiscoveryError,
    evaluate,
    first_open_from_klines,
    idr_pairs_from_indodax,
    indodax_symbol,
    pairs_from_binance,
    pairs_needing_first_open,
    with_first_opens,
)
from app.universe.filters import PairInfo, UniverseRules, load_rules

DATA = Path(__file__).parent / "data" / "universe"
# Repository checkout (<repo>/config), else the test container layout (/app/config).
UNIVERSE_FILE = next(
    (
        p / "config" / "universe.yaml"
        for p in Path(__file__).resolve().parents[2:4]
        if (p / "config" / "universe.yaml").is_file()
    ),
    Path(__file__).resolve().parents[3] / "config" / "universe.yaml",
)
TODAY = date(2026, 12, 15)  # recording date
# Passing every filter with the default rules, by 24 h quote volume (make_fixtures.py SYMBOLS["pass"]).
PASSING = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "ZECUSDT",
    "XRPUSDT",
    "HYPEUSDT",
    "EDENUSDT",
    "NEARUSDT",
    "BNBUSDT",
    "INITUSDT",
    "DOGEUSDT",
    "STRKUSDT",
    "TRXUSDT",
    "MIRAUSDT",
    "UNIUSDT",
    "LTCUSDT",
    "TAOUSDT",
    "LINKUSDT",
    "SAPIENUSDT",
    "SUIUSDT",
    "ADAUSDT",
    "WLDUSDT",
)


@cache
def _load(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def _rules() -> UniverseRules:
    return load_rules(UNIVERSE_FILE, UniverseSettings())


def _pairs() -> list[PairInfo]:
    return pairs_from_binance(
        _load("binance_exchange_info.json"),
        _load("binance_ticker_24hr.json"),
        _load("binance_book_ticker.json"),
    )


def _first_opens() -> dict[str, int]:
    opens = {
        symbol: first_open_from_klines(body) for symbol, body in _load("binance_first_klines.json").items()
    }
    return {symbol: open_ms for symbol, open_ms in opens.items() if open_ms is not None}


def _evaluate(
    *, today: date = TODAY, always: frozenset[str] = frozenset(), rules: UniverseRules | None = None
) -> dict[str, Candidate]:
    pairs = with_first_opens(_pairs(), _first_opens())
    candidates = evaluate(pairs, rules or _rules(), today=today, always=always)
    return {candidate.exchange_symbol: candidate for candidate in candidates}


def _included(candidates: dict[str, Candidate]) -> set[str]:
    return {symbol for symbol, candidate in candidates.items() if candidate.included}


def test_pairs_from_binance_keeps_every_exchange_info_symbol() -> None:
    pairs = {pair.symbol: pair for pair in _pairs()}
    assert len(pairs) == 70
    assert sum(pair.quote == "USDT" for pair in pairs.values()) == 67
    assert "NBTUSDT" not in pairs  # ticker row without an exchangeInfo entry
    btc = pairs["BTCUSDT"]
    assert (btc.base, btc.quote, btc.status, btc.spot) == ("BTC", "USDT", "TRADING", True)
    assert btc.quote_volume == pytest.approx(1_178_432_294, rel=1e-6)
    assert btc.bid is not None
    assert btc.ask is not None
    assert btc.bid <= btc.ask
    assert btc.first_open_ms is None
    assert pairs["USDPUSDT"].status != "TRADING"


def test_first_klines_are_fetched_only_for_pairs_passing_the_other_filters() -> None:
    needed = pairs_needing_first_open(_pairs(), _rules(), today=TODAY)
    assert sorted(needed) == sorted(PASSING)
    assert pairs_needing_first_open(_pairs(), replace(_rules(), min_listing_days=0), today=TODAY) == []
    assert pairs_needing_first_open(with_first_opens(_pairs(), _first_opens()), _rules(), today=TODAY) == []


def test_top_n_by_quote_volume() -> None:
    candidates = _evaluate()
    ranked = sorted((c for c in candidates.values() if c.rank is not None), key=lambda c: c.rank or 0)
    assert tuple(c.exchange_symbol for c in ranked) == PASSING
    assert _included(candidates) == set(PASSING[:20])
    assert (candidates["ADAUSDT"].rank, candidates["ADAUSDT"].included) == (21, False)
    assert all(c.venue == BINANCE and c.asset == c.exchange_symbol.removesuffix("USDT") for c in ranked)
    top5 = _evaluate(rules=replace(_rules(), top_n=5))
    assert _included(top5) == {"BTCUSDT", "ETHUSDT", "SOLUSDT", "ZECUSDT", "XRPUSDT"}


def test_every_quote_pair_is_evaluated_once() -> None:
    candidates = evaluate(
        with_first_opens(_pairs(), _first_opens()), _rules(), today=TODAY, always=frozenset()
    )
    assert len(candidates) == 67
    assert len({c.asset for c in candidates}) == 67
    assert not {"ETHBTC", "BTCFDUSD", "BTCUSDC"} & {c.exchange_symbol for c in candidates}
    # Ranked candidates first (by rank), then the rest by volume.
    assert [c.rank for c in candidates[:22]] == list(range(1, 23))
    assert all(c.rank is None for c in candidates[22:])


@pytest.mark.parametrize(
    ("symbol", "failed"),
    [
        ("USDCUSDT", "stable_or_pegged"),
        ("USD1USDT", "stable_or_pegged"),
        ("FDUSDUSDT", "stable_or_pegged"),
        ("TUSDUSDT", "stable_or_pegged"),
        ("EURUSDT", "stable_or_pegged"),
        ("EURIUSDT", "stable_or_pegged"),
        ("PAXGUSDT", "stable_or_pegged"),  # gold
        ("XAUTUSDT", "stable_or_pegged"),  # gold
        ("WBTCUSDT", "stable_or_pegged"),  # wrapped
        ("NVDABUSDT", "stock_token"),
        ("GOOGLBUSDT", "stock_token"),
        ("XIAOMIBUSDT", "stock_token"),
        ("USDEBUSDT", "stock_token"),
        ("TRUMPUSDT", "spread"),
        ("ENAUSDT", "spread"),  # 10.12 bps
        ("PEPEUSDT", "spread"),
        ("AVAXUSDT", "volume"),
        ("PREDICTUSDT", "volume"),  # also listed 4 days ago: the first failure is recorded
        ("JUPUSDT", "volume"),  # no leveraged token
        ("SYRUPUSDT", "volume"),  # no leveraged token
        ("SUSDT", "symbol"),
        ("BTCUPUSDT", "status"),  # leveraged tokens are delisted: status fails first
        ("BTCDOWNUSDT", "status"),
        ("BNBBULLUSDT", "status"),
        ("XRPBEARUSDT", "status"),
        ("USDPUSDT", "status"),
    ],
)
def test_first_failed_filter_on_fixtures(symbol: str, failed: str) -> None:
    candidate = _evaluate()[symbol]
    assert candidate.filters_failed == (failed,)
    assert candidate.rank is None
    assert not candidate.included


def test_spread_and_volume_values_are_stored() -> None:
    candidates = _evaluate()
    assert candidates["ENAUSDT"].spread_bps == pytest.approx(10.12, abs=0.01)
    assert candidates["AVAXUSDT"].quote_volume_usd == pytest.approx(6_989_282, rel=1e-6)
    assert candidates["HYPEUSDT"].listing_age_days == 82
    assert candidates["USDPUSDT"].spread_bps is None


def test_leveraged_tokens_fail_leveraged_when_trading() -> None:
    leveraged = {"BTCUPUSDT", "BTCDOWNUSDT", "ETHUPUSDT", "BNBBULLUSDT", "XRPBEARUSDT"}
    pairs = [replace(p, status="TRADING", spot=True) if p.symbol in leveraged else p for p in _pairs()]
    candidates = {c.exchange_symbol: c for c in evaluate(pairs, _rules(), today=TODAY, always=frozenset())}
    assert {symbol: candidates[symbol].filters_failed for symbol in leveraged} == dict.fromkeys(
        leveraged, ("leveraged",)
    )


def test_listing_age_below_minimum_fails() -> None:
    # 60 days before the recording HYPE (first daily candle 82 days before it) was 22 days old.
    candidates = _evaluate(today=TODAY - timedelta(days=60))
    assert candidates["HYPEUSDT"].filters_failed == ("listing_age",)
    assert candidates["HYPEUSDT"].listing_age_days == 22
    assert not candidates["HYPEUSDT"].included
    assert candidates["ADAUSDT"].included  # moves up to rank 20
    unknown = evaluate(_pairs(), _rules(), today=TODAY, always=frozenset())  # first klines not fetched
    assert {c.exchange_symbol for c in unknown if c.filters_failed == ("listing_age",)} == set(PASSING)


def test_always_assets_are_included_unless_untradable() -> None:
    always = frozenset({"AVAX", "ADA", "BTC", "USDP", "S"})
    candidates = _evaluate(always=always)
    assert candidates["AVAXUSDT"].included  # volume below the minimum
    assert candidates["AVAXUSDT"].filters_failed == ("volume",)
    assert candidates["ADAUSDT"].included  # rank 21
    assert candidates["BTCUSDT"].included
    assert not candidates["USDPUSDT"].included  # not TRADING
    assert not candidates["SUSDT"].included  # no valid asset symbol
    assert _included(candidates) == set(PASSING[:20]) | {"AVAXUSDT", "ADAUSDT"}


def test_first_open_from_klines() -> None:
    body = _load("binance_first_klines.json")["BTCUSDT"]
    assert first_open_from_klines(body) == body[0][0]
    assert first_open_from_klines([]) is None
    with pytest.raises(DiscoveryError):
        first_open_from_klines({"code": -1121})
    with pytest.raises(DiscoveryError):
        first_open_from_klines([["x"]])


@pytest.mark.parametrize(
    ("exchange_info", "ticker", "book"),
    [
        ({}, [], []),
        ({"symbols": []}, [], []),
        ({"symbols": [{"symbol": "BTCUSDT"}]}, [], []),
        ({"symbols": [{"symbol": "A"}]}, {"code": -1}, []),
    ],
)
def test_wrong_binance_shapes_raise(exchange_info: Any, ticker: Any, book: Any) -> None:
    with pytest.raises(DiscoveryError):
        pairs_from_binance(exchange_info, ticker, book)


def test_duplicate_exchange_info_symbol_raises() -> None:
    entry = _load("binance_exchange_info.json")["symbols"][0]
    with pytest.raises(DiscoveryError, match="twice"):
        pairs_from_binance({"symbols": [entry, entry]}, [], [])


def test_missing_numbers_fail_only_that_pair() -> None:
    entry = next(e for e in _load("binance_exchange_info.json")["symbols"] if e["symbol"] == "BTCUSDT")
    pairs = pairs_from_binance(
        {"symbols": [entry]}, [{"symbol": "BTCUSDT", "quoteVolume": "n/a"}], [{"symbol": "BTCUSDT"}]
    )
    assert (pairs[0].quote_volume, pairs[0].bid, pairs[0].ask) == (None, None, None)


def test_indodax_idr_pairs_from_hand_made_fixture() -> None:
    assets = idr_pairs_from_indodax(_load("indodax_ticker_all.json"))
    assert assets == frozenset(
        {"1INCH", "ADA", "BNB", "BTC", "DOGE", "ETH", "LINK", "PEPE", "SOL", "USDC", "USDT", "XRP"}
    )
    assert "TEN" not in assets  # never traded (last 0)
    assert indodax_symbol("BTC") == "BTCIDR"


@pytest.mark.parametrize("body", [{}, {"tickers": {}}, {"tickers": []}, []])
def test_indodax_wrong_shape_raises(body: Any) -> None:
    with pytest.raises(DiscoveryError):
        idr_pairs_from_indodax(body)


def test_indodax_skips_other_quotes_and_invalid_rows() -> None:
    body = {
        "tickers": {
            "btc_idr": {"last": "1000"},
            "eth_btc": {"last": "0.03"},
            "x_idr": {"last": "5"},
            "sol_idr": {"last": "abc"},
            "ada_idr": "broken",
        }
    }
    assert idr_pairs_from_indodax(body) == frozenset({"BTC"})

"""Universe filters (M8, SPEC §B.7): filter order, first failure, thresholds (app/universe/filters.py)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core.config import UniverseSettings
from app.universe.filters import (
    FILTER_ORDER,
    HARD_FILTERS,
    Filter,
    PairInfo,
    UniverseRules,
    first_failure,
    is_leveraged,
    listing_age_days,
    load_rules,
    spread_bps,
)

# Repository checkout (<repo>/config), else the test container layout (/app/config).
UNIVERSE_FILE = next(
    (
        p / "config" / "universe.yaml"
        for p in Path(__file__).resolve().parents[2:4]
        if (p / "config" / "universe.yaml").is_file()
    ),
    Path(__file__).resolve().parents[3] / "config" / "universe.yaml",
)
TODAY = date(2026, 12, 15)
LISTED_BASES = frozenset({"BTC", "ETH", "BNB", "XRP", "SOL", "JUPITER", "SYRUP", "S"})
RULES = UniverseRules(
    quote="USDT",
    stable_or_pegged=frozenset({"USDC", "PAXG", "EUR"}),
    stock_tokens=frozenset({"NVDAB"}),
    leveraged_suffixes=("UP", "DOWN", "BULL", "BEAR"),
    min_quote_volume_usd=10_000_000.0,
    max_spread_bps=10.0,
    min_listing_days=30,
    top_n=20,
)


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def _pair(base: str = "SOL", **overrides: Any) -> PairInfo:
    pair = PairInfo(
        symbol=f"{base}USDT",
        base=base,
        quote="USDT",
        status="TRADING",
        spot=True,
        quote_volume=50_000_000.0,
        bid=100.0,
        ask=100.01,
        first_open_ms=_ms(date(2021, 1, 1)),
    )
    return replace(pair, **overrides)


def _failure(pair: PairInfo, rules: UniverseRules = RULES) -> Filter | None:
    return first_failure(pair, rules, today=TODAY, listed_bases=LISTED_BASES)


def test_filter_order_matches_spec() -> None:
    assert [f.value for f in FILTER_ORDER] == [
        "status",
        "spot",
        "stable_or_pegged",
        "stock_token",
        "leveraged",
        "symbol",
        "volume",
        "spread",
        "listing_age",
    ]
    assert frozenset({Filter.STATUS, Filter.SPOT, Filter.SYMBOL}) == HARD_FILTERS


def test_liquid_pair_passes() -> None:
    assert _failure(_pair()) is None


@pytest.mark.parametrize(
    ("pair", "expected"),
    [
        (_pair(status="BREAK"), Filter.STATUS),
        (_pair(spot=False), Filter.SPOT),
        (_pair("USDC"), Filter.STABLE_OR_PEGGED),  # stablecoin
        (_pair("PAXG"), Filter.STABLE_OR_PEGGED),  # gold-pegged
        (_pair("EUR"), Filter.STABLE_OR_PEGGED),  # fiat
        (_pair("NVDAB"), Filter.STOCK_TOKEN),  # tokenized stock
        (_pair("BTCUP"), Filter.LEVERAGED),
        (_pair("BTCDOWN"), Filter.LEVERAGED),
        (_pair("BNBBULL"), Filter.LEVERAGED),
        (_pair("XRPBEAR"), Filter.LEVERAGED),
        (_pair("S"), Filter.SYMBOL),  # one letter
        (_pair("币安人生"), Filter.SYMBOL),
        (_pair(quote_volume=9_999_999.0), Filter.VOLUME),
        (_pair(quote_volume=None), Filter.VOLUME),
        (_pair(bid=100.0, ask=100.2), Filter.SPREAD),  # about 20 bps
        (_pair(bid=None), Filter.SPREAD),
        (_pair(bid=100.2, ask=100.0), Filter.SPREAD),  # crossed book
        (_pair(first_open_ms=_ms(TODAY - timedelta(days=29))), Filter.LISTING_AGE),
        (_pair(first_open_ms=None), Filter.LISTING_AGE),
    ],
)
def test_each_filter(pair: PairInfo, expected: Filter) -> None:
    assert _failure(pair) is expected


@pytest.mark.parametrize(
    "pair",
    [
        _pair("JUP"),  # ends in UP, but J is no listed base
        _pair("SYRUP"),  # SYR is no listed base
        _pair(quote_volume=10_000_000.0),  # at the minimum
        _pair(bid=99.95, ask=100.05),  # 10 bps, at the maximum
        _pair(first_open_ms=_ms(TODAY - timedelta(days=30))),  # 30 days
    ],
)
def test_boundaries_and_lookalikes_pass(pair: PairInfo) -> None:
    assert _failure(pair) is None


def test_first_failure_is_recorded() -> None:
    # A delisted leveraged token fails status first; an illiquid stablecoin fails stable_or_pegged.
    assert _failure(_pair("BTCUP", status="BREAK", quote_volume=0.0)) is Filter.STATUS
    assert _failure(_pair("USDC", quote_volume=1.0, bid=None)) is Filter.STABLE_OR_PEGGED
    assert _failure(_pair(quote_volume=1.0, bid=None, first_open_ms=None)) is Filter.VOLUME


def test_listing_age_is_skipped_with_minimum_zero() -> None:
    assert _failure(_pair(first_open_ms=None), replace(RULES, min_listing_days=0)) is None


def test_is_leveraged_needs_a_listed_base() -> None:
    assert is_leveraged("ETHUP", ("UP",), {"ETH"})
    assert not is_leveraged("ETHUP", ("UP",), {"BTC"})
    assert not is_leveraged("UP", ("UP",), {""})
    assert not is_leveraged("BULL", ("BULL",), {"BTC"})


def test_spread_bps() -> None:
    assert spread_bps(100.0, 100.1) == pytest.approx(9.995, abs=1e-3)
    assert spread_bps(100.0, 100.0) == 0.0
    assert spread_bps(0.0, 1.0) is None
    assert spread_bps(1.0, float("nan")) is None
    assert spread_bps(None, 1.0) is None


def test_listing_age_days() -> None:
    assert listing_age_days(_ms(date(2026, 11, 15)), TODAY) == 30
    assert listing_age_days(_ms(date(2026, 12, 20)), TODAY) == 0
    assert listing_age_days(None, TODAY) is None


def test_load_rules_takes_lists_from_file_and_thresholds_from_settings() -> None:
    settings = UniverseSettings(top_n=5, min_quote_volume_usd=2e6, max_spread_bps=4.5, min_listing_days=10)
    rules = load_rules(UNIVERSE_FILE, settings)
    assert rules.quote == "USDT"
    assert {"USDC", "FDUSD", "PAXG", "XAUT"} <= rules.stable_or_pegged
    assert "NVDAB" in rules.stock_tokens
    assert rules.leveraged_suffixes == ("UP", "DOWN", "BULL", "BEAR")
    assert (rules.top_n, rules.min_quote_volume_usd, rules.max_spread_bps, rules.min_listing_days) == (
        5,
        2e6,
        4.5,
        10,
    )


def test_load_rules_defaults_match_spec() -> None:
    rules = load_rules(UNIVERSE_FILE, UniverseSettings())
    assert (rules.top_n, rules.min_quote_volume_usd, rules.max_spread_bps, rules.min_listing_days) == (
        20,
        10_000_000.0,
        10.0,
        30,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"quote": "usdt"},
        {"leveraged_suffixes": ()},
        {"leveraged_suffixes": ("up",)},
        {"min_quote_volume_usd": -1.0},
        {"max_spread_bps": 0.0},
        {"min_listing_days": -1},
        {"top_n": 0},
    ],
)
def test_invalid_rules(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must be"):
        replace(RULES, **overrides)

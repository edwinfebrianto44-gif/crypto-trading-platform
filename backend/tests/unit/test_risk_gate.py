"""Data gate of the risk agent (app/risk/gate.py, SPEC M4-M11 §B.6, AGENT_DESIGN.md §7.1)."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.portfolio.prices import Price
from app.portfolio.valuation import choose_primary
from app.risk.gate import MISSING_CODES, GateInput, data_gate, primary_price

NOW = datetime(2026, 12, 20, 7, 0, tzinfo=UTC)  # 14:00 WIB
D = Decimal


def idx(value: str, age_s: float) -> Price:
    return Price("IDX", D(value), NOW - timedelta(seconds=age_s))


def busd(value: str, age_s: float) -> Price:
    return Price("BUSD", D(value), NOW - timedelta(seconds=age_s), native_quote="USDT")


def gate_input(
    prices: dict[str, Price], *, bars_1h: int = 500, bars_4h: int = 300, usdt: bool = True
) -> GateInput:
    return GateInput(now=NOW, prices=prices, bars_1h=bars_1h, bars_4h=bars_4h, has_usdt_market=usdt)


def test_fresh_consistent_prices_and_warm_indicators_pass() -> None:
    result = data_gate(gate_input({"IDX": idx("1452000000", 15), "BUSD": busd("1453000000", 10)}))
    assert result.ok is True
    assert result.missing == ()
    assert result.primary is not None
    assert result.primary.ref == "IDX"


def test_a_stale_indodax_price_falls_back_to_a_fresh_busd_price() -> None:
    result = data_gate(gate_input({"IDX": idx("1400000000", 400), "BUSD": busd("1453000000", 10)}))
    assert result.ok is True  # an old IDX price is not compared with a fresh BUSD one
    assert result.primary is not None
    assert result.primary.ref == "BUSD"


def test_no_fresh_price_is_insufficient_and_keeps_the_newest_stale_one() -> None:
    result = data_gate(gate_input({"IDX": idx("1452000000", 900), "BUSD": busd("1453000000", 600)}))
    assert result.ok is False
    assert result.missing == ("price_stale",)
    assert result.primary is not None
    assert result.primary.ref == "BUSD"


def test_the_age_limit_is_inclusive() -> None:
    assert data_gate(gate_input({"IDX": idx("1452000000", 180)})).ok is True
    assert data_gate(gate_input({"IDX": idx("1452000000", 180.5)})).missing == ("price_stale",)


def test_no_price_at_all() -> None:
    result = data_gate(gate_input({}))
    assert (result.ok, result.primary, result.missing) == (False, None, ("price_missing",))
    unusable = data_gate(gate_input({"IDX": idx("0", 5)}))
    assert unusable.missing == ("price_missing",)


def test_fresh_references_more_than_one_and_a_half_percent_apart() -> None:
    # (1.474.000.000 - 1.452.000.000) / 1.452.000.000 = +1,515%
    apart = data_gate(gate_input({"IDX": idx("1474000000", 20), "BUSD": busd("1452000000", 20)}))
    assert apart.missing == ("price_mismatch",)
    # Exactly 1,5%: not more than the limit.
    edge = data_gate(gate_input({"IDX": idx("1015", 20), "BUSD": busd("1000", 20)}))
    assert edge.ok is True
    below = data_gate(gate_input({"IDX": idx("985", 20), "BUSD": busd("1000", 20)}))
    assert below.ok is True
    assert data_gate(gate_input({"IDX": idx("984.9", 20), "BUSD": busd("1000", 20)})).missing == (
        "price_mismatch",
    )


def test_warm_up_and_market_checks() -> None:
    prices = {"IDX": idx("1452000000", 15)}
    assert data_gate(gate_input(prices, bars_1h=149)).missing == ("warmup",)
    assert data_gate(gate_input(prices, bars_1h=150)).ok is True
    assert data_gate(gate_input(prices, bars_4h=14)).missing == ("warmup_4h",)
    assert data_gate(gate_input(prices, bars_4h=15)).ok is True
    assert data_gate(gate_input(prices, usdt=False)).missing == ("no_usdt_market",)


def test_every_gap_is_listed_in_a_fixed_order() -> None:
    prices = {"IDX": idx("1474000000", 20), "BUSD": busd("1452000000", 20)}
    result = data_gate(gate_input(prices, bars_1h=10, bars_4h=2, usdt=False))
    assert result.missing == ("price_mismatch", "warmup", "warmup_4h", "no_usdt_market")
    stale = data_gate(gate_input({"BUSD": busd("1452000000", 999)}, bars_1h=10, bars_4h=2, usdt=False))
    assert stale.missing == ("price_stale", "warmup", "warmup_4h", "no_usdt_market")
    assert set(stale.missing) | set(result.missing) | {"price_missing"} == set(MISSING_CODES)


def test_settings_change_the_limits() -> None:
    prices = {"IDX": idx("1474000000", 200), "BUSD": busd("1452000000", 20)}
    assert data_gate(gate_input(prices)).ok is True  # IDX stale at 180 s: not compared, BUSD primary
    strict = data_gate(gate_input(prices), max_age_s=300.0)
    assert strict.missing == ("price_mismatch",)
    assert strict.primary is not None
    assert strict.primary.ref == "IDX"
    assert data_gate(gate_input(prices), max_age_s=300.0, max_diff_pct=2.0).ok is True
    with pytest.raises(ValueError, match="positive"):
        data_gate(gate_input(prices), max_age_s=0.0)


def test_a_time_without_zone_is_refused() -> None:
    naive = GateInput(
        now=datetime(2026, 12, 20, 7, 0), prices={}, bars_1h=500, bars_4h=300, has_usdt_market=True
    )
    with pytest.raises(ValueError, match="time zone"):
        data_gate(naive)


@pytest.mark.parametrize(
    ("idx_age", "busd_age"), list(itertools.product([None, 10, 180, 181, 400], [None, 5, 180, 200, 300]))
)
def test_the_primary_reference_is_the_valuation_one(idx_age: int | None, busd_age: int | None) -> None:
    prices: dict[str, Price] = {}
    if idx_age is not None:
        prices["IDX"] = idx("1452000000", idx_age)
    if busd_age is not None:
        prices["BUSD"] = busd("1453000000", busd_age)
    assert primary_price(prices, NOW) == choose_primary(prices, NOW)

"""RiskAlertData built by app/risk/report.py (SPEC M4-M11 §B.6, §D.1 conventions, contracts.RiskAlertData)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.notifier.contracts import RiskAlertData
from app.portfolio.prices import Price
from app.portfolio.valuation import valuation_view, value_position
from app.risk.checklist import QUESTIONS, CheckAnswer
from app.risk.gate import GateInput, GateResult, data_gate
from app.risk.levels import RiskLevel, level_from_answers
from app.risk.report import risk_alert_data
from app.risk.scenarios import ScenarioInputs, ScenarioSet, scenarios
from app.ta.paper import AJAIB_ASSUMED

NOW = datetime(2026, 12, 20, 7, 20, tzinfo=UTC)  # 14:20 WIB
D = Decimal


def idx(value: str, age_s: int) -> Price:
    return Price("IDX", D(value), NOW - timedelta(seconds=age_s))


def busd(usdt: str, rate: str, age_s: int) -> Price:
    return Price(
        "BUSD",
        D(usdt) * D(rate),
        NOW - timedelta(seconds=age_s),
        native_price=D(usdt),
        native_quote="USDT",
        usdt_idr=D(rate),
    )


PRICES = {"IDX": idx("1452000000", 15), "BUSD": busd("80000", "18168.15", 10)}  # BUSD Rp1.453.452.000
QUANTITY = D("0.01")


def view(prices: dict[str, Price], quantity: Decimal | None = QUANTITY) -> dict[str, Any]:
    valuation = value_position("BTC", quantity=quantity, cost_basis_idr=D("15000000"), prices=prices, now=NOW)
    return {
        **valuation_view(valuation, NOW),
        "quantity": quantity,
        "cost_basis_idr": D("15000000"),
        "avg_cost_idr": D("1500000000"),
    }


def gate(prices: dict[str, Price], bars_1h: int = 500) -> GateResult:
    return data_gate(GateInput(now=NOW, prices=prices, bars_1h=bars_1h, bars_4h=300, has_usdt_market=True))


def answers(kinds: list[str]) -> list[CheckAnswer]:
    return [
        CheckAnswer(number, code, kind, {"number": number})  # type: ignore[arg-type]
        for (number, code), kind in zip(enumerate(QUESTIONS, start=1), kinds, strict=True)
    ]


def scenario_set() -> ScenarioSet:
    return scenarios(
        ScenarioInputs(
            price=D("1452000000"),
            atr_1h=D("12000000"),
            atr_4h=D("22000000"),
            sigma_daily=0.01,
            s1=D("1440000000"),
            s2=D("1380000000"),
            r1=D("1500000000"),
            quantity=D("0.01"),
            cost_basis=D("15000000"),
            portfolio_cost=D("50000000"),
            depth_1pct_idr=D("2000000000"),
            costs=AJAIB_ASSUMED,
        )
    )


def high_alert() -> RiskAlertData:
    kinds = ["yes"] * 7 + ["no"] * 2 + ["unknown"]
    return risk_alert_data(
        portfolio="utama",
        asset="BTC",
        level=level_from_answers(answers(kinds)),
        previous=RiskLevel.ELEVATED,
        answers=list(reversed(answers(kinds))),
        scenario_set=scenario_set(),
        gate=gate(PRICES),
        valuation=view(PRICES),
        evaluated_at=NOW,
    )


def walk(value: Any, key: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for inner_key, inner in value.items():
            yield inner_key, inner
            yield from walk(inner, inner_key)
    elif isinstance(value, list):
        for inner in value:
            yield from walk(inner, key)


def test_a_high_alert_fills_every_key_of_the_contract() -> None:
    data = high_alert()
    # level_since / unknown_questions are NotRequired: the runner adds them, not the report.
    assert set(data) == set(RiskAlertData.__required_keys__)
    assert (data["portfolio"], data["asset"], data["level"], data["previous_level"]) == (
        "utama",
        "BTC",
        "HIGH",
        "ELEVATED",
    )
    assert (data["evaluated_at"], data["rules_version"]) == ("2026-12-20T07:20:00+00:00", 1)
    assert (data["quantity"], data["cost_basis_idr"], data["avg_cost_idr"]) == (
        "0.01",
        "15000000",
        "1500000000",
    )
    assert data["prices"] == [
        {"ref": "IDX", "price_idr": "1452000000", "age_s": 15, "stale": False},
        {"ref": "BUSD", "price_idr": "1453452000", "age_s": 10, "stale": False},
    ]
    # (1.452.000.000 - 1.453.452.000) / 1.453.452.000 = -0,0999%
    assert data["idx_vs_busd_pct"] == -0.0999
    # 0,01 x 1.452.000.000 = 14.520.000; -480.000 (-3,2%); after exit costs 14.431.502,05 - 15.000.000
    assert (data["unrealized_idr"], data["unrealized_pct"], data["exit_pnl_idr"]) == (
        "-480000",
        -3.2,
        "-568497.95",
    )
    assert [check["number"] for check in data["checklist"]] == list(range(1, 11))
    assert data["checklist"][0] == {
        "number": 1,
        "code": "candle_close_drop",
        "answer": "yes",
        "evidence": {"number": 1},
    }
    assert data["counts"] == {"yes": 7, "no": 2, "unknown": 1}
    assert data["scenarios"] == list(scenario_set().scenarios)
    assert data["assumptions"] == {"fee": 0.003, "slippage": 0.001, "sell_tax": 0.0021}
    assert (data["slippage_warning"], data["verified_support"], data["insufficient"]) == (False, True, [])


def test_the_alert_is_json_and_follows_the_unit_conventions() -> None:
    data = high_alert()
    text = json.dumps(data, allow_nan=False)
    assert "jual sekarang" not in text.lower()  # NO PANIC SELL
    for key, value in walk(json.loads(text)):
        if key.endswith("_idr") or key == "quantity":
            assert value is None or isinstance(value, str), key
            if value is not None:
                Decimal(value)
        if key.endswith("_pct") or key == "pct_from_price":
            assert value is None or isinstance(value, float), key


def test_a_failed_gate_gives_the_insufficient_variant_without_scenarios() -> None:
    stale = {"IDX": idx("1452000000", 900)}
    data = risk_alert_data(
        portfolio="utama",
        asset="BTC",
        level=RiskLevel.INSUFFICIENT,
        previous=None,
        answers=[],
        scenario_set=None,
        gate=gate(stale, bars_1h=100),
        valuation=view(stale, quantity=None),
        evaluated_at=NOW,
    )
    assert data["level"] == "INSUFFICIENT"
    assert data["previous_level"] is None
    assert data["insufficient"] == ["price_stale", "warmup"]
    assert (data["checklist"], data["scenarios"]) == ([], [])
    assert data["counts"] == {"yes": 0, "no": 0, "unknown": 0}
    assert (data["slippage_warning"], data["verified_support"]) == (False, False)
    assert (data["quantity"], data["unrealized_idr"], data["exit_pnl_idr"]) == (None, None, None)
    assert data["prices"] == [{"ref": "IDX", "price_idr": "1452000000", "age_s": 900, "stale": True}]
    json.dumps(data, allow_nan=False)


def test_four_unknown_answers_are_insufficient_with_a_passed_gate() -> None:
    kinds = ["yes"] * 5 + ["no"] + ["unknown"] * 4
    level = level_from_answers(answers(kinds))
    data = risk_alert_data(
        portfolio="utama",
        asset="BTC",
        level=level,
        previous=RiskLevel.WATCH,
        answers=answers(kinds),
        scenario_set=scenario_set(),
        gate=gate(PRICES),
        valuation=view(PRICES),
        evaluated_at=NOW,
    )
    assert data["level"] == "INSUFFICIENT"
    assert data["insufficient"] == []  # no gate gap: the unknown answers are in the checklist
    assert data["counts"] == {"yes": 5, "no": 1, "unknown": 4}


def test_the_primary_reference_comes_first() -> None:
    prices = {"IDX": idx("1452000000", 400), "BUSD": busd("80000", "18168.15", 10)}
    data = risk_alert_data(
        portfolio="utama",
        asset="BTC",
        level=RiskLevel.NORMAL,
        previous=None,
        answers=answers(["no"] * 10),
        scenario_set=None,
        gate=gate(prices),
        valuation=view(prices),
        evaluated_at=NOW,
    )
    assert [price["ref"] for price in data["prices"]] == ["BUSD", "IDX"]
    assert data["idx_vs_busd_pct"] is None  # a stale IDX is not compared
    fallback = risk_alert_data(
        portfolio="utama",
        asset="BTC",
        level=RiskLevel.NORMAL,
        previous=None,
        answers=[],
        scenario_set=None,
        gate=gate(prices),
        valuation={},
        evaluated_at=NOW,
    )
    assert fallback["prices"] == [{"ref": "BUSD", "price_idr": "1453452000", "age_s": 10, "stale": False}]


def test_bad_input_is_refused() -> None:
    arguments: dict[str, Any] = {
        "portfolio": "utama",
        "asset": "BTC",
        "level": RiskLevel.NORMAL,
        "previous": None,
        "answers": [],
        "scenario_set": None,
        "gate": gate(PRICES),
    }
    with pytest.raises(ValueError, match="time zone"):
        risk_alert_data(**arguments, valuation={}, evaluated_at=datetime(2026, 12, 20, 7, 20))
    with pytest.raises(TypeError, match="quantity"):
        risk_alert_data(**arguments, valuation={"quantity": 0.01}, evaluated_at=NOW)
    with pytest.raises(ValueError, match="cost_basis_idr"):
        risk_alert_data(**arguments, valuation={"cost_basis_idr": "abc"}, evaluated_at=NOW)

"""Cross-package JSON contracts (SPEC M4-M11 §D.1, §D.2): names, totality and unit conventions."""

from __future__ import annotations

import types
import typing
from typing import Any

import pytest

from app.notifier import contracts

CONTRACT_NAMES = {
    "PriceRef",
    "CheckItem",
    "RiskCheckData",
    "ScenarioData",
    "RiskAlertData",
    "OpportunityData",
    "NewsAlertData",
    "MarketMoveData",
    "HeldEntry",
    "DigestData",
    "CatchupData",
    "PortfolioReportData",
    "DetailContext",
    "WatchlistReplyData",
    "SamplesReplyData",
}
# Extras only some producers add; every other key is required.
OPTIONAL_KEYS = {
    "RiskAlertData": {"level_since", "unknown_questions"},
    "MarketMoveData": {"escalated_from"},
}


def typed_dicts() -> dict[str, Any]:
    return {name: value for name, value in vars(contracts).items() if typing.is_typeddict(value)}


def non_none(annotation: Any) -> set[Any]:
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return set(typing.get_args(annotation)) - {type(None)}
    return {annotation}


def test_module_defines_exactly_the_spec_contracts() -> None:
    assert set(typed_dicts()) == CONTRACT_NAMES


@pytest.mark.parametrize("name", sorted(CONTRACT_NAMES))
def test_every_key_is_required_except_the_listed_extras(name: str) -> None:
    contract = typed_dicts()[name]
    optional = frozenset(OPTIONAL_KEYS.get(name, set()))
    assert contract.__optional_keys__ == optional
    assert contract.__required_keys__ == frozenset(typing.get_type_hints(contract)) - optional


def test_catchup_lists_held_entries() -> None:
    hints = typing.get_type_hints(contracts.CatchupData)
    assert hints["items"] == list[contracts.HeldEntry]


@pytest.mark.parametrize("name", sorted(CONTRACT_NAMES))
def test_money_percent_and_time_keys_follow_the_conventions(name: str) -> None:
    for key, annotation in typing.get_type_hints(typed_dicts()[name]).items():
        if key.endswith("_idr") or key.endswith("_at") or key == "quantity":
            assert non_none(annotation) == {str}, key  # decimal or ISO 8601 string
        if key.endswith("_pct") or key == "pct_from_price":
            assert non_none(annotation) == {float}, key


def test_detail_context_embeds_the_risk_contract() -> None:
    hints = typing.get_type_hints(contracts.DetailContext)
    assert non_none(hints["risk"]) == {contracts.RiskAlertData}

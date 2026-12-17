"""RiskAlertData for template B, the risk reminder and ``/detail`` (SPEC M4-M11 §B.6, notifier.contracts).

Joins the parts of one evaluation (data gate, the 10 answers, level, scenarios) with the position and its
valuation into the JSON contract. Money, prices and quantities are decimal strings, ratios floats,
percentages in percent and times ISO 8601 with a time zone (SPEC §D.1). Everything in the result is JSON
serialisable as it is.

- ``prices``: the primary reference first, then IDX and BUSD, then any other reference.
- ``assumptions``: the cost model's ratios under the CostModel.as_dict keys ``fee``, ``slippage`` and
  ``sell_tax`` (ajaib_assumed_v1: 0.003, 0.001, 0.0021); the template prints them as "Asumsi: ...".
- ``insufficient``: the data-gate codes (app.risk.gate.MISSING_CODES). Questions that could not be answered
  are in ``checklist`` with answer ``unknown``; with 4 of them the level is INSUFFICIENT.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.notifier.contracts import PriceRef, RiskAlertData, RiskCheckData
from app.portfolio.prices import Price
from app.portfolio.valuation import REFERENCES, plain
from app.risk.checklist import RULES_VERSION, CheckAnswer, answer_counts
from app.risk.gate import GateResult
from app.risk.levels import RiskLevel
from app.risk.scenarios import ScenarioSet
from app.ta.paper import AJAIB_ASSUMED, CostModel


def _decimal(value: Any, key: str) -> Decimal | None:
    """A Decimal, an int or a decimal string; floats are refused (money is never a float, SPEC §D.1)."""
    if value is None:
        return None
    if isinstance(value, bool | float):
        raise TypeError(f"{key} must be a Decimal or a decimal string, not {value!r}")
    if isinstance(value, Decimal | int):
        number = Decimal(value)
    else:
        try:
            number = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"{key} is not a number: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"{key} is not finite: {value!r}")
    return number


def _text(value: Any, key: str) -> str | None:
    number = _decimal(value, key)
    return None if number is None else plain(number)


def _percent(value: Any, key: str) -> float | None:
    if isinstance(value, float):
        return value
    number = _decimal(value, key)
    return None if number is None else float(number)


def _ordered_refs(refs: Sequence[str], primary: str | None) -> list[str]:
    def rank(ref: str) -> tuple[int, int, str]:
        known = REFERENCES.index(ref) if ref in REFERENCES else len(REFERENCES)
        return (0 if ref == primary else 1, known, ref)

    return sorted(refs, key=rank)


def _price_refs(
    valuation: Mapping[str, Any], primary: Price | None, evaluated_at: datetime
) -> list[PriceRef]:
    views: Mapping[str, Mapping[str, Any]] = valuation.get("prices") or {}
    primary_ref = primary.ref if primary is not None else valuation.get("primary")
    refs: list[PriceRef] = []
    for ref in _ordered_refs(list(views), primary_ref):
        view = views[ref]
        price = _text(view.get("price_idr"), f"prices.{ref}.price_idr")
        if price is None:
            continue
        refs.append(
            PriceRef(
                ref=ref, price_idr=price, age_s=int(view.get("age_s") or 0), stale=bool(view.get("stale"))
            )
        )
    if not refs and primary is not None:
        refs.append(
            PriceRef(
                ref=primary.ref,
                price_idr=plain(primary.price_idr),
                age_s=round(primary.age_s(evaluated_at)),
                stale=primary.stale(evaluated_at),
            )
        )
    return refs


def _check(answer: CheckAnswer) -> RiskCheckData:
    return RiskCheckData(
        number=answer.number, code=answer.code, answer=answer.answer, evidence=dict(answer.evidence)
    )


def risk_alert_data(
    *,
    portfolio: str,
    asset: str,
    level: RiskLevel,
    previous: RiskLevel | None,
    answers: Sequence[CheckAnswer],
    scenario_set: ScenarioSet | None,
    gate: GateResult,
    valuation: Mapping[str, Any],
    evaluated_at: datetime,
    costs: CostModel = AJAIB_ASSUMED,
) -> RiskAlertData:
    """The contract for one evaluation of one position.

    ``valuation``: app.portfolio.valuation.valuation_view() of the position (``prices``, ``primary``,
    ``unrealized_idr``, ``unrealized_pct``, ``exit_pnl_idr``, ``idx_vs_busd_pct``) plus the position's
    ``quantity``, ``cost_basis_idr`` and ``avg_cost_idr``; values as Decimal, int or decimal strings, None
    when unknown. ``answers`` may be empty (gate failed, questions not evaluated); ``scenario_set`` None
    gives no scenarios. Raises ValueError for a time without a time zone or a malformed number, TypeError
    for money given as a float.
    """
    if evaluated_at.utcoffset() is None:
        raise ValueError(f"time {evaluated_at.isoformat()} has no time zone")
    ordered = sorted(answers, key=lambda answer: answer.number)
    return RiskAlertData(
        portfolio=portfolio,
        asset=asset,
        level=level.value,
        previous_level=None if previous is None else previous.value,
        evaluated_at=evaluated_at.isoformat(),
        rules_version=RULES_VERSION,
        quantity=_text(valuation.get("quantity"), "quantity"),
        cost_basis_idr=_text(valuation.get("cost_basis_idr"), "cost_basis_idr"),
        avg_cost_idr=_text(valuation.get("avg_cost_idr"), "avg_cost_idr"),
        prices=_price_refs(valuation, gate.primary, evaluated_at),
        idx_vs_busd_pct=_percent(valuation.get("idx_vs_busd_pct"), "idx_vs_busd_pct"),
        unrealized_idr=_text(valuation.get("unrealized_idr"), "unrealized_idr"),
        unrealized_pct=_percent(valuation.get("unrealized_pct"), "unrealized_pct"),
        exit_pnl_idr=_text(valuation.get("exit_pnl_idr"), "exit_pnl_idr"),
        checklist=[_check(answer) for answer in ordered],
        counts=answer_counts(ordered),
        scenarios=[] if scenario_set is None else list(scenario_set.scenarios),
        assumptions={"fee": costs.fee, "slippage": costs.slippage, "sell_tax": costs.sell_tax},
        slippage_warning=scenario_set is not None and scenario_set.slippage_warning,
        verified_support=scenario_set is not None and scenario_set.verified_support,
        insufficient=list(gate.missing),
    )

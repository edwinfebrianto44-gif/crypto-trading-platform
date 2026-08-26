"""
Unit tests for the Risk Management Engine.
"""

from decimal import Decimal
import pytest

from app.engine.risk_engine import RiskEngine, RiskValidationError


def test_position_sizing_fixed():
    price = Decimal("50000")
    balance = Decimal("10000")
    qty = RiskEngine.calculate_position_size(
        "FIXED", price, balance, fixed_amount_usd=Decimal("500")
    )
    assert qty == Decimal("0.01000000")


def test_position_sizing_percentage():
    price = Decimal("2500")
    balance = Decimal("10000")
    # 10% of $10,000 = $1,000 / $2,500 = 0.4 ETH
    qty = RiskEngine.calculate_position_size(
        "PERCENTAGE", price, balance, balance_percent=Decimal("10")
    )
    assert qty == Decimal("0.40000000")


def test_position_sizing_risk_based():
    price = Decimal("100")
    balance = Decimal("10000")
    stop_loss = Decimal("95")  # $5 risk per unit
    # 2% of $10,000 = $200 risk max / $5 = 40 units
    qty = RiskEngine.calculate_position_size(
        "RISK_BASED",
        price,
        balance,
        risk_per_trade_percent=Decimal("2"),
        stop_loss_price=stop_loss,
    )
    assert qty == Decimal("40.00000000")


def test_liquidation_price_long():
    entry = Decimal("60000")
    leverage = 10
    liq = RiskEngine.calculate_liquidation_price(entry, leverage, side="LONG")
    # 60000 * (1 - 0.1 + 0.005) = 60000 * 0.905 = 54300
    assert liq == Decimal("54300.00000000")


def test_liquidation_price_short():
    entry = Decimal("60000")
    leverage = 10
    liq = RiskEngine.calculate_liquidation_price(entry, leverage, side="SHORT")
    # 60000 * (1 + 0.1 - 0.005) = 60000 * 1.095 = 65700
    assert liq == Decimal("65700.00000000")


def test_margin_required():
    price = Decimal("50000")
    qty = Decimal("0.2")
    leverage = 5
    # Notional = $10,000 / 5 = $2,000 margin
    margin = RiskEngine.calculate_margin_required(price, qty, leverage)
    assert margin == Decimal("2000.00")


def test_take_profit_levels_evaluation():
    entry = Decimal("1000")
    rules = [
        {"percentage": "5", "quantity_percent": "50"},
        {"percentage": "10", "quantity_percent": "50"},
    ]
    evaluated = RiskEngine.evaluate_take_profit_levels(entry, "LONG", rules)
    assert len(evaluated) == 2
    assert evaluated[0]["target_price"] == "1050.00000000"
    assert evaluated[1]["target_price"] == "1100.00000000"

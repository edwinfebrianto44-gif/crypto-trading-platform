"""
Unit tests for Decimal utilities and safe financial calculations.
"""

from decimal import Decimal
import pytest

from app.utils.decimal_utils import (
    calculate_pnl,
    calculate_pnl_percent,
    round_price,
    round_usd,
    to_decimal,
)


def test_to_decimal_conversion():
    assert to_decimal("65000.50") == Decimal("65000.50")
    assert to_decimal(100) == Decimal("100")
    assert to_decimal(12.34) == Decimal("12.34")
    assert to_decimal(Decimal("50")) == Decimal("50")

    with pytest.raises(ValueError):
        to_decimal("invalid_number")


def test_calculate_pnl_long():
    entry = Decimal("50000")
    exit_p = Decimal("55000")
    qty = Decimal("0.5")

    pnl = calculate_pnl(entry, exit_p, qty, side="LONG")
    assert pnl == Decimal("2500.0")

    pct = calculate_pnl_percent(entry, exit_p, side="LONG")
    assert pct == Decimal("10.0")


def test_calculate_pnl_short():
    entry = Decimal("50000")
    exit_p = Decimal("45000")
    qty = Decimal("0.5")

    pnl = calculate_pnl(entry, exit_p, qty, side="SHORT")
    assert pnl == Decimal("2500.0")

    pct = calculate_pnl_percent(entry, exit_p, side="SHORT")
    assert pct == Decimal("10.0")


def test_rounding():
    assert round_usd(Decimal("123.456")) == Decimal("123.46")
    assert round_price(Decimal("0.123456789")) == Decimal("0.12345679")

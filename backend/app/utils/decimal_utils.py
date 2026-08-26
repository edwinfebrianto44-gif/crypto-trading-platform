"""
Decimal utilities — safe financial calculations.

All financial calculations MUST use Decimal, never float.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Standard precision for crypto prices (8 decimal places)
PRICE_PRECISION = Decimal("0.00000001")

# Standard precision for USD amounts (2 decimal places)
USD_PRECISION = Decimal("0.01")


def to_decimal(value: str | float | int | Decimal) -> Decimal:
    """
    Safely convert a value to Decimal.

    Always use string conversion for float values to avoid
    floating-point representation errors.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"Cannot convert '{value}' to Decimal")


def round_price(value: Decimal, precision: Decimal = PRICE_PRECISION) -> Decimal:
    """Round a price to the specified precision."""
    return value.quantize(precision, rounding=ROUND_HALF_UP)


def round_usd(value: Decimal) -> Decimal:
    """Round a USD amount to 2 decimal places."""
    return value.quantize(USD_PRECISION, rounding=ROUND_HALF_UP)


def calculate_pnl(
    entry_price: Decimal,
    exit_price: Decimal,
    quantity: Decimal,
    side: str,
) -> Decimal:
    """
    Calculate PnL for a position.

    For LONG: PnL = (exit - entry) × quantity
    For SHORT: PnL = (entry - exit) × quantity
    """
    if side.upper() == "LONG":
        return (exit_price - entry_price) * quantity
    else:
        return (entry_price - exit_price) * quantity


def calculate_pnl_percent(
    entry_price: Decimal,
    exit_price: Decimal,
    side: str,
) -> Decimal:
    """Calculate PnL percentage."""
    if entry_price == 0:
        return Decimal("0")

    if side.upper() == "LONG":
        return ((exit_price - entry_price) / entry_price) * Decimal("100")
    else:
        return ((entry_price - exit_price) / entry_price) * Decimal("100")

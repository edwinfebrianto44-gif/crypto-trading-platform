"""
Risk Management Engine — Position sizing, stop-loss, multi-level take-profit, leverage, and liquidation preview.

All financial calculations strictly utilize Decimal arithmetic to prevent floating-point rounding errors.
"""

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.core.logging import get_logger
from app.utils.decimal_utils import to_decimal, round_price, round_usd

logger = get_logger("risk_engine")

DEFAULT_MAINTENANCE_MARGIN_RATE = Decimal("0.005")  # 0.5% standard maintenance margin


class RiskValidationError(Exception):
    """Raised when a trade fails risk policy checks."""
    pass


class RiskEngine:
    """Modular risk calculation and validation engine."""

    @staticmethod
    def calculate_position_size(
        sizing_type: str,
        price: Decimal,
        account_balance: Decimal,
        *,
        fixed_amount_usd: Decimal | None = None,
        balance_percent: Decimal | None = None,
        risk_per_trade_percent: Decimal | None = None,
        stop_loss_price: Decimal | None = None,
    ) -> Decimal:
        """
        Calculate safe order quantity based on selected sizing model:
        1. FIXED: quantity = fixed_usd / price
        2. PERCENTAGE: quantity = (balance * (pct / 100)) / price
        3. RISK_BASED: quantity = (balance * (risk_pct / 100)) / abs(entry - stop_loss)
        """
        if price <= Decimal("0"):
            raise RiskValidationError("Price must be positive for position sizing")

        sizing_upper = sizing_type.upper()

        if sizing_upper == "FIXED":
            amount = fixed_amount_usd or Decimal("100")
            quantity = amount / price
            return quantity.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)

        elif sizing_upper == "PERCENTAGE":
            pct = balance_percent or Decimal("5")  # Default 5% of portfolio
            if pct <= Decimal("0") or pct > Decimal("100"):
                raise RiskValidationError(f"Invalid balance percentage: {pct}%")
            allocated_usd = account_balance * (pct / Decimal("100"))
            quantity = allocated_usd / price
            return quantity.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)

        elif sizing_upper == "RISK_BASED":
            if not stop_loss_price or stop_loss_price == price:
                # Fallback to fixed 2% allocation if stop loss not provided
                allocated_usd = account_balance * Decimal("0.02")
                return (allocated_usd / price).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)

            risk_pct = risk_per_trade_percent or Decimal("2")  # Standard 2% risk rule
            max_loss_usd = account_balance * (risk_pct / Decimal("100"))
            price_risk_per_unit = abs(price - stop_loss_price)

            quantity = max_loss_usd / price_risk_per_unit
            return quantity.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)

        else:
            # Default fallback
            return (Decimal("100") / price).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_liquidation_price(
        entry_price: Decimal,
        leverage: int,
        side: str,
        maintenance_margin_rate: Decimal = DEFAULT_MAINTENANCE_MARGIN_RATE,
    ) -> Decimal:
        """
        Calculate estimated liquidation price for isolated futures positions.
        LONG:  liq = entry * (1 - 1/leverage + maintenance_rate)
        SHORT: liq = entry * (1 + 1/leverage - maintenance_rate)
        """
        if leverage < 1:
            raise RiskValidationError("Leverage must be at least 1x")

        lev_dec = Decimal(str(leverage))
        side_upper = side.upper()

        if side_upper in ("LONG", "BUY"):
            liq = entry_price * (Decimal("1") - (Decimal("1") / lev_dec) + maintenance_margin_rate)
            return round_price(max(liq, Decimal("0")))
        else:
            liq = entry_price * (Decimal("1") + (Decimal("1") / lev_dec) - maintenance_margin_rate)
            return round_price(liq)

    @staticmethod
    def calculate_margin_required(
        price: Decimal, quantity: Decimal, leverage: int
    ) -> Decimal:
        """Calculate initial margin required = (price * quantity) / leverage."""
        if leverage < 1:
            leverage = 1
        notional_value = price * quantity
        margin = notional_value / Decimal(str(leverage))
        return round_usd(margin)

    @staticmethod
    def evaluate_take_profit_levels(
        entry_price: Decimal,
        side: str,
        tp_rules: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        Compute target prices and partial close quantities for multiple Take-Profit levels.
        Example rule: {"percentage": "2.5", "quantity_percent": "50"}
        """
        evaluated = []
        side_upper = side.upper()

        for idx, rule in enumerate(tp_rules, start=1):
            pct = to_decimal(rule.get("percentage", "0"))
            qty_pct = to_decimal(rule.get("quantity_percent", "100"))

            if side_upper in ("LONG", "BUY"):
                target = entry_price * (Decimal("1") + (pct / Decimal("100")))
            else:
                target = entry_price * (Decimal("1") - (pct / Decimal("100")))

            evaluated.append(
                {
                    "tp_level": idx,
                    "target_price": str(round_price(target)),
                    "gain_percent": str(pct),
                    "close_percent": str(qty_pct),
                }
            )

        return evaluated

    @staticmethod
    def calculate_stop_loss_price(
        entry_price: Decimal,
        side: str,
        stop_loss_percent: Decimal,
    ) -> Decimal:
        """Calculate stop loss price based on percentage drop/rise."""
        side_upper = side.upper()
        if side_upper in ("LONG", "BUY"):
            sl = entry_price * (Decimal("1") - (stop_loss_percent / Decimal("100")))
        else:
            sl = entry_price * (Decimal("1") + (stop_loss_percent / Decimal("100")))

        return round_price(max(sl, Decimal("0")))

    @staticmethod
    def generate_risk_preview(
        entry_price: Decimal,
        quantity: Decimal,
        leverage: int,
        side: str,
        stop_loss_pct: Decimal | None = None,
        tp_rules: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Generate complete pre-trade risk and margin summary."""
        notional = entry_price * quantity
        margin = RiskEngine.calculate_margin_required(entry_price, quantity, leverage)
        liq_price = RiskEngine.calculate_liquidation_price(entry_price, leverage, side)

        sl_price = None
        if stop_loss_pct:
            sl_price = str(RiskEngine.calculate_stop_loss_price(entry_price, side, stop_loss_pct))

        tp_levels = []
        if tp_rules:
            tp_levels = RiskEngine.evaluate_take_profit_levels(entry_price, side, tp_rules)

        return {
            "entry_price": str(round_price(entry_price)),
            "quantity": str(quantity),
            "notional_value_usd": str(round_usd(notional)),
            "margin_required_usd": str(margin),
            "leverage": leverage,
            "side": side.upper(),
            "estimated_liquidation_price": str(liq_price),
            "stop_loss_price": sl_price,
            "take_profit_levels": tp_levels,
        }

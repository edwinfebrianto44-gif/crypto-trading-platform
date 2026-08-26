"""
Risk management endpoints — Preview position sizing, margin requirements, and liquidation prices.
"""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.v1.dependencies import get_current_active_user
from app.engine.risk_engine import RiskEngine
from app.models.user import User
from app.schemas.common import APIResponse
from app.utils.decimal_utils import to_decimal

router = APIRouter(prefix="/risk", tags=["Risk Management"])


class RiskPreviewRequest(BaseModel):
    entry_price: float = Field(gt=0, description="Entry price")
    quantity: float = Field(gt=0, description="Position quantity")
    leverage: int = Field(default=1, ge=1, le=125, description="Leverage")
    side: str = Field(default="LONG", description="LONG or SHORT")
    stop_loss_pct: float | None = Field(default=None, ge=0, le=100)
    take_profit_rules: list[dict[str, Any]] | None = None


class PositionSizingRequest(BaseModel):
    sizing_type: str = Field(default="FIXED", description="FIXED, PERCENTAGE, RISK_BASED")
    price: float = Field(gt=0)
    account_balance: float = Field(gt=0, default=10000.0)
    fixed_amount_usd: float | None = None
    balance_percent: float | None = None
    risk_per_trade_percent: float | None = None
    stop_loss_price: float | None = None


@router.post("/preview", response_model=APIResponse[dict[str, Any]])
async def preview_risk(
    request: RiskPreviewRequest,
    current_user: User = Depends(get_current_active_user),
) -> APIResponse[dict[str, Any]]:
    """Calculate pre-trade risk metrics, margin required, and liquidation price."""
    preview = RiskEngine.generate_risk_preview(
        entry_price=to_decimal(request.entry_price),
        quantity=to_decimal(request.quantity),
        leverage=request.leverage,
        side=request.side,
        stop_loss_pct=to_decimal(request.stop_loss_pct) if request.stop_loss_pct else None,
        tp_rules=request.take_profit_rules,
    )
    return APIResponse(success=True, data=preview)


@router.post("/position-size", response_model=APIResponse[dict[str, str]])
async def calculate_size(
    request: PositionSizingRequest,
    current_user: User = Depends(get_current_active_user),
) -> APIResponse[dict[str, str]]:
    """Compute position size quantity based on risk parameters."""
    qty = RiskEngine.calculate_position_size(
        sizing_type=request.sizing_type,
        price=to_decimal(request.price),
        account_balance=to_decimal(request.account_balance),
        fixed_amount_usd=to_decimal(request.fixed_amount_usd) if request.fixed_amount_usd else None,
        balance_percent=to_decimal(request.balance_percent) if request.balance_percent else None,
        risk_per_trade_percent=to_decimal(request.risk_per_trade_percent)
        if request.risk_per_trade_percent
        else None,
        stop_loss_price=to_decimal(request.stop_loss_price) if request.stop_loss_price else None,
    )
    return APIResponse(success=True, data={"calculated_quantity": str(qty)})

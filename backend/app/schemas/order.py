"""
Order and Position schemas — DTOs for order/position endpoints.
"""

from datetime import datetime

from pydantic import BaseModel


class OrderResponse(BaseModel):
    """Order response DTO."""
    id: str
    strategy_id: str | None
    exchange_order_id: str | None
    symbol: str
    side: str
    order_type: str
    market_type: str
    position_side: str | None
    quantity: str
    price: str | None
    filled_quantity: str
    average_fill_price: str | None
    commission: str
    status: str
    trading_mode: str
    retry_count: int
    error_message: str | None
    submitted_at: datetime | None
    filled_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PositionResponse(BaseModel):
    """Position response DTO."""
    id: str
    strategy_id: str | None
    symbol: str
    side: str
    market_type: str
    entry_price: str
    current_price: str
    quantity: str
    unrealized_pnl: str
    realized_pnl: str
    margin_used: str
    leverage: int
    status: str
    trading_mode: str
    opened_at: datetime
    closed_at: datetime | None

    model_config = {"from_attributes": True}


class TradeResponse(BaseModel):
    """Trade response DTO."""
    id: str
    symbol: str
    side: str
    price: str
    quantity: str
    commission: str
    realized_pnl: str
    trading_mode: str
    traded_at: datetime

    model_config = {"from_attributes": True}

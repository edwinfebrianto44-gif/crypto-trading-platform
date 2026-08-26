"""
Strategy schemas — DTOs for strategy CRUD operations.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class StrategyRuleCreate(BaseModel):
    """Schema for creating a strategy rule."""
    rule_type: Literal["ENTRY", "TAKE_PROFIT", "STOP_LOSS"]
    priority: int = 0
    target_price: str | None = None
    percentage: str | None = None
    quantity_percent: str | None = None
    parameters: dict | None = None
    is_active: bool = True


class StrategyRuleResponse(BaseModel):
    """Schema for strategy rule in responses."""
    id: str
    rule_type: str
    priority: int
    target_price: str | None
    percentage: str | None
    quantity_percent: str | None
    parameters: dict | None
    is_active: bool

    model_config = {"from_attributes": True}


class StrategyCreate(BaseModel):
    """Schema for creating a new strategy."""
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    exchange: str = "BINANCE"
    market_type: Literal["SPOT", "FUTURES"]
    symbol: str = Field(min_length=1, max_length=30, examples=["BTCUSDT"])
    leverage: int = Field(default=1, ge=1, le=125)
    margin_type: Literal["ISOLATED", "CROSS"] | None = None
    order_type: Literal["MARKET", "LIMIT"] = "MARKET"
    position_side: Literal["LONG", "SHORT"] = "LONG"
    trading_mode: Literal["REAL", "PAPER"] = "PAPER"
    credential_id: str | None = None
    rules: list[StrategyRuleCreate] = Field(default_factory=list)
    metadata: dict | None = None


class StrategyUpdate(BaseModel):
    """Schema for updating a strategy (partial update)."""
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    leverage: int | None = Field(default=None, ge=1, le=125)
    margin_type: Literal["ISOLATED", "CROSS"] | None = None
    order_type: Literal["MARKET", "LIMIT"] | None = None
    position_side: Literal["LONG", "SHORT"] | None = None
    trading_mode: Literal["REAL", "PAPER"] | None = None
    credential_id: str | None = None
    metadata: dict | None = None


class StrategyResponse(BaseModel):
    """Strategy response DTO."""
    id: str
    name: str
    description: str | None
    exchange: str
    market_type: str
    symbol: str
    leverage: int
    margin_type: str | None
    order_type: str
    position_side: str
    trading_mode: str
    status: str
    webhook_secret: str
    rules: list[StrategyRuleResponse] = []
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class StrategyListResponse(BaseModel):
    """Minimal strategy data for list views."""
    id: str
    name: str
    exchange: str
    market_type: str
    symbol: str
    trading_mode: str
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}

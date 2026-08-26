"""
Webhook schemas — TradingView webhook payload validation.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class TradingViewWebhookPayload(BaseModel):
    """
    Expected payload from TradingView webhook alerts.

    The signal_id field serves as an idempotency key.
    If TradingView sends the same signal_id twice, the second
    request will be detected as a duplicate and not processed.
    """
    strategy_id: str = Field(description="UUID of the target strategy")
    symbol: str = Field(min_length=1, max_length=30, examples=["BTCUSDT"])
    action: Literal["BUY", "SELL", "CLOSE"]
    price: float = Field(gt=0, description="Signal price")
    timestamp: int = Field(description="Unix timestamp of the signal")
    secret: str = Field(min_length=1, description="Webhook secret for validation")
    signal_id: str = Field(
        min_length=1,
        description="Unique signal identifier for idempotency",
    )


class WebhookResponse(BaseModel):
    """Response for webhook requests."""
    status: str  # accepted, duplicate, rejected
    signal_id: str
    message: str


class WebhookEventResponse(BaseModel):
    """Webhook event in API responses."""
    id: str
    strategy_id: str | None
    signal_id: str
    validation_status: str
    rejection_reason: str | None
    received_at: datetime
    processed_at: datetime | None

    model_config = {"from_attributes": True}

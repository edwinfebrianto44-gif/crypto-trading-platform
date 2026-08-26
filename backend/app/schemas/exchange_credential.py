"""
Exchange credential schemas — DTOs for API key management.

API secrets are NEVER returned in responses. Only masked API keys are shown.
"""

from datetime import datetime

from pydantic import BaseModel, Field


class ExchangeCredentialCreate(BaseModel):
    """Schema for adding exchange API credentials."""
    exchange: str = "BINANCE"
    label: str = Field(min_length=1, max_length=100, examples=["Main Trading Account"])
    api_key: str = Field(min_length=1, description="Exchange API key")
    api_secret: str = Field(min_length=1, description="Exchange API secret")


class ExchangeCredentialResponse(BaseModel):
    """
    Exchange credential response — API secret is NEVER included.

    api_key_masked shows only the last 4 characters.
    """
    id: str
    exchange: str
    label: str
    api_key_masked: str  # e.g., "************abcd"
    is_active: bool
    last_validated_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}

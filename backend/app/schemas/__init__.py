"""Schemas package."""

from app.schemas.analytics import DashboardOverview, PerformanceMetrics, StrategyPerformance
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
    VerifyEmailRequest,
)
from app.schemas.common import (
    APIErrorResponse,
    APIResponse,
    HealthResponse,
    PaginationMeta,
    PaginationParams,
)
from app.schemas.exchange_credential import ExchangeCredentialCreate, ExchangeCredentialResponse
from app.schemas.order import OrderResponse, PositionResponse, TradeResponse
from app.schemas.strategy import (
    StrategyCreate,
    StrategyListResponse,
    StrategyResponse,
    StrategyRuleCreate,
    StrategyUpdate,
)
from app.schemas.webhook import TradingViewWebhookPayload, WebhookEventResponse, WebhookResponse

__all__ = [
    "APIErrorResponse",
    "APIResponse",
    "DashboardOverview",
    "ExchangeCredentialCreate",
    "ExchangeCredentialResponse",
    "ForgotPasswordRequest",
    "HealthResponse",
    "LoginRequest",
    "OrderResponse",
    "PaginationMeta",
    "PaginationParams",
    "PerformanceMetrics",
    "PositionResponse",
    "RefreshTokenRequest",
    "RegisterRequest",
    "ResetPasswordRequest",
    "StrategyCreate",
    "StrategyListResponse",
    "StrategyPerformance",
    "StrategyResponse",
    "StrategyRuleCreate",
    "StrategyUpdate",
    "TokenResponse",
    "TradeResponse",
    "TradingViewWebhookPayload",
    "UserResponse",
    "VerifyEmailRequest",
    "WebhookEventResponse",
    "WebhookResponse",
]

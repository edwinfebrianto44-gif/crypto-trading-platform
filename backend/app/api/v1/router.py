"""
API v1 Router — aggregates all endpoint routers.
"""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    analytics,
    auth,
    exchange_credentials,
    health,
    orders,
    positions,
    risk,
    strategies,
    webhooks,
)

api_router = APIRouter()

api_router.include_router(auth.router)
api_router.include_router(health.router)
api_router.include_router(strategies.router)
api_router.include_router(webhooks.router)
api_router.include_router(exchange_credentials.router)
api_router.include_router(orders.router)
api_router.include_router(positions.router)
api_router.include_router(analytics.router)
api_router.include_router(risk.router)

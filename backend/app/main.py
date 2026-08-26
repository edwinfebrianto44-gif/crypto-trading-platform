"""
Crypto Trading Platform — FastAPI Application Entry Point

The main application factory that assembles all components:
middleware, routers, CORS, and lifecycle events.
"""

from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.middleware.error_handler import ErrorHandlerMiddleware
from app.api.middleware.rate_limit import RateLimitMiddleware
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.logging import setup_logging

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifecycle — startup and shutdown events."""
    # Startup
    setup_logging()
    yield
    # Shutdown
    from app.core.redis import redis_client
    await redis_client.close()


def create_app() -> FastAPI:
    """Application factory."""
    app = FastAPI(
        title=settings.APP_NAME,
        description="Automated Crypto Trading Platform — TradingView Webhook to Binance",
        version="0.1.0",
        docs_url="/docs" if settings.is_development else None,
        redoc_url="/redoc" if settings.is_development else None,
        openapi_url="/openapi.json" if settings.is_development else None,
        lifespan=lifespan,
    )

    # ---- Middleware (order matters — last added = first executed) ----

    # Error handler (outermost)
    app.add_middleware(ErrorHandlerMiddleware)

    # Rate Limiter
    app.add_middleware(RateLimitMiddleware)

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---- Routes ----
    app.include_router(api_router, prefix=settings.API_V1_PREFIX)

    return app


# Create the application instance
app = create_app()

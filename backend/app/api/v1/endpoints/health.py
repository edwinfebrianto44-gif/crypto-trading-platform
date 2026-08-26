"""
Health check endpoints — verify service connectivity.
"""

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis
from app.schemas.common import HealthResponse

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """Basic health check."""
    return HealthResponse(
        status="healthy",
        service="crypto-trading-platform",
    )


@router.get("/database", response_model=HealthResponse)
async def health_database(
    db: AsyncSession = Depends(get_db),
) -> HealthResponse:
    """Check database connectivity."""
    try:
        result = await db.execute(text("SELECT 1"))
        result.scalar()
        return HealthResponse(
            status="healthy",
            service="postgresql",
            details={"connected": True},
        )
    except Exception as e:
        return HealthResponse(
            status="unhealthy",
            service="postgresql",
            details={"connected": False, "error": str(e)},
        )


@router.get("/redis", response_model=HealthResponse)
async def health_redis(
    redis: Redis = Depends(get_redis),
) -> HealthResponse:
    """Check Redis connectivity."""
    try:
        pong = await redis.ping()
        return HealthResponse(
            status="healthy",
            service="redis",
            details={"connected": True, "ping": pong},
        )
    except Exception as e:
        return HealthResponse(
            status="unhealthy",
            service="redis",
            details={"connected": False, "error": str(e)},
        )

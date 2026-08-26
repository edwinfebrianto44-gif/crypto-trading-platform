"""
Rate Limiter Middleware — Redis-based token bucket / sliding window rate limiting.

Limits request frequency based on IP address or authenticated user ID.
"""

import time
from typing import Callable

from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.redis import redis_client

settings = get_settings()
logger = get_logger("rate_limiter")

# Route-specific rate limits (requests per minute)
ROUTE_LIMITS: dict[str, int] = {
    "/api/v1/auth/login": 5,
    "/api/v1/auth/register": 5,
    "/api/v1/webhooks/tradingview": 30,
    "/api/v1/exchange-credentials": 10,
}
DEFAULT_LIMIT = settings.RATE_LIMIT_PER_MINUTE


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ):
        # Skip health check endpoints
        if request.url.path.startswith("/api/v1/health"):
            return await call_next(request)

        # Skip non-API requests (e.g., docs if enabled)
        if not request.url.path.startswith("/api/v1/"):
            return await call_next(request)

        client_ip = request.client.host if request.client else "unknown"
        path = request.url.path

        # Find applicable rate limit
        limit = ROUTE_LIMITS.get(path, DEFAULT_LIMIT)
        window = 60  # 1 minute window
        key = f"rate_limit:{path}:{client_ip}:{int(time.time() // window)}"

        try:
            current_count = await redis_client.incr(key)
            if current_count == 1:
                await redis_client.expire(key, window)

            if current_count > limit:
                logger.warning(
                    "Rate limit exceeded",
                    ip=client_ip,
                    path=path,
                    count=current_count,
                    limit=limit,
                )
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={
                        "success": False,
                        "error": {
                            "code": "RATE_LIMIT_EXCEEDED",
                            "message": f"Too many requests. Limit is {limit} requests per minute.",
                            "details": [],
                        },
                    },
                    headers={"Retry-After": str(window)},
                )
        except Exception as e:
            # If Redis is temporarily unreachable, do not block requests in dev/fallback
            logger.error("Rate limiter Redis check failed", error=str(e))

        return await call_next(request)

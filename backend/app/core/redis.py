"""
Crypto Trading Platform — Redis Client

Redis connection for caching, rate limiting, and session management.
"""

from redis.asyncio import Redis

from app.core.config import get_settings

settings = get_settings()

redis_client = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    max_connections=20,
)


async def get_redis() -> Redis:
    """Dependency that provides a Redis client."""
    return redis_client

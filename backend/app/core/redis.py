"""Redis client factory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from redis.asyncio import Redis

if TYPE_CHECKING:
    from app.core.config import RedisSettings


def create_redis(settings: RedisSettings, *, client_name: str) -> Redis:
    # socket_timeout must exceed the longest blocking read (XREADGROUP BLOCK 5 s).
    return Redis(
        host=settings.host,
        port=settings.port,
        db=settings.db,
        password=settings.password.get_secret_value(),
        decode_responses=True,
        socket_timeout=30,
        socket_connect_timeout=5,
        health_check_interval=30,
        client_name=f"crypto-intel:{client_name}",
    )

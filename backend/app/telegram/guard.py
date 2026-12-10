"""One poller per stack, and one alert per polling conflict (docs/BOT.md).

Telegram allows a single getUpdates consumer per bot token. Inside one stack a Redis lock keeps a second bot
process (for example a stray ``docker compose run bot``) from polling. Another machine with the same token
cannot be locked out this way; Telegram then answers HTTP 409, which ``ConflictState`` turns into one alert
and one recovery message, even across restarts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from app.core.clock import Clock

LOCK_KEY = "bot:poller_lock"
BLOCKED_KEY = "bot:polling_blocked"

_REFRESH = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
)
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"


class PollerLock:
    def __init__(self, redis: Redis, *, token: str, ttl_s: float) -> None:
        self._redis = redis
        self._token = token
        self._ttl_ms = int(ttl_s * 1000)

    async def hold(self) -> bool:
        """Take or extend the lock; False while another process holds it."""
        if await self._redis.set(LOCK_KEY, self._token, nx=True, px=self._ttl_ms):
            return True
        return bool(await self._redis.eval(_REFRESH, 1, LOCK_KEY, self._token, self._ttl_ms))

    async def release(self) -> None:
        await self._redis.eval(_RELEASE, 1, LOCK_KEY, self._token)


class ConflictState:
    """A conflict episode starts with the first 409 and ends after ``settle_s`` of polling without one.

    Two pollers on one token take turns: a new getUpdates request ends the pending one with HTTP 409, so each
    side polls fine until the other retries. Ending the episode at the first successful poll would send an
    alert and a recovery message on every turn. The episode itself lives in Redis and survives restarts;
    the success streak is kept in memory and starts again after a restart.
    """

    def __init__(self, redis: Redis, *, clock: Clock, settle_s: float) -> None:
        self._redis = redis
        self._clock = clock
        self.settle_s = settle_s
        self._working_since: float | None = None

    async def mark_blocked(self, detail: str) -> bool:
        """Record a 409. True only for the first one of an episode (time to alert)."""
        self._working_since = None
        return bool(await self._redis.set(BLOCKED_KEY, detail[:300], nx=True))

    async def mark_working(self) -> bool:
        """Record a successful poll. True when this ends an episode (time for the recovery message)."""
        now = self._clock.monotonic()
        if self._working_since is None:
            self._working_since = now
        if now - self._working_since < self.settle_s:
            return False
        return bool(await self._redis.delete(BLOCKED_KEY))

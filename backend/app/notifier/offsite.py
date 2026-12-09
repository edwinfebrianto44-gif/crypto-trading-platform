"""Off-host backup copy: send each new encrypted copy written by the backup service to the private chat.

The backup service encrypts the newest daily dump once a week (``backups/offsite/*.enc``, AES-256 with
the key ``BACKUP_ENCRYPTION_PASSPHRASE``). Telegram keeps the file outside the laptop at no cost; without
the key it cannot be read. Each send is recorded in ``job_runs`` so the backup watch alerts on failures.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import structlog

from app.core.timefmt import format_bytes
from app.notifier.templates import esc
from app.repositories.system import finish_job_run, start_job_run

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock
    from app.core.resilience.rate_limiter import TokenBucket

log = structlog.get_logger(__name__)

SEND_JOB = "backup_offsite_send"
SENT_KEY = "backup:offsite:sent"


class DocumentSender(Protocol):
    async def send_document(
        self,
        chat_id: int,
        filename: str,
        content: bytes,
        *,
        caption: str = "",
        disable_notification: bool = True,
    ) -> int: ...


class JobRecorder(Protocol):
    async def start(self, details: dict[str, Any]) -> uuid.UUID | None: ...

    async def finish(self, job_id: uuid.UUID | None, *, succeeded: bool, details: dict[str, Any]) -> None: ...


class DatabaseJobRecorder:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], *, service: str) -> None:
        self._sessions = sessions
        self._service = service

    async def start(self, details: dict[str, Any]) -> uuid.UUID | None:
        async with self._sessions() as session, session.begin():
            return await start_job_run(session, service=self._service, job=SEND_JOB, details=details)

    async def finish(self, job_id: uuid.UUID | None, *, succeeded: bool, details: dict[str, Any]) -> None:
        if job_id is None:
            return
        async with self._sessions() as session, session.begin():
            await finish_job_run(session, job_id, succeeded=succeeded, details=details)


def caption_for(path: Path, size: int) -> str:
    return (
        "🔐 <b>SALINAN BACKUP MINGGUAN</b>\n"
        f"{esc(path.name)} · {esc(format_bytes(size))}\n"
        "Terenkripsi AES-256 dengan kunci <code>BACKUP_ENCRYPTION_PASSPHRASE</code>. "
        "Cara membuka dan memulihkan: docs/BACKUP.md."
    )


class OffsiteSender:
    def __init__(
        self,
        *,
        directory: Path,
        sender: DocumentSender,
        chat_id: int,
        redis: Redis,
        recorder: JobRecorder,
        clock: Clock,
        interval_s: float,
        limiter: TokenBucket | None = None,
    ) -> None:
        self._directory = directory
        self._sender = sender
        self._chat_id = chat_id
        self._redis = redis
        self._recorder = recorder
        self._clock = clock
        self._interval_s = interval_s
        self._limiter = limiter
        self._last_check: float | None = None

    def newest(self) -> Path | None:
        if not self._directory.is_dir():
            return None
        copies = [path for path in self._directory.glob("*.enc") if path.is_file()]
        return max(copies, key=lambda path: (path.stat().st_mtime, path.name), default=None)

    async def check_once(self, *, force: bool = False) -> Path | None:
        """Send the newest copy unless it was sent already. Returns the file that was sent."""
        now = self._clock.time()
        if not force and self._last_check is not None and now - self._last_check < self._interval_s:
            return None
        self._last_check = now
        path = await asyncio.to_thread(self.newest)
        if path is None:
            return None
        if not force and await self._redis.sismember(SENT_KEY, path.name):
            return None
        content = await asyncio.to_thread(path.read_bytes)
        details: dict[str, Any] = {"file": path.name, "bytes": len(content)}
        job_id = await self._recorder.start(details)
        try:
            if self._limiter is not None:
                await self._limiter.acquire(max_wait_s=60)
            message_id = await self._sender.send_document(
                self._chat_id, path.name, content, caption=caption_for(path, len(content))
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
            await self._recorder.finish(job_id, succeeded=False, details={**details, "error": error})
            log.error("off-host backup copy not sent", file=path.name, error=error)
            raise
        await self._redis.sadd(SENT_KEY, path.name)
        await self._recorder.finish(job_id, succeeded=True, details={**details, "message_id": message_id})
        log.info("off-host backup copy sent", file=path.name, bytes=len(content))
        return path

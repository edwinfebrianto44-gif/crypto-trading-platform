"""Placeholder for services whose agents arrive in later phases (ingestor: Phase 1, analysis: Phase 2).

It takes part in the full runtime (heartbeat, watchdog, lifecycle events, graceful stop), so the deployment
wiring is verified before any agent exists.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from app.core.lifecycle import Service

if TYPE_CHECKING:
    from app.core.lifecycle import ServiceContext

_LOOP = "main"


class IdleService(Service):
    def __init__(self, name: str) -> None:
        self.name = name

    async def run(self, ctx: ServiceContext) -> None:
        runtime = ctx.settings.runtime
        ctx.watchdog.register(_LOOP, runtime.watchdog_max_silence_s)
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(_LOOP)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=runtime.heartbeat_interval_s)
        finally:
            ctx.watchdog.unregister(_LOOP)

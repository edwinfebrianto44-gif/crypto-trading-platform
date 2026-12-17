"""Bot service: receives commands from the private chat (docs/BOT.md). The only getUpdates consumer.

Loop ``update_poller``: poller lock → getMe and the command menu once → long poll → process each update →
store the offset. HTTP 409 (another poller or a webhook on this token) pauses polling with one alert, and
one recovery message once polling has stayed up. Replies go through ``alerts.outbox``; the notifier sends
them.

Opt-in parts (off: the bot answers as before): /watchlist with UNIVERSE_ENABLED (M8), and the Gemini
reading of free text with BOT_NL_LLM_FALLBACK and a GEMINI_API_KEY (M11; calls budgeted and recorded in
``llm_calls``; a trade read that way still needs the user's confirmation).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
import structlog

from app.core.lifecycle import Service
from app.core.resilience.rate_limiter import RedisBucketStore
from app.llm.budget import budget_from_settings
from app.llm.gemini import client_from_settings
from app.llm.nl_parse import fallback_enabled, parse_sentence
from app.notifier.messages import (
    NotificationCategory,
    NotificationKind,
    NotificationRequest,
    Severity,
    request_notification,
)
from app.notifier.telegram import BotInfo, TelegramClient, TelegramConflictError
from app.portfolio.bot import PortfolioCommands
from app.portfolio.prices import BinanceUsdtIdr
from app.portfolio.store import expire_pending
from app.repositories import llm as llm_repo
from app.repositories.telegram import delete_updates_before
from app.telegram.guard import ConflictState, PollerLock
from app.telegram.poller import INFRASTRUCTURE_ERRORS, UpdatePoller, UpdateRetryError
from app.telegram.router import BOT_COMMANDS, CommandRateLimiter
from app.telegram.status import status_snapshot

if TYPE_CHECKING:
    from app.core.config import BotSettings, LlmSettings, NotifierSettings, TelegramSettings, UniverseSettings
    from app.core.lifecycle import ServiceContext
    from app.llm.nl_parse import ParseResult
    from app.llm.schemas import LlmCallRecord
    from app.portfolio.bot import NlParse
    from app.universe.commands import WatchlistCommands

log = structlog.get_logger(__name__)

_LOOP = "update_poller"
LOCK_RETRY_S = 30.0
ERROR_RETRY_S = 5.0
UPDATE_RETRY_S = 2.0
CLEANUP_EVERY_S = 6 * 3600.0
# A conflict episode ends after this many retry intervals without a 409. Two stacks taking turns each poll
# for about one interval before the other retries, so they never look settled.
CONFLICT_SETTLE_RETRIES = 3


class BotService(Service):
    name = "bot"

    def __init__(
        self,
        telegram: TelegramSettings,
        settings: BotSettings,
        notifier: NotifierSettings,
        *,
        llm: LlmSettings | None = None,
        universe: UniverseSettings | None = None,
    ) -> None:
        """``llm`` (Gemini) is used only with BOT_NL_LLM_FALLBACK and a key; ``universe``: /watchlist is
        answered only when UNIVERSE_ENABLED. None: both off."""
        self._telegram = telegram
        self._settings = settings
        self._notifier = notifier
        self._llm = llm
        self._universe = universe
        self._rates: BinanceUsdtIdr | None = None
        self._nl_parse: NlParse | None = None
        self._watchlist: WatchlistCommands | None = None

    async def run(self, ctx: ServiceContext) -> None:
        runtime = ctx.settings.runtime
        ctx.watchdog.register(
            _LOOP, max(runtime.watchdog_max_silence_s, self._settings.poll_timeout_s + 60.0)
        )
        try:
            chat_id = self._telegram.chat_id
            if chat_id is None:
                log.error("bot paused: TELEGRAM_CHAT_ID is not set (see docs/DEPLOYMENT.md, Telegram)")
                await self._sleep(ctx, float("inf"))
                return
            timeout = httpx.Timeout(self._telegram.timeout_s, connect=10.0)
            async with httpx.AsyncClient(timeout=timeout) as http:
                client = TelegramClient(
                    http, self._telegram.bot_token.get_secret_value(), api_base=self._telegram.api_base
                )
                self._rates = BinanceUsdtIdr(http, self._settings.price_rest_base, clock=ctx.clock)
                self._nl_parse = self._nl_fallback(ctx, http)
                self._watchlist = self._watchlist_commands()
                await self._poll_forever(ctx, client, chat_id)
        finally:
            ctx.watchdog.unregister(_LOOP)

    async def _poll_forever(self, ctx: ServiceContext, client: TelegramClient, chat_id: int) -> None:
        settings = self._settings
        lock = PollerLock(
            ctx.redis,
            token=f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}",
            ttl_s=settings.poll_timeout_s + 70.0,
        )
        conflicts = ConflictState(
            ctx.redis, clock=ctx.clock, settle_s=CONFLICT_SETTLE_RETRIES * settings.conflict_retry_s
        )
        limiter = CommandRateLimiter(settings.max_commands_per_min, ctx.clock)
        poller: UpdatePoller | None = None
        last_cleanup = float("-inf")
        try:
            while not ctx.stopping.is_set():
                ctx.watchdog.beat(_LOOP)
                wait = ERROR_RETRY_S
                try:
                    if not await lock.hold():
                        log.warning("another bot process holds the poller lock; waiting")
                        wait = LOCK_RETRY_S
                    else:
                        if poller is None:
                            poller = self._make_poller(
                                ctx, client, await self._identify(client), chat_id, limiter
                            )
                        if ctx.clock.monotonic() - last_cleanup >= CLEANUP_EVERY_S:
                            await self._cleanup(ctx)
                            last_cleanup = ctx.clock.monotonic()
                        wait = await self._poll(ctx, client, poller, conflicts)
                except INFRASTRUCTURE_ERRORS as exc:
                    log.warning("bot loop failed; retrying", error=f"{type(exc).__name__}: {exc}"[:300])
                await self._sleep(ctx, wait)
        finally:
            with contextlib.suppress(Exception):
                await lock.release()

    async def _identify(self, client: TelegramClient) -> BotInfo:
        me = await client.get_me()
        try:
            await client.set_my_commands(BOT_COMMANDS)
        except Exception as exc:
            log.warning("command menu not set", error=f"{type(exc).__name__}: {exc}"[:300])
        log.info("bot ready", username=me.username, commands=[name for name, _ in BOT_COMMANDS])
        return me

    def _make_poller(
        self,
        ctx: ServiceContext,
        client: TelegramClient,
        me: BotInfo,
        chat_id: int,
        limiter: CommandRateLimiter,
    ) -> UpdatePoller:
        settings = self._settings

        async def status() -> dict[str, Any]:
            return await status_snapshot(
                sessions=ctx.session_factory, redis=ctx.redis, clock=ctx.clock, settings=self._notifier
            )

        return UpdatePoller(
            source=client,
            sessions=ctx.session_factory,
            publisher=ctx.publisher,
            clock=ctx.clock,
            bot_id=me.id,
            bot_username=me.username or None,
            chat_id=chat_id,
            allowed_users=settings.allowed_users(chat_id),
            limiter=limiter,
            status=status,
            poll_timeout_s=settings.poll_timeout_s,
            max_text_chars=settings.max_text_chars,
            reply_ttl_s=settings.reply_ttl_s,
            producer=ctx.service_name,
            beat=lambda: ctx.watchdog.beat(_LOOP),
            portfolio=PortfolioCommands(
                sessions=ctx.session_factory,
                clock=ctx.clock,
                rates=self._rates,
                samples_days=self._notifier.samples_days,
                watchlist=self._watchlist,
                nl_parse=self._nl_parse,
            ),
            buttons=client,
        )

    def _watchlist_commands(self) -> WatchlistCommands | None:
        if self._universe is None or not self._universe.enabled:
            return None
        from app.universe.commands import WatchlistCommands

        log.info("/watchlist active (UNIVERSE_ENABLED)")
        return WatchlistCommands()  # seed read from RUNTIME_WATCHLIST_FILE on first use

    def _nl_fallback(self, ctx: ServiceContext, http: httpx.AsyncClient) -> NlParse | None:
        """The Gemini reading of free text (M11), or None unless BOT_NL_LLM_FALLBACK and a key are set."""
        llm = self._llm
        if llm is None or not fallback_enabled(self._settings, llm):
            return None
        client = client_from_settings(http, llm, clock=ctx.clock)
        if client is None:
            return None

        async def count_today() -> int:
            async with ctx.session_factory() as session:
                return await llm_repo.count_today(session, now=ctx.clock.now())

        async def record(row: LlmCallRecord) -> None:
            async with ctx.session_factory() as session, session.begin():
                await llm_repo.insert_call(session, row)

        # One budget per process; every process shares the Redis minute bucket and the daily count.
        budget = budget_from_settings(
            llm, store=RedisBucketStore(ctx.redis), count_today=count_today, clock=ctx.clock
        )

        async def parse(text: str, known_assets: frozenset[str]) -> ParseResult:
            return await parse_sentence(client, budget, text, known_assets=known_assets, record=record)

        log.info("free-text llm fallback active (results still need confirmation)", model=llm.model)
        return parse

    async def _poll(
        self, ctx: ServiceContext, client: TelegramClient, poller: UpdatePoller, conflicts: ConflictState
    ) -> float:
        """One long poll. Returns how long to wait before the next one."""
        try:
            await poller.poll_once()
        except TelegramConflictError as exc:
            webhook = await _webhook_host(client)
            log.error("telegram refused polling (409)", detail=exc.description, webhook_host=webhook or None)
            if await conflicts.mark_blocked(exc.description):
                await self._alert(
                    ctx,
                    NotificationKind.BOT_POLLING_BLOCKED,
                    {
                        "detail": exc.description,
                        "webhook_host": webhook,
                        "retry_s": self._settings.conflict_retry_s,
                    },
                )
            return self._settings.conflict_retry_s
        except UpdateRetryError:
            return UPDATE_RETRY_S
        if await conflicts.mark_working():
            log.info("telegram polling works again", stable_s=conflicts.settle_s)
            await self._alert(ctx, NotificationKind.BOT_POLLING_RESUMED, {"stable_s": conflicts.settle_s})
        return 0.0

    async def _alert(self, ctx: ServiceContext, kind: NotificationKind, data: dict[str, Any]) -> None:
        severity = Severity.WARNING if kind is NotificationKind.BOT_POLLING_BLOCKED else Severity.INFO
        await request_notification(
            ctx.publisher,
            ctx.clock,
            producer=ctx.service_name,
            request=NotificationRequest(
                kind=kind, severity=severity, category=NotificationCategory.SYSTEM, data=data
            ),
        )

    async def _cleanup(self, ctx: ServiceContext) -> None:
        now = ctx.clock.now()
        cutoff = now - timedelta(days=self._settings.updates_retention_days)
        async with ctx.session_factory() as session, session.begin():
            removed = await delete_updates_before(session, cutoff)
            expired = await expire_pending(session, now=now)
        if removed or expired:
            log.info("bot cleanup", old_updates_removed=removed, pending_actions_expired=expired)

    async def _sleep(self, ctx: ServiceContext, seconds: float) -> None:
        """Wait (watchdog kept informed) until ``seconds`` passed or the service stops."""
        remaining = seconds
        while remaining > 0 and not ctx.stopping.is_set():
            step = min(remaining, ctx.settings.runtime.heartbeat_interval_s)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ctx.stopping.wait(), timeout=step)
            ctx.watchdog.beat(_LOOP)
            remaining -= step


async def _webhook_host(client: TelegramClient) -> str:
    """Host of a webhook set on this token (never the full URL, which may hold a secret path)."""
    try:
        url = await client.get_webhook_info()
    except Exception:
        return ""
    if not url:
        return ""
    return urlsplit(url).hostname or ""

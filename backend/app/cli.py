"""Operational commands: ``python -m app.cli <command>``.

healthcheck        exit 0 if the heartbeat file is fresh (used by the Docker healthcheck)
seed-watchlist     insert/update assets, markets and watchlist from config/watchlist.yaml
check-config       validate service configuration without starting anything
telegram-chats     list private chats that messaged the bot (to find TELEGRAM_CHAT_ID)
send-test-message  queue a test notification for the notifier to deliver
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

import httpx
import structlog

from app.core.bus import StreamPublisher
from app.core.clock import SystemClock
from app.core.config import (
    ConfigError,
    DatabaseSettings,
    RedisSettings,
    RuntimeSettings,
    TelegramSettings,
    ensure_strong_secrets,
    load_settings,
)
from app.core.db import create_engine, create_session_factory
from app.core.heartbeat import heartbeat_is_fresh
from app.core.logging import configure_logging
from app.core.redis import create_redis
from app.notifier.messages import NotificationKind, NotificationRequest, request_notification
from app.notifier.telegram import TelegramClient
from app.repositories.reference import seed_watchlist
from app.repositories.system import finish_job_run, start_job_run
from app.schemas.watchlist import load_watchlist

log = structlog.get_logger("app.cli")


def _healthcheck(path: Path, max_age_s: float) -> int:
    return 0 if heartbeat_is_fresh(path, max_age_s, time.time()) else 1


async def _seed(path: Path | None) -> int:
    runtime = load_settings(RuntimeSettings, service_name="seed")
    db = load_settings(DatabaseSettings)
    configure_logging(runtime.log_level, runtime.log_format, service="seed")
    spec = load_watchlist(path or runtime.watchlist_file)

    engine = create_engine(db, application_name="seed")
    sessions = create_session_factory(engine)
    try:
        async with sessions() as session, session.begin():
            job_id = await start_job_run(
                session,
                service="seed",
                job="seed_watchlist",
                details={"file": str(path or runtime.watchlist_file)},
            )
        try:
            async with sessions() as session, session.begin():
                result = await seed_watchlist(session, spec)
        except Exception as exc:
            async with sessions() as session, session.begin():
                await finish_job_run(session, job_id, succeeded=False, details={"error": repr(exc)})
            log.exception("watchlist seed failed")
            return 1
        async with sessions() as session, session.begin():
            await finish_job_run(
                session,
                job_id,
                succeeded=True,
                details={
                    "assets": result.assets,
                    "markets": result.markets,
                    "watchlist_added": result.watchlist_added,
                },
            )
        log.info(
            "watchlist seeded",
            assets=result.assets,
            markets=result.markets,
            watchlist_added=result.watchlist_added,
        )
        return 0
    finally:
        await engine.dispose()


async def _telegram_chats() -> int:
    """List private chats that recently messaged the bot, to find TELEGRAM_CHAT_ID during setup."""
    telegram = load_settings(TelegramSettings)
    async with httpx.AsyncClient(timeout=telegram.timeout_s) as http:
        client = TelegramClient(http, telegram.bot_token.get_secret_value(), api_base=telegram.api_base)
        bot = await client.get_me()
        chats = await client.recent_private_chats()
    print(f"bot: @{bot.username}")
    if not chats:
        print(f"no private chats found: open https://t.me/{bot.username}, press Start, then run this again")
        return 1
    for chat in chats:
        print(f"chat_id={chat.chat_id} username=@{chat.username or '-'} first_name={chat.first_name or '-'}")
    return 0


async def _send_test_message(note: str | None) -> int:
    runtime = load_settings(RuntimeSettings, service_name="cli")
    redis_settings = load_settings(RedisSettings)
    configure_logging(runtime.log_level, runtime.log_format, service="cli")
    redis = create_redis(redis_settings, client_name="cli")
    try:
        envelope = await request_notification(
            StreamPublisher(redis),
            SystemClock(),
            producer="cli",
            request=NotificationRequest(kind=NotificationKind.TEST, data={"note": note} if note else {}),
        )
    finally:
        await redis.aclose()
    print(f"test message queued: event_id={envelope.event_id}")
    return 0


def _check_config() -> int:
    runtime = load_settings(RuntimeSettings)
    db = load_settings(DatabaseSettings)
    redis = load_settings(RedisSettings)
    ensure_strong_secrets(runtime.app_env, {"DB_PASSWORD": db.password, "REDIS_PASSWORD": redis.password})
    print(f"configuration OK (APP_ENV={runtime.app_env}, DB={db.user}@{db.host}:{db.port}/{db.name})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    health = sub.add_parser("healthcheck", help="exit 0 if the heartbeat file is fresh")
    health.add_argument("--file", type=Path, default=Path(os.environ.get("HEARTBEAT_FILE", "/tmp/heartbeat")))  # noqa: S108
    health.add_argument("--max-age", type=float, default=float(os.environ.get("HEALTHCHECK_MAX_AGE_S", "60")))

    seed = sub.add_parser("seed-watchlist", help="seed reference data from the watchlist file")
    seed.add_argument("--file", type=Path, default=None)

    sub.add_parser("check-config", help="validate configuration")
    sub.add_parser("telegram-chats", help="list private chats that messaged the bot (find TELEGRAM_CHAT_ID)")
    test = sub.add_parser("send-test-message", help="queue a test notification on the outbox")
    test.add_argument("--note", default=None)

    args = parser.parse_args(argv)
    try:
        if args.command == "healthcheck":
            return _healthcheck(args.file, args.max_age)
        if args.command == "seed-watchlist":
            return asyncio.run(_seed(args.file))
        if args.command == "telegram-chats":
            return asyncio.run(_telegram_chats())
        if args.command == "send-test-message":
            return asyncio.run(_send_test_message(args.note))
        return _check_config()
    except ConfigError as exc:
        print(f"invalid configuration: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

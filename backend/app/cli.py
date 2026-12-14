"""Operational commands: ``python -m app.cli <command>``.

healthcheck        exit 0 if the heartbeat file is fresh (used by the Docker healthcheck)
seed-watchlist     insert/update assets, markets and watchlist from config/watchlist.yaml
check-config       validate service configuration without starting anything
telegram-chats     list private chats that messaged the bot (to find TELEGRAM_CHAT_ID)
send-test-message  queue a test notification for the notifier to deliver
backup-status      newest run of every backup job (exit 1 when a job failed or no daily backup exists)
send-backup-copy   send the newest encrypted backup copy to the private chat now
signals-backtest   test the BELI/JUAL signal rule on 12 months of stored 4h candles (docs/SIGNALS.md)
signals-report     the signal rule's paper trading: latest decisions, signal starts, paper trades
paper-create       create a 30-day paper trading run with virtual money (docs/paper-trading)
paper-select       choose the 5 assets from market data at T0 and keep every raw response
paper-freeze       freeze configuration and code (hashes); the paper service starts it at T0
paper-status       state of the latest run, its accounts and decisions
paper-check        replay checks: accounting, decisions, look-ahead, data, coverage
paper-report       PAPER_TRADING_30_DAY_FINAL_REPORT.md from the database
paper-backtest     the frozen strategy on stored candles (labelled BACKTEST)
paper-accept-code  documented change of the frozen code (reason and approver)
paper-abort        stop a run; its records are kept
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
from app.core.timefmt import format_wib
from app.notifier.backup import WATCHED_JOBS, load_backup_runs
from app.notifier.messages import NotificationKind, NotificationRequest, request_notification
from app.notifier.offsite import DatabaseJobRecorder, OffsiteSender
from app.notifier.telegram import TelegramClient
from app.paper import commands as paper
from app.paper.runs import RunError
from app.repositories.reference import seed_watchlist
from app.repositories.system import finish_job_run, start_job_run
from app.research.commands import parse_day, signals_backtest, signals_report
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


async def _backup_status() -> int:
    db = load_settings(DatabaseSettings)
    engine = create_engine(db, application_name="cli")
    try:
        async with create_session_factory(engine)() as session:
            runs = await load_backup_runs(session)
    finally:
        await engine.dispose()
    last = runs.last_daily_success
    print(f"last successful daily backup: {format_wib(last.finished_at) if last else 'never'}")
    for job in WATCHED_JOBS:
        run = runs.latest.get(job)
        if run is None:
            print(f"{job:20} -")
            continue
        detail = run.details.get("file") or run.details.get("error") or ""
        print(f"{job:20} {run.status:9} {format_wib(run.finished_at)}  {str(detail)[:120]}")
    healthy = last is not None and all(run.status == "succeeded" for run in runs.latest.values())
    return 0 if healthy else 1


async def _send_backup_copy(directory: Path) -> int:
    runtime = load_settings(RuntimeSettings, service_name="cli")
    telegram = load_settings(TelegramSettings)
    db = load_settings(DatabaseSettings)
    redis_settings = load_settings(RedisSettings)
    if telegram.chat_id is None:
        print("TELEGRAM_CHAT_ID is not set", file=sys.stderr)
        return 2
    configure_logging(runtime.log_level, runtime.log_format, service="cli")
    engine = create_engine(db, application_name="cli")
    redis = create_redis(redis_settings, client_name="cli")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0)) as http:
            client = TelegramClient(http, telegram.bot_token.get_secret_value(), api_base=telegram.api_base)
            sender = OffsiteSender(
                directory=directory,
                sender=client,
                chat_id=telegram.chat_id,
                redis=redis,
                recorder=DatabaseJobRecorder(create_session_factory(engine), service="cli"),
                clock=SystemClock(),
                interval_s=0,
            )
            sent = await sender.check_once(force=True)
    finally:
        await redis.aclose()
        await engine.dispose()
    print(f"sent {sent.name}" if sent else f"no encrypted copy in {directory}")
    return 0 if sent else 1


def _check_config() -> int:
    runtime = load_settings(RuntimeSettings)
    db = load_settings(DatabaseSettings)
    redis = load_settings(RedisSettings)
    ensure_strong_secrets(runtime.app_env, {"DB_PASSWORD": db.password, "REDIS_PASSWORD": redis.password})
    print(f"configuration OK (APP_ENV={runtime.app_env}, DB={db.user}@{db.host}:{db.port}/{db.name})")
    return 0


async def _paper(args: argparse.Namespace) -> int:
    code = getattr(args, "code", None)
    match args.command:
        case "paper-create":
            return await paper.paper_create(t0=args.t0, code=code, days=args.days)
        case "paper-select":
            return await paper.paper_select(code=code)
        case "paper-freeze":
            return await paper.paper_freeze(code=code)
        case "paper-status":
            return await paper.paper_status(code=code)
        case "paper-check":
            return await paper.paper_check(code=code)
        case "paper-report":
            return await paper.paper_report(code=code, out=args.out)
        case "paper-backtest":
            return await paper.paper_backtest(
                start=args.start, end=args.end, currency=args.currency, out=args.out
            )
        case "paper-accept-code":
            return await paper.paper_accept_code(code=code, reason=args.reason, approved_by=args.approved_by)
        case "paper-abort":
            return await paper.paper_abort(code=code, reason=args.reason)
    raise RunError(f"unknown command {args.command}")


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
    sub.add_parser("backup-status", help="newest run of every backup job")
    copy = sub.add_parser(
        "send-backup-copy", help="send the newest encrypted backup copy to the private chat"
    )
    copy.add_argument(
        "--dir", type=Path, default=Path(os.environ.get("NOTIFY_BACKUP_OFFSITE_DIR") or "/backups-offsite")
    )
    backtest = sub.add_parser(
        "signals-backtest", help="test the signal rule on stored 4h candles (default: last 12 full months)"
    )
    backtest.add_argument("--start", type=parse_day, default=None, help="first day, YYYY-MM-DD (UTC)")
    backtest.add_argument("--split", type=parse_day, default=None, help="first out-of-sample day")
    backtest.add_argument("--end", type=parse_day, default=None, help="day after the last day")
    backtest.add_argument("--save", action="store_true", help="store the results in signal_stats")
    backtest.add_argument("--detail", action="store_true", help="event study per asset as well")
    backtest.add_argument("--allow-gaps", action="store_true", help="run even when candles are missing")
    report = sub.add_parser("signals-report", help="paper trading of the signal rule")
    report.add_argument("--days", type=int, default=14)
    create = sub.add_parser("paper-create", help="create a 30-day paper trading run (virtual money)")
    create.add_argument("--t0", required=True, help="start, a 4h close in UTC, e.g. 2026-12-19T00:00:00Z")
    create.add_argument("--code", default=None, help="run name (default ptv-YYYYMMDD)")
    create.add_argument("--days", type=int, default=30)
    for name, text in (
        ("paper-select", "choose the 5 assets from market data"),
        ("paper-freeze", "freeze configuration and code"),
        ("paper-status", "state of the run"),
        ("paper-check", "replay checks"),
    ):
        sub.add_parser(name, help=text).add_argument("--code", default=None)
    final = sub.add_parser("paper-report", help="final report from the database")
    final.add_argument("--code", default=None)
    final.add_argument("--out", type=Path, default=None)
    paper_bt = sub.add_parser("paper-backtest", help="the frozen strategy on stored candles (BACKTEST)")
    paper_bt.add_argument("--start", type=parse_day, required=True, help="first day, YYYY-MM-DD (UTC)")
    paper_bt.add_argument("--end", type=parse_day, required=True, help="day after the last day")
    paper_bt.add_argument("--currency", choices=("IDR", "USDT"), default="IDR")
    paper_bt.add_argument("--out", type=Path, default=None)
    accept = sub.add_parser("paper-accept-code", help="documented change of the frozen code")
    accept.add_argument("--code", default=None)
    accept.add_argument("--reason", required=True)
    accept.add_argument("--approved-by", required=True)
    abort = sub.add_parser("paper-abort", help="stop a run; records are kept")
    abort.add_argument("--code", default=None)
    abort.add_argument("--reason", required=True)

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
        if args.command == "backup-status":
            return asyncio.run(_backup_status())
        if args.command == "send-backup-copy":
            return asyncio.run(_send_backup_copy(args.dir))
        if args.command == "signals-backtest":
            return asyncio.run(
                signals_backtest(
                    start=args.start,
                    split=args.split,
                    end=args.end,
                    save=args.save,
                    detail=args.detail,
                    allow_gaps=args.allow_gaps,
                )
            )
        if args.command == "signals-report":
            return asyncio.run(signals_report(days=args.days))
        if args.command.startswith("paper-"):
            return asyncio.run(_paper(args))
        return _check_config()
    except ConfigError as exc:
        print(f"invalid configuration: {exc}", file=sys.stderr)
        return 2
    except RunError as exc:
        print(f"not done: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

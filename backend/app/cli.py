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
research           M6 validation: backfill, event-study, walk-forward, report, repro-phase2, outcomes, weekly
paper-create       create a 30-day paper trading run with virtual money (docs/paper-trading)
paper-select       choose the 5 assets from market data at T0 and keep every raw response
paper-freeze       freeze configuration and code (hashes); the paper service starts it at T0
paper-status       state of the latest run, its accounts and decisions
paper-check        replay checks: accounting, decisions, look-ahead, data, coverage
paper-observe      S7 risk snapshot or alert quality of one WIB day (06:45 WIB), stored once
paper-report       PAPER_TRADING_30_DAY_FINAL_REPORT.md from the database (--labels CSV measures gate Q4)
paper-backtest     the frozen strategy on stored candles (labelled BACKTEST)
paper-accept-code  documented change of the frozen code (reason and approver)
paper-abort        stop a run; its records are kept
news-label-export  sample of stored news titles to label for Q4 (CSV to stdout or --out, rule labels hidden)
news-label-score   rule impact accuracy against the labels (- reads stdin; Q4: at least 70 %; --compare-llm)
fng-backfill       store the Fear & Greed history since 2018-02-01 (alternative.me)
news-poll-once     poll the news sources now and store new items (--source CODE for one)
llm-usage          Gemini calls per UTC day, purpose and status, and today's budget (llm_calls)
notify-replay      replay stored alerts and notifications through the orchestrator (per WIB day)
notify-samples     newest stored shadow texts of one notification kind (--kind)
ta-scan            TA engine rows of the stored candles of the last days (--store to insert)
ta-bench           time one 4h-boundary TA pass (target under 5 s)
risk-evaluate      evaluate the open positions now (stores and sends nothing)
risk-replay        hourly risk evaluations over stored candles: alerts per day and samples
risk-precision     share of HIGH/CRITICAL alerts that fell another ATR within 4 h
universe-discover  one discovery run (--apply: store the snapshot, update the watchlist)
opportunity-replay TA rows of the last days through the opportunity scanner (--store to record)
trade-order        one Indodax order through the limits: simulated unless --live (docs/TRADING.md)
trade-status       order module: mode, halt, positions and last orders (local, no key needed)
trade-reconcile    settle or cancel real orders an earlier run left open
trade-halt         emergency stop: no new orders until trade-resume
trade-resume       lift the emergency stop
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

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
from app.core.timefmt import WIB, format_wib
from app.intel import commands as intel
from app.notifier.backup import WATCHED_JOBS, load_backup_runs
from app.notifier.messages import NotificationKind, NotificationRequest, request_notification
from app.notifier.offsite import DatabaseJobRecorder, OffsiteSender
from app.notifier.telegram import TelegramClient
from app.orchestrator import commands as orchestrator
from app.paper import commands as paper
from app.paper.runs import RunError
from app.repositories.reference import seed_watchlist
from app.repositories.system import finish_job_run, start_job_run
from app.research.commands import (
    parse_day,
    parse_symbols,
    parse_timeframes,
    research_backfill,
    research_event_study,
    research_outcomes,
    research_report,
    research_repro_phase2,
    research_walk_forward,
    research_weekly,
    signals_backtest,
    signals_report,
)
from app.risk import commands as risk
from app.schemas.watchlist import load_watchlist
from app.ta import commands as ta
from app.trading import commands as trading
from app.universe import commands as universe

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
        case "paper-observe":
            return await paper.paper_observe(code=code, kind=args.kind, date=args.date)
        case "paper-report":
            return await paper.paper_report(code=code, out=args.out, labels=args.labels)
        case "paper-backtest":
            return await paper.paper_backtest(
                start=args.start, end=args.end, currency=args.currency, out=args.out
            )
        case "paper-accept-code":
            return await paper.paper_accept_code(code=code, reason=args.reason, approved_by=args.approved_by)
        case "paper-abort":
            return await paper.paper_abort(code=code, reason=args.reason)
    raise RunError(f"unknown command {args.command}")


async def _research(args: argparse.Namespace) -> int:
    command = args.research_command
    if command in ("backfill", "event-study", "walk-forward"):
        scope: dict[str, Any] = {"start": args.start, "end": args.end}
        if args.symbols:
            scope["symbols"] = args.symbols
        if args.timeframes:
            scope["timeframes"] = args.timeframes
        if command == "backfill":
            return await research_backfill(store=args.store, **scope)
        if command == "event-study":
            return await research_event_study(split=args.split, overlap=args.overlap, **scope)
        return await research_walk_forward(overlap=args.overlap, **scope)
    if command == "report":
        return await research_report(run_id=args.run_id)
    if command == "repro-phase2":
        return await research_repro_phase2()
    if command == "outcomes":
        return await research_outcomes()
    return await research_weekly()


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1: {value}")
    return number


def _positive_float(value: str) -> float:
    number = float(value)
    if not (math.isfinite(number) and number > 0):
        raise argparse.ArgumentTypeError(f"must be a number above 0: {value}")
    return number


def _positive_decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("expected a number") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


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
    research_parser = sub.add_parser(
        "research", help="M6 validation: history, event study, walk-forward, outcomes"
    )
    research_sub = research_parser.add_subparsers(dest="research_command", required=True)
    for name, text in (
        ("backfill", "download and verify the monthly data.binance.vision files into the cache"),
        ("event-study", "in-sample and out-of-sample event study, stored in signal_stats"),
        ("walk-forward", "rolling walk-forward folds, stored in signal_stats"),
    ):
        step = research_sub.add_parser(name, help=text)
        step.add_argument("--symbols", type=parse_symbols, default=None, help="e.g. BTCUSDT,ETHUSDT")
        step.add_argument("--timeframes", type=parse_timeframes, default=None, help="e.g. 15m,1h,4h")
        step.add_argument("--start", type=parse_day, default=None, help="first day, YYYY-MM-DD (UTC)")
        step.add_argument("--end", type=parse_day, default=None, help="day after the last day")
        if name == "backfill":
            step.add_argument(
                "--store", action="store_true", help="also store bulk candles (refused during a paper run)"
            )
        else:
            step.add_argument(
                "--overlap", action="store_true", help="count every signal (default: non-overlapping)"
            )
        if name == "event-study":
            step.add_argument("--split", type=parse_day, default=None, help="first out-of-sample day")
    research_sub.add_parser("report", help="report of one stored run").add_argument(
        "--run-id", type=uuid.UUID, required=True
    )
    for name, text in (
        ("repro-phase2", "reproduce the phase 2 harness numbers (exit 0: exact match)"),
        ("outcomes", "fill the due live outcomes of ta_signals rows now"),
        ("weekly", "backfill, event study, walk-forward and outcomes (weekly cron)"),
    ):
        research_sub.add_parser(name, help=text)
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
    observe = sub.add_parser("paper-observe", help="S7 risk snapshot or alert quality of one WIB day")
    observe.add_argument("--code", default=None)
    observe.add_argument("--kind", choices=("risk", "alert_quality"), required=True)
    observe.add_argument("--date", type=parse_day, default=None, help="WIB date, YYYY-MM-DD (default today)")
    final = sub.add_parser("paper-report", help="final report from the database")
    final.add_argument("--code", default=None)
    final.add_argument("--out", type=Path, default=None)
    final.add_argument(
        "--labels", type=Path, default=None, help="filled news-label-export CSV for gate Q4 (-: stdin)"
    )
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
    label_export = sub.add_parser("news-label-export", help="sample of stored news titles to label (Q4)")
    label_export.add_argument("--since", type=parse_day, required=True, help="first day, YYYY-MM-DD (UTC)")
    label_export.add_argument("--n", type=int, default=100)
    label_export.add_argument("--out", type=Path, default=intel.STDIO, help="CSV file (default -: stdout)")
    label_score = sub.add_parser("news-label-score", help="rule impact accuracy against your labels (Q4)")
    label_score.add_argument("file", type=Path, help="filled CSV (-: stdin)")
    label_score.add_argument("--json", type=Path, default=None, dest="json_out")
    label_score.add_argument(
        "--compare-llm", action="store_true", dest="compare_llm", help="also score the rules+LLM impacts"
    )
    sub.add_parser("fng-backfill", help="store the whole Fear & Greed history (alternative.me)")
    poll = sub.add_parser("news-poll-once", help="poll the news sources now and store new items")
    poll.add_argument("--source", default=None, help="only this source code")
    usage = sub.add_parser("llm-usage", help="Gemini calls per day and today's budget")
    usage.add_argument("--days", type=_positive_int, default=7, help="UTC days, today included")
    replay = sub.add_parser(
        "notify-replay", help="replay stored alerts and notifications through the orchestrator"
    )
    replay.add_argument(
        "--from", dest="start", type=parse_day, default=None, help="first WIB day, YYYY-MM-DD"
    )
    replay.add_argument("--to", dest="end", type=parse_day, default=None, help="last WIB day (default today)")
    replay.add_argument(
        "--days",
        type=_positive_int,
        default=orchestrator.REPLAY_DAYS,
        help="WIB days up to --to without --from",
    )
    replay.add_argument("--holdings", default=None, help="held assets, comma list, e.g. BTC,ETH")
    replay.add_argument("--json", dest="as_json", action="store_true", help="JSON instead of the table")
    samples = sub.add_parser("notify-samples", help="stored shadow texts of one notification kind")
    samples.add_argument("--kind", required=True, help="notification kind, e.g. risk_level_changed")
    samples.add_argument("--days", type=_positive_int, default=None, help="default NOTIFY_SAMPLES_DAYS")
    samples.add_argument("--limit", type=_positive_int, default=10)
    scan = sub.add_parser("ta-scan", help="TA engine rows of the stored candles of the last days (shadow)")
    scan.add_argument("--days", type=_positive_float, default=1.0)
    scan.add_argument(
        "--asset", action="append", default=[], help="repeatable; default: every watched market"
    )
    scan.add_argument("--store", action="store_true", help="insert new rows (ON CONFLICT DO NOTHING)")
    bench = sub.add_parser("ta-bench", help="time one 4h-boundary TA pass over the watched markets")
    bench.add_argument("--passes", type=_positive_int, default=5)
    bench.add_argument(
        "--asset", action="append", default=[], help="repeatable; default: every watched market"
    )
    evaluate = sub.add_parser(
        "risk-evaluate", help="evaluate the open positions now (prints; stores nothing)"
    )
    evaluate.add_argument("--portfolio", default="utama")
    risk_replay = sub.add_parser(
        "risk-replay", help="replay hourly risk evaluations over stored candles (counts per day)"
    )
    risk_replay.add_argument("--days", type=_positive_float, default=30.0)
    risk_replay.add_argument(
        "--asset", action="append", default=[], help="repeatable; default: every watched market"
    )
    precision = sub.add_parser("risk-precision", help="HIGH/CRITICAL alerts that fell another ATR within 4 h")
    precision.add_argument("--days", type=_positive_float, default=7.0)
    discover = sub.add_parser("universe-discover", help="one universe discovery run (dry run unless --apply)")
    discover.add_argument(
        "--apply", action="store_true", help="store the snapshot and apply the watchlist plan"
    )
    opportunity = sub.add_parser(
        "opportunity-replay", help="stored TA rows of the last days through the scanner"
    )
    opportunity.add_argument("--days", type=_positive_float, default=7.0)
    opportunity.add_argument(
        "--asset", action="append", default=[], help="repeatable; default: every watched market"
    )
    opportunity.add_argument(
        "--store", action="store_true", help="record opportunities (current IDR price, no report)"
    )

    order = sub.add_parser(
        "trade-order", help="one Indodax order through the limits (simulated unless --live)"
    )
    order.add_argument("side", choices=("buy", "sell"))
    order.add_argument("asset", help="for example BTC")
    order.add_argument(
        "--idr", type=_positive_decimal, default=None, help="buy: rupiah to spend, fee included"
    )
    order.add_argument(
        "--quantity", type=_positive_decimal, default=None, help="sell: default the whole position"
    )
    order.add_argument("--live", action="store_true", help="REAL money; also needs TRADING_MODE=live")
    sub.add_parser("trade-status", help="order module: mode, halt, positions, last orders")
    sub.add_parser("trade-reconcile", help="settle or cancel real orders an earlier run left open")
    sub.add_parser("trade-halt", help="emergency stop: no new orders")
    sub.add_parser("trade-resume", help="lift the emergency stop")

    args = parser.parse_args(argv)
    if args.command == "trade-order":
        if args.side == "buy" and (args.idr is None or args.quantity is not None):
            order.error("buy needs --idr and takes no --quantity")
        if args.side == "sell" and args.idr is not None:
            order.error("sell takes --quantity, not --idr")
    if args.command == "notify-replay" and args.start is not None:
        last = args.end or SystemClock().now().astimezone(WIB).date()
        if args.start > last:
            replay.error("--from is after --to (default --to: today in WIB)")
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
        if args.command == "research":
            return asyncio.run(_research(args))
        if args.command.startswith("paper-"):
            return asyncio.run(_paper(args))
        if args.command == "news-label-export":
            return asyncio.run(intel.news_label_export(since=args.since, n=args.n, out=args.out))
        if args.command == "news-label-score":
            return asyncio.run(
                intel.news_label_score(file=args.file, json_out=args.json_out, compare_llm=args.compare_llm)
            )
        if args.command == "fng-backfill":
            return asyncio.run(intel.fng_backfill())
        if args.command == "news-poll-once":
            return asyncio.run(intel.news_poll_once(source=args.source))
        if args.command == "llm-usage":
            return asyncio.run(intel.llm_usage(days=args.days))
        if args.command == "notify-replay":
            return asyncio.run(
                orchestrator.notify_replay(
                    days=args.days,
                    start=args.start,
                    end=args.end,
                    holdings=args.holdings,
                    as_json=args.as_json,
                )
            )
        if args.command == "notify-samples":
            return asyncio.run(orchestrator.notify_samples(kind=args.kind, n=args.limit, days=args.days))
        if args.command == "ta-scan":
            return asyncio.run(ta.ta_scan(days=args.days, assets=args.asset, store=args.store))
        if args.command == "ta-bench":
            return asyncio.run(ta.ta_bench(passes=args.passes, assets=args.asset))
        if args.command == "risk-evaluate":
            return asyncio.run(risk.risk_evaluate(portfolio=args.portfolio))
        if args.command == "risk-replay":
            return asyncio.run(risk.risk_replay(days=args.days, assets=args.asset))
        if args.command == "risk-precision":
            return asyncio.run(risk.risk_precision(days=args.days))
        if args.command == "universe-discover":
            return asyncio.run(universe.universe_discover(apply=args.apply))
        if args.command == "opportunity-replay":
            return asyncio.run(
                universe.opportunity_replay(days=args.days, assets=args.asset, store_rows=args.store)
            )
        if args.command == "trade-order":
            return asyncio.run(
                trading.trade_order(
                    side=args.side, asset=args.asset, idr=args.idr, quantity=args.quantity, live=args.live
                )
            )
        if args.command == "trade-status":
            return asyncio.run(trading.trade_status())
        if args.command == "trade-reconcile":
            return asyncio.run(trading.trade_reconcile())
        if args.command in ("trade-halt", "trade-resume"):
            return asyncio.run(trading.trade_halt(resume=args.command == "trade-resume"))
        return _check_config()
    except ConfigError as exc:
        print(f"invalid configuration: {exc}", file=sys.stderr)
        return 2
    except RunError as exc:
        print(f"not done: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

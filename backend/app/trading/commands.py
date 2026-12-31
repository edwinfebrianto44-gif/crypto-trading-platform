"""``python -m app.cli trade-*``: status, one order, reconcile, halt and resume (docs/TRADING.md)."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal

import httpx

from app.connectors.indodax.trade import IndodaxTradeClient, TradeApiError
from app.core.clock import SystemClock
from app.core.config import ConfigError, TradingSettings, load_settings
from app.core.resilience.backoff import TransientError
from app.trading.executor import Executor, Halt, Mode, TradeRefused
from app.trading.journal import DONE, REJECTED, Journal, OrderRow


@asynccontextmanager
async def _executor(settings: TradingSettings, mode: Mode) -> AsyncIterator[Executor]:
    if mode == "live" and (settings.api_key is None or settings.api_secret is None):
        raise ConfigError("INDODAX_API_KEY and INDODAX_API_SECRET are required for live trading")
    clock = SystemClock()
    journal = Journal(settings.state_dir / "orders.sqlite3")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as http:
            client = IndodaxTradeClient(
                http, clock=clock, api_key=settings.api_key, api_secret=settings.api_secret
            )
            yield Executor(client, journal, Halt(settings.state_dir), settings, clock, mode)
    finally:
        journal.close()


def _describe(row: OrderRow) -> str:
    text = f"{row.client_id} {row.mode} {row.side} {row.symbol} {row.state}"
    text += f" filled {row.filled:f}/{row.quantity:f} value IDR {row.quote_idr:.0f} fee IDR {row.fee_idr:.0f}"
    return f"{text} ({row.note})" if row.note else text


async def trade_order(
    *, side: str, asset: str, idr: Decimal | None, quantity: Decimal | None, live: bool
) -> int:
    settings = load_settings(TradingSettings)
    mode: Mode = "live" if live else "dry_run"
    try:
        async with _executor(settings, mode) as executor:
            if side == "buy":
                row = await executor.buy(asset, idr or Decimal(0))
            else:
                row = await executor.sell(asset, quantity)
    except (TradeRefused, TradeApiError, TransientError, OSError, sqlite3.Error) as exc:
        print(f"order not completed: {exc}", file=sys.stderr)
        return 1
    print(_describe(row))
    if row.state == REJECTED:
        return 1
    if row.state != DONE:
        print("the outcome is not final: run trade-reconcile before anything else", file=sys.stderr)
        return 3
    return 0


async def trade_status() -> int:
    """Local state only: contacts nobody and needs no key."""
    settings = load_settings(TradingSettings)
    halted = Halt(settings.state_dir).active()
    print(f"mode {settings.mode}; halted {'yes' if halted else 'no'}")
    print(f"live locked until {settings.live_not_before.isoformat()}")
    try:
        journal = Journal(settings.state_dir / "orders.sqlite3")
    except (OSError, sqlite3.Error) as exc:
        print(f"journal not readable: {exc}", file=sys.stderr)
        return 1
    try:
        for mode in ("dry_run", "live"):
            book = journal.book(mode, SystemClock().now())
            print(
                f"{mode}: buys today {book.buys_today}, realised today IDR {book.realized_today_idr:.0f}, "
                f"unresolved {len(book.unresolved)}"
            )
            for symbol, position in book.positions.items():
                print(f"  {symbol} {position.quantity:f} cost IDR {position.cost_idr:.0f}")
            for row in journal.rows(mode)[-5:]:
                print(f"  {_describe(row)}")
    finally:
        journal.close()
    return 0


async def trade_reconcile() -> int:
    settings = load_settings(TradingSettings)
    try:
        async with _executor(settings, "live") as executor:
            rows = await executor.reconcile()
    except (TradeApiError, TransientError, OSError, sqlite3.Error) as exc:
        print(f"not reconciled: {exc}", file=sys.stderr)
        return 1
    for row in rows:
        print(_describe(row))
    return 0 if all(r.state in (DONE, REJECTED) for r in rows) else 3


async def trade_halt(*, resume: bool) -> int:
    halt = Halt(load_settings(TradingSettings).state_dir)
    try:
        if resume:
            halt.clear()
        else:
            halt.set()
    except OSError as exc:
        print(f"could not change the halt state: {exc}", file=sys.stderr)
        return 1
    print("trading resumed" if resume else "trading halted: no new orders; run trade-reconcile for open ones")
    return 0

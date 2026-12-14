"""Command-line steps of the paper trading run (python -m app.cli paper-...). Virtual money only."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from app.core.config import DatabaseSettings, PaperSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.paper import store
from app.paper.config import RunConfig
from app.paper.runs import RunError, abort_run, accept_code, create_run, freeze_run, parse_t0, store_selection
from app.paper.universe import SelectionConfig, SelectionError, select_assets

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models import PaperRun


def _now() -> datetime:
    return datetime.now(UTC)


async def _with_sessions(work: Any) -> int:
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        result: int = await work(create_session_factory(engine))
        return result
    finally:
        await engine.dispose()


async def _run(session: AsyncSession, code: str | None) -> PaperRun:
    run = await (store.run_by_code(session, code) if code else store.latest_run(session))
    if run is None:
        raise RunError("no paper trading run yet: create one with paper-create")
    return run


async def paper_create(*, t0: str, code: str | None, days: int) -> int:
    start = parse_t0(t0)

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session, session.begin():
            run = await create_run(
                session, code=code or f"ptv-{start:%Y%m%d}", t0=start, now=_now(), config=RunConfig(days=days)
            )
        print(f"created run {run.code}: T0 {run.t0.isoformat()}, end {run.t_end.isoformat()}, status draft")
        print("next: python -m app.cli paper-select, then paper-freeze")
        return 0

    return await _with_sessions(work)


async def paper_select(*, code: str | None) -> int:
    settings = load_settings(PaperSettings)

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            run = await _run(session, code)
            t0 = run.t0
        key = settings.coingecko_api_key.get_secret_value() if settings.coingecko_api_key else None
        config = SelectionConfig(
            coingecko_base=settings.coingecko_base,
            coingecko_api_key=key,
            coingecko_pause_s=settings.coingecko_pause_s,
            binance_base=settings.binance_base,
            indodax_base=settings.indodax_base,
        )
        print("selecting assets (CoinGecko calls are paced; this takes a few minutes)...")
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as http:
            try:
                # History is measured back from T0, the start of the test (BLUEPRINT §4).
                selection = await select_assets(http, config, now=t0)
            except SelectionError as exc:
                print(f"selection failed, nothing stored: {exc}")
                return 1
        async with sessions() as session, session.begin():
            run = await _run(session, code)
            await store_selection(session, run, selection, now=_now())
        for candidate in selection.candidates:
            volume = (
                "-" if candidate.binance_volume_usd is None else f"{candidate.binance_volume_usd / 1e6:,.0f}"
            )
            print(
                f"{candidate.market_cap_rank:>3} {candidate.symbol:<8} "
                f"mcap ${candidate.market_cap_usd / 1e9:,.1f}bn "
                f"vol ${volume}m  {candidate.status}"
            )
        print(f"selected: {', '.join(selection.selected)}; {len(selection.sources)} raw responses stored")
        return 0

    return await _with_sessions(work)


async def paper_freeze(*, code: str | None) -> int:
    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session, session.begin():
            run = await _run(session, code)
            hashes = await freeze_run(session, run, now=_now())
            assets, t0 = list(run.assets or []), run.t0
        print(f"frozen: assets {', '.join(assets)}; T0 {t0.isoformat()}")
        print(f"config sha256 {hashes['config_sha256']}")
        print(f"code sha256   {hashes['code_sha256']}")
        return 0

    return await _with_sessions(work)


async def paper_status(*, code: str | None) -> int:
    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            run = await _run(session, code)
            accounts = await store.accounts(session, run.id)
            decisions = await store.decisions(session, run.id)
            print(
                f"run {run.code} ({run.kind}): {run.status}; "
                f"T0 {run.t0.isoformat()} to {run.t_end.isoformat()}"
            )
            print(f"assets: {', '.join(run.assets or []) or '-'}; capital Rp{run.capital_idr}")
            print(f"config sha256 {run.config_sha256 or '-'}; code sha256 {run.code_sha256 or '-'}")
            counts: dict[str, int] = {}
            for decision in decisions:
                counts[decision.action] = counts.get(decision.action, 0) + 1
            print(f"decisions: {counts or 'none'}")
            for account in accounts:
                rows = await store.equity(session, account.id)
                last = rows[-1] if rows else None
                value = (
                    "no mark yet"
                    if last is None
                    else (
                        f"{last.ts.isoformat()}: market Rp{last.market_value_idr}, "
                        f"liquidation Rp{last.liquidation_value_idr}"
                    )
                )
                print(f"  {account.code:<8} {value}")
        return 0

    return await _with_sessions(work)


async def paper_check(*, code: str | None) -> int:
    from app.paper.verify import daily_check

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            run = await _run(session, code)
            result = await daily_check(session, run.id, now=_now())
        print(json.dumps(result.as_json(), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1

    return await _with_sessions(work)


async def paper_report(*, code: str | None, out: Path | None) -> int:
    from app.paper.report import final_report_markdown
    from app.paper.verify import daily_check

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            run = await _run(session, code)
            checks = (await daily_check(session, run.id, now=_now())).as_json()
            text = await final_report_markdown(session, run.id, now=_now(), checks=checks)
        if out is None:
            print(text)
        else:
            await asyncio.to_thread(out.write_text, text, encoding="utf-8")
            print(f"written {out}")
        return 0

    return await _with_sessions(work)


async def paper_backtest(*, start: date, end: date, currency: str, out: Path | None) -> int:
    from app.paper.backtest import BacktestDataError, report_markdown, run_backtest
    from app.paper.config import BENCHMARK_ASSETS

    first = datetime(start.year, start.month, start.day, tzinfo=UTC)
    last = datetime(end.year, end.month, end.day, tzinfo=UTC)
    config = RunConfig(assets=BENCHMARK_ASSETS)

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            try:
                result = await run_backtest(
                    session,
                    assets=config.assets,
                    start=first,
                    end=last,
                    config=config,
                    currency=currency,
                    # Progress and problems go to stderr: "paper-backtest > file.md" holds the report only.
                    progress=lambda moment: (
                        print(f"  {moment:%Y-%m-%d}", file=sys.stderr)
                        if moment.day == 1 and moment.hour == 0
                        else None
                    ),
                )
            except BacktestDataError as exc:
                print("data problems, nothing computed:", file=sys.stderr)
                for problem in exc.problems:
                    print(f"  {problem}", file=sys.stderr)
                return 1
        text = report_markdown(result)
        if out is None:
            print(text)
        else:
            await asyncio.to_thread(out.write_text, text, encoding="utf-8")
            print(f"written {out}")
        return 0

    return await _with_sessions(work)


async def paper_accept_code(*, code: str | None, reason: str, approved_by: str) -> int:
    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session, session.begin():
            run = await _run(session, code)
            change = await accept_code(session, run, reason=reason, approved_by=approved_by, now=_now())
        print(f"code change recorded: {change['old']} -> {change['new']}")
        return 0

    return await _with_sessions(work)


async def paper_abort(*, code: str | None, reason: str) -> int:
    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session, session.begin():
            run = await _run(session, code)
            await abort_run(session, run, reason=reason, now=_now())
            name = run.code
        print(f"run {name} aborted; its records are kept")
        return 0

    return await _with_sessions(work)

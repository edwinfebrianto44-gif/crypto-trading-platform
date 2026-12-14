"""Life cycle of a paper trading run: create (draft), select the assets, freeze, documented changes, abort.

Only a frozen run is ever executed. Freezing stores the configuration hash and the hash of the frozen source
files (config.FROZEN_MODULES); the engine refuses to decide or fill when either changes. A later change of
code must be accepted explicitly (``accept_code``), which records the old and new hash, the reason and who
approved it; nothing that happened before is changed (docs/paper-trading/BLUEPRINT.md §3).
"""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from app.market.timeframes import Timeframe
from app.models import PaperRun, PaperUniverseSource
from app.paper import store
from app.paper.config import RunConfig, code_hash, config_hash
from app.paper.prices import market_ids
from app.repositories.market import dt_to_ms, fx_market

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.paper.universe import Selection


class RunError(Exception):
    """A life-cycle step is not allowed now; the message says why."""


def _aligned(moment: datetime, timeframe: Timeframe) -> bool:
    return dt_to_ms(moment) % timeframe.duration_ms == 0


async def create_run(
    session: AsyncSession, *, code: str, t0: datetime, now: datetime, config: RunConfig | None = None
) -> PaperRun:
    config = config or RunConfig()
    if t0.tzinfo is None:
        raise RunError("T0 needs a time zone (use UTC, for example 2026-12-19T00:00:00Z)")
    t0 = t0.astimezone(UTC)
    if not _aligned(t0, Timeframe(config.decision_timeframe)):
        raise RunError(f"T0 must be a {config.decision_timeframe} candle close (00:00, 04:00, ... UTC)")
    if t0 <= now:
        raise RunError("T0 must be in the future: a forward test cannot start in the past")
    if await store.run_by_code(session, code) is not None:
        raise RunError(f"a run named {code} exists already")
    if await store.active_run(session) is not None:
        raise RunError("another forward run is frozen or running; abort or finish it first")
    run = PaperRun(
        code=code,
        kind="forward",
        status="draft",
        capital_idr=config.capital,
        t0=t0,
        t_end=t0 + config.period,
        config=config.as_dict(),
    )
    session.add(run)
    await session.flush()
    await store.add_event(session, run.id, "created", at=now, details={"t0": t0.isoformat()})
    return run


async def store_selection(
    session: AsyncSession, run: PaperRun, selection: Selection, *, now: datetime
) -> None:
    """Keep every raw response and the result; the selected assets become the run's assets."""
    if run.status != "draft":
        raise RunError(f"run {run.code} is {run.status}; the asset list can only change while it is a draft")
    for source in selection.sources:
        session.add(
            PaperUniverseSource(
                run_id=run.id,
                name=source.name,
                url=source.url,
                status=source.status,
                fetched_at=source.fetched_at,
                sha256=source.sha256,
                body=source.body,
            )
        )
    config = replace(RunConfig.from_dict(run.config), assets=tuple(selection.selected))
    universe = {
        "as_of": selection.as_of.isoformat(),
        "selected": list(selection.selected),
        "config": {k: v for k, v in asdict(selection.config).items() if k != "coingecko_api_key"},
        "candidates": [
            {
                **asdict(c),
                "first_daily_open": None if c.first_daily_open is None else c.first_daily_open.isoformat(),
            }
            for c in selection.candidates
        ],
        "sources": [{"name": s.name, "sha256": s.sha256, "status": s.status} for s in selection.sources],
    }
    run.config = {**config.as_dict(), "universe": universe}
    run.assets = list(selection.selected)
    await store.add_event(
        session,
        run.id,
        "selection",
        at=now,
        details={"selected": list(selection.selected), "as_of": universe["as_of"]},
    )


async def freeze_run(session: AsyncSession, run: PaperRun, *, now: datetime) -> dict[str, Any]:
    if run.status != "draft":
        raise RunError(f"run {run.code} is {run.status}, not a draft")
    config = RunConfig.from_dict(run.config)
    if len(config.assets) == 0:
        raise RunError("no assets yet: run paper-select first")
    if now >= run.t0:
        raise RunError("T0 has passed; create a new run with a later T0")
    needed = sorted({*config.assets, *config.benchmark_assets})
    found = await market_ids(session, needed)
    missing = [asset for asset in needed if asset not in found]
    if missing:
        raise RunError(
            f"no Binance USDT market for {', '.join(missing)}: add them to config/watchlist.yaml, run the "
            "migrate job and restart the ingestor, then freeze again"
        )
    if await fx_market(session) is None:
        raise RunError("no USDTIDR market yet: start the ingestor (loop fx_sync) and freeze again")
    hashes = {"config_sha256": config_hash(config), "code_sha256": code_hash(config.frozen_modules)}
    run.assets = list(config.assets)
    run.config_sha256 = hashes["config_sha256"]
    run.code_sha256 = hashes["code_sha256"]
    run.status = "frozen"
    run.frozen_at = now
    await store.add_event(
        session, run.id, "frozen", at=now, details={**hashes, "assets": list(config.assets)}
    )
    return hashes


async def accept_code(
    session: AsyncSession, run: PaperRun, *, reason: str, approved_by: str, now: datetime
) -> dict[str, str | None]:
    """Documented change of the frozen code. Applies from now on; earlier decisions keep their hash."""
    if run.status not in ("frozen", "running"):
        raise RunError(f"run {run.code} is {run.status}")
    if not reason.strip() or not approved_by.strip():
        raise RunError("a reason and the approver are required")
    config = RunConfig.from_dict(run.config)
    new = code_hash(config.frozen_modules)
    old = run.code_sha256
    if new == old:
        raise RunError("the code has not changed")
    run.code_sha256 = new
    details = {"old": old, "new": new, "reason": reason, "effective_from": now.isoformat()}
    await store.add_event(session, run.id, "code_accepted", at=now, details=details, approved_by=approved_by)
    return {"old": old, "new": new}


async def abort_run(session: AsyncSession, run: PaperRun, *, reason: str, now: datetime) -> None:
    if run.status in ("closed", "aborted"):
        raise RunError(f"run {run.code} is {run.status} already")
    run.status = "aborted"
    run.closed_at = now
    await store.add_event(session, run.id, "aborted", at=now, details={"reason": reason})


def default_code(t0: datetime) -> str:
    return f"ptv-{t0:%Y%m%d}"


def parse_t0(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise RunError("T0 needs a time zone, for example 2026-12-19T00:00:00Z")
    return value.astimezone(UTC)

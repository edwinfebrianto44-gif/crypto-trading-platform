"""Research runtime (M6, SPEC §B.5): backfill, event study, walk-forward, report, Phase 2 reproduction and
the live outcome filler.

History comes from checksum-verified data.binance.vision monthly files in the file cache
(``binance_vision.VisionCache``); the dataset hash covers every file's SHA-256 and the code version, so the
same files and code give identical ``signal_stats`` rows. ``backfill(store=True)`` also writes the candles
with ``source='bulk'``, refused while a paper run is frozen or running (SPEC §0.3). Signals are recomputed
offline with ``candles20`` (stable candles only, non-neutral patterns); every (variant, timeframe, horizon)
is one test, per asset and pooled (``ALL``), and Benjamini-Hochberg runs over every test of the run.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog

from app import __version__
from app.core.resilience.backoff import BackoffPolicy, retry_async
from app.market.timeframes import Timeframe
from app.repositories.market import ms_to_dt
from app.repositories.research import (
    PaperRunActiveError,
    binance_market_id,
    insert_bulk_candles,
    insert_outcomes,
    paper_run_active,
    pending_outcomes,
    stats_of_run,
)
from app.repositories.signals import load_bars, save_signal_stats
from app.research import es_repro
from app.research.backtest import ALL_SCOPE, Split, make_splits
from app.research.binance_vision import (
    FileMissingError,
    KlineRow,
    MonthFile,
    VisionCache,
    VisionError,
    dataset_hash,
    month_files,
    parse_klines_zip,
)
from app.research.events import (
    EventOutcome,
    EventSpec,
    EventStudy,
    baseline_returns,
    event_outcomes,
    from_outcomes,
    stat_rows,
    with_bh,
)
from app.research.outcomes import live_outcome
from app.research.stats import summarize
from app.research.walkforward import folds
from app.research.walkforward import walk_forward as walk_forward_studies
from app.ta import engine_core
from app.ta.bars import Bar, gaps
from app.ta.candles20 import detect20_series
from app.ta.context import STABLE_CANDLES
from app.ta.paper import AJAIB_ASSUMED, CostModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.clock import Clock

log = structlog.get_logger(__name__)

RUNNER_VERSION = 1
CODE_VERSION = f"app {__version__}, research runner v{RUNNER_VERSION}, ta20 v{engine_core.DETECTOR_VERSION}"
# Horizons in candles per timeframe (SPEC E2-14 proposal).
HORIZONS: Mapping[Timeframe, tuple[int, ...]] = {
    Timeframe.M5: (6, 12),
    Timeframe.M15: (4, 16),
    Timeframe.H1: (4, 24),
    Timeframe.H4: (6, 18),
}
DOWNLOAD_POLICY = BackoffPolicy(base_s=2.0, cap_s=60.0, max_attempts=5)
OUTCOME_MAX_AGE = timedelta(days=30)

Printer = Callable[[str], None]
SignalSource = Callable[[Sequence[Bar]], dict[str, list[int]]]


class ResearchDataError(RuntimeError):
    """The history of a series cannot be used (missing months, rejected files or gaps)."""


@dataclass(frozen=True, slots=True)
class Series:
    symbol: str
    timeframe: Timeframe
    bars: list[Bar]
    files: list[tuple[str, str]]  # (file name, SHA-256)


@dataclass(slots=True)
class BackfillResult:
    files: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # months not published (HTTP 404)
    rejected: list[str] = field(default_factory=list)  # checksum or content errors: nothing used
    stored: int = 0  # bulk candles inserted
    dataset_hash: str = ""


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


async def fetch(cache: VisionCache, f: MonthFile, *, clock: Clock | None = None) -> tuple[bytes, str]:
    """A verified file from the cache or data.binance.vision, with retries for transient errors."""

    async def get() -> tuple[bytes, str]:
        return await cache.get(f)

    return await retry_async(get, policy=DOWNLOAD_POLICY, operation_name=f"vision {f.name}", clock=clock)


async def load_rows(
    cache: VisionCache,
    symbol: str,
    timeframe: Timeframe,
    start: date,
    end: date,
    *,
    clock: Clock | None = None,
) -> tuple[list[KlineRow], BackfillResult]:
    """Kline rows with ``start <= open_time < end`` of every published month, and what was found."""
    result = BackfillResult()
    rows: list[KlineRow] = []
    start_ms, end_ms = _ms(start), _ms(end)
    for f in month_files(symbol, timeframe.value, start, end):
        try:
            data, digest = await fetch(cache, f, clock=clock)
            parsed = parse_klines_zip(data)
        except FileMissingError:
            result.missing.append(f.name)
            continue
        except VisionError as exc:
            log.warning("binance vision file rejected", file=f.name, error=str(exc))
            result.rejected.append(f"{f.name}: {exc}")
            continue
        result.files.append((f.name, digest))
        rows.extend(r for r in parsed if start_ms <= r.open_time < end_ms)
    return rows, result


async def load_series(
    cache: VisionCache,
    symbol: str,
    timeframe: Timeframe,
    start: date,
    end: date,
    *,
    clock: Clock | None = None,
) -> Series:
    """Contiguous bars of the whole period; ``ResearchDataError`` for a missing month, a rejected file or
    gaps (the event study needs contiguous bars)."""
    rows, found = await load_rows(cache, symbol, timeframe, start, end, clock=clock)
    problems = [f"{symbol} {timeframe.value}: not published {name}" for name in found.missing]
    problems += [f"{symbol} {timeframe.value}: rejected {reason}" for reason in found.rejected]
    bars = [r.bar() for r in rows]
    holes = gaps(bars, timeframe.duration_ms)
    if holes:
        problems.append(f"{symbol} {timeframe.value}: {len(holes)} gaps, first after {holes[0][0]}")
    if not bars:
        problems.append(f"{symbol} {timeframe.value}: no candles")
    if problems:
        raise ResearchDataError("; ".join(problems))
    return Series(symbol, timeframe, bars, found.files)


async def backfill(
    cache: VisionCache,
    sessions: async_sessionmaker[AsyncSession] | None,
    *,
    symbols: Sequence[str],
    timeframes: Sequence[Timeframe],
    start: date,
    end: date,
    store: bool = False,
    clock: Clock | None = None,
) -> BackfillResult:
    """Download and verify the monthly files into the cache; ``store`` also writes ``bulk`` candles.

    ``store`` raises ``PaperRunActiveError`` before any download while a paper run is frozen or running, and
    the insert checks again in its own transaction.
    """
    if store:
        if sessions is None:
            raise ValueError("store=True needs sessions")
        async with sessions() as session:
            if await paper_run_active(session):
                raise PaperRunActiveError("a paper run is frozen or running: --store is refused (SPEC 0.3)")
    total = BackfillResult()
    for symbol in symbols:
        for timeframe in timeframes:
            rows, found = await load_rows(cache, symbol, timeframe, start, end, clock=clock)
            total.files += found.files
            total.missing += found.missing
            total.rejected += found.rejected
            if store and rows and sessions is not None:
                total.stored += await _store(sessions, symbol, timeframe, rows)
    total.dataset_hash = dataset_hash(total.files, CODE_VERSION)
    return total


async def _store(
    sessions: async_sessionmaker[AsyncSession], symbol: str, timeframe: Timeframe, rows: Sequence[KlineRow]
) -> int:
    items = [r.candle(symbol, timeframe) for r in rows]
    async with sessions() as session, session.begin():
        market_id = await binance_market_id(session, symbol)
        if market_id is None:
            raise ResearchDataError(f"no Binance market {symbol}: run seed-watchlist first")
        return await insert_bulk_candles(session, market_id, items)


def pattern_signals(bars: Sequence[Bar]) -> dict[str, list[int]]:
    """Signal candles per variant name: every non-neutral ``candles20`` pattern on a stable candle
    (``index + 1 >= STABLE_CANDLES``), named like the ``ta_signals`` rows (``pattern.<id>``)."""
    found: dict[str, list[int]] = {}
    for i, hits in enumerate(detect20_series(bars)):
        if i + 1 < STABLE_CANDLES:
            continue
        for hit in hits:
            if hit.direction != "neutral":
                found.setdefault(engine_core.PATTERN_PREFIX + hit.pattern.value, []).append(i)
    return found


def specs_for(
    names: Sequence[str], timeframe: Timeframe, horizons: Sequence[int], costs: CostModel, *, overlap: bool
) -> list[EventSpec]:
    return [
        EventSpec(name, timeframe.value, engine_core.DETECTOR_VERSION, h, costs, overlap)
        for name in sorted(names)
        for h in horizons
    ]


def params_hash(payload: Mapping[str, Any]) -> str:
    data = {"detector_params": engine_core.params_hash(), **payload}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]


def event_studies(
    series: Sequence[Series],
    splits: Sequence[Split],
    *,
    horizons: Mapping[Timeframe, Sequence[int]],
    costs: CostModel,
    overlap: bool,
    source: SignalSource = pattern_signals,
) -> list[EventStudy]:
    """Studies per asset and pooled (``ALL``) for every variant, timeframe, horizon and split, with BH
    q-values over all of them. Pure: the same series give the same studies in the same order."""
    studies: list[EventStudy] = []
    for timeframe in sorted({s.timeframe for s in series}, key=lambda t: t.duration_ms):
        group = sorted((s for s in series if s.timeframe is timeframe), key=lambda s: s.symbol)
        signals = {s.symbol: source(s.bars) for s in group}
        names = sorted({name for found in signals.values() for name in found})
        for spec in specs_for(names, timeframe, horizons.get(timeframe, ()), costs, overlap=overlap):
            for split in splits:
                pooled: list[EventOutcome] = []
                pooled_baseline: list[float] = []
                for s in group:
                    base = baseline_returns(s.bars, split, spec.horizon, costs)
                    events = event_outcomes(s.bars, signals[s.symbol].get(spec.name, []), spec, split)
                    pooled += events
                    pooled_baseline += base
                    studies.append(from_outcomes(spec, split, events, summarize(base), scope=s.symbol))
                studies.append(
                    from_outcomes(spec, split, pooled, summarize(pooled_baseline), scope=ALL_SCOPE)
                )
    return with_bh(studies)


async def _load_all(
    cache: VisionCache,
    symbols: Sequence[str],
    timeframes: Sequence[Timeframe],
    start: date,
    end: date,
    clock: Clock | None,
) -> list[Series]:
    return [
        await load_series(cache, symbol, timeframe, start, end, clock=clock)
        for symbol in symbols
        for timeframe in timeframes
    ]


async def event_study(
    cache: VisionCache,
    sessions: async_sessionmaker[AsyncSession],
    *,
    symbols: Sequence[str],
    timeframes: Sequence[Timeframe],
    start: date,
    split: date,
    end: date,
    horizons: Mapping[Timeframe, Sequence[int]] = HORIZONS,
    costs: CostModel = AJAIB_ASSUMED,
    overlap: bool = False,
    source: SignalSource = pattern_signals,
    clock: Clock | None = None,
) -> uuid.UUID:
    """Run the event study on cached files and store its ``signal_stats`` rows; returns the run id."""
    series = await _load_all(cache, symbols, timeframes, start, end, clock)
    _, in_sample, out_of_sample = make_splits(_ms(start), _ms(split), _ms(end))
    studies = event_studies(
        series, (in_sample, out_of_sample), horizons=horizons, costs=costs, overlap=overlap, source=source
    )
    params = {
        "kind": "event_study",
        "period": [start.isoformat(), split.isoformat(), end.isoformat()],
        "horizons": {t.value: list(h) for t, h in sorted(horizons.items(), key=lambda kv: kv[0].duration_ms)},
        "overlap": overlap,
        "stable_candles": STABLE_CANDLES,
    }
    return await _save(sessions, series, studies, params)


async def walk_forward(
    cache: VisionCache,
    sessions: async_sessionmaker[AsyncSession],
    *,
    symbols: Sequence[str],
    timeframes: Sequence[Timeframe],
    start: date,
    end: date,
    train_months: int = 3,
    test_months: int = 1,
    horizons: Mapping[Timeframe, Sequence[int]] = HORIZONS,
    costs: CostModel = AJAIB_ASSUMED,
    overlap: bool = False,
    source: SignalSource = pattern_signals,
    clock: Clock | None = None,
) -> uuid.UUID:
    """Rolling train/test per asset and timeframe (``split='walk_forward'`` rows with ``fold``); run id."""
    series = await _load_all(cache, symbols, timeframes, start, end, clock)
    windows = folds(start, end, train_months=train_months, test_months=test_months)
    studies: list[EventStudy] = []
    for s in sorted(series, key=lambda s: (s.timeframe.duration_ms, s.symbol)):
        candidates = source(s.bars)
        specs = specs_for(
            list(candidates), s.timeframe, horizons.get(s.timeframe, ()), costs, overlap=overlap
        )
        studies += walk_forward_studies(s.bars, candidates, specs, windows, scope=s.symbol)
    params = {
        "kind": "walk_forward",
        "period": [start.isoformat(), end.isoformat()],
        "train_months": train_months,
        "test_months": test_months,
        "horizons": {t.value: list(h) for t, h in sorted(horizons.items(), key=lambda kv: kv[0].duration_ms)},
        "overlap": overlap,
    }
    return await _save(sessions, series, studies, params)


async def _save(
    sessions: async_sessionmaker[AsyncSession],
    series: Sequence[Series],
    studies: Sequence[EventStudy],
    params: Mapping[str, Any],
) -> uuid.UUID:
    run_id = uuid.uuid4()
    files = [f for s in series for f in s.files]
    rows = stat_rows(
        studies,
        run_id=run_id,
        dataset_hash=dataset_hash(files, CODE_VERSION),
        code_version=CODE_VERSION,
        params_hash=params_hash(params),
    )
    async with sessions() as session, session.begin():
        await save_signal_stats(session, rows)
    log.info("research run saved", run_id=str(run_id), rows=len(rows), kind=params.get("kind"))
    return run_id


def _pct(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value * 100:.{digits}f}%"


def render_report(run_id: uuid.UUID, rows: Sequence[Any]) -> str:
    """Indonesian markdown summary of a run; accuracy numbers only for rows that pass the claim rule."""
    lines = [f"# Hasil riset `{run_id}`", ""]
    if not rows:
        return "\n".join([*lines, "Tidak ada baris signal_stats untuk run ini."])
    first = rows[0]
    lines += [
        f"- Periode: {first.period_start:%Y-%m-%d} s.d. {max(r.period_end for r in rows):%Y-%m-%d}",
        f"- Dataset: `{first.dataset_hash[:16]}`, kode: {first.code_version}, biaya: {first.cost_model}",
        f"- Jumlah uji: {len(rows)}",
        "",
        "| Sinyal | TF | Horizon | Cakupan | Uji | n | Grade | Hasil |",
        "|---|---|---|---|---|---:|---|---|",
    ]
    judged = [r for r in rows if r.split in ("out_of_sample", "walk_forward")]
    for r in sorted(judged, key=lambda r: (r.scope != ALL_SCOPE, r.name, r.timeframe, r.horizon, r.scope)):
        grade = r.details.get("grade", "-") if isinstance(r.details, dict) else "-"
        split = "OOS" if r.split == "out_of_sample" else f"WF {r.fold}"
        if r.passes_claim_rule:
            result = (
                f"hit {_pct(r.hit_rate)} (Wilson {_pct(r.wilson_lo)}-{_pct(r.wilson_hi)}), "
                f"rata-rata {_pct(r.mean_net, 2)} setelah biaya"
            )
        else:
            result = "belum cukup bukti"
        lines.append(
            f"| {r.name} | {r.timeframe} | {r.horizon} | {r.scope} | {split} | {r.n} | {grade} | {result} |"
        )
    passed = sum(1 for r in rows if r.passes_claim_rule)
    lines += [
        "",
        f"Lolos aturan klaim: {passed} dari {sum(1 for r in rows if r.split == 'out_of_sample')} uji OOS.",
    ]
    return "\n".join(lines)


async def report(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> str:
    async with sessions() as session:
        rows = await stats_of_run(session, run_id)
    return render_report(run_id, rows)


async def repro_phase2(
    cache: VisionCache,
    *,
    spec: es_repro.ReproSpec = es_repro.PHASE2,
    out: Printer = print,
    clock: Clock | None = None,
) -> int:
    """Phase 2 reproduction on verified files: 0 when every number matches, 1 otherwise."""
    rows, found = await load_rows(
        cache, spec.symbol, Timeframe(spec.interval), spec.start, spec.end, clock=clock
    )
    problems = [f"not published: {name}" for name in found.missing] + [
        f"rejected: {r}" for r in found.rejected
    ]
    bars = [r.bar() for r in rows]
    problems += es_repro.dataset_problems(bars, spec)
    if problems:
        for problem in problems:
            out(problem)
        return 1
    results = es_repro.reproduce(bars, spec=spec)
    out(f"dataset_hash {dataset_hash(found.files, es_repro.CODE_VERSION)} ({len(bars)} candles)")
    for key, s in results.items():
        out(
            f"{key}: n {s.n}, hits {s.hits}, hit rate {s.hit_rate}, Wilson {s.wilson_lo}-{s.wilson_hi}, "
            f"mean net {s.mean}"
        )
    wrong = es_repro.mismatches(results)
    for line in wrong:
        out(f"MISMATCH {line}")
    out("Phase 2 reproduced exactly" if not wrong else f"{len(wrong)} mismatches")
    return 0 if not wrong else 1


class OutcomeFiller:
    """Fills ``signal_outcomes`` for stored ta20 pattern rows whose horizon has passed (ON CONFLICT DO
    NOTHING, so a second run stores nothing new). Rows with a missing candle are retried on later runs."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        horizons: Mapping[Timeframe, Sequence[int]] = HORIZONS,
        costs: CostModel = AJAIB_ASSUMED,
        *,
        max_age: timedelta = OUTCOME_MAX_AGE,
        batch: int = 1000,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._horizons = horizons
        self._costs = costs
        self._max_age = max_age
        self._batch = batch

    async def run_once(self) -> int:
        """Outcomes stored by this run."""
        now = self._clock.now()
        stored = 0
        for timeframe, horizons in self._horizons.items():
            for horizon in horizons:
                stored += await self._fill(timeframe, horizon, now)
        if stored:
            log.info("signal outcomes stored", count=stored)
        return stored

    async def _fill(self, timeframe: Timeframe, horizon: int, now: datetime) -> int:
        duration = timeframe.duration_ms
        async with self._sessions() as session, session.begin():
            due = await pending_outcomes(
                session,
                timeframe=timeframe,
                horizon=horizon,
                cost_model=self._costs.name,
                now=now,
                since=now - self._max_age,
                limit=self._batch,
            )
            rows: list[dict[str, Any]] = []
            for p in due:
                bars = await load_bars(
                    session,
                    p.market_id,
                    timeframe,
                    start_ms=p.open_time_ms,
                    end_ms=p.open_time_ms + (horizon + 1) * duration,
                )
                result = live_outcome(bars, p.open_time_ms, timeframe, horizon, self._costs)
                if result is None:
                    continue
                rows.append(
                    {
                        "market_id": p.market_id,
                        "timeframe": p.timeframe,
                        "open_time": ms_to_dt(p.open_time_ms),
                        "name": p.name,
                        "detector_version": p.detector_version,
                        "horizon": horizon,
                        "cost_model": self._costs.name,
                        "entry_time": ms_to_dt(p.open_time_ms + duration),
                        "entry_price": result.entry_price,
                        "exit_time": ms_to_dt(p.open_time_ms + (horizon + 1) * duration),
                        "exit_price": result.exit_price,
                        "ret_gross": result.ret_gross,
                        "ret_net": result.ret_net,
                        "mae": result.mae,
                        "mfe": result.mfe,
                    }
                )
            return await insert_outcomes(session, rows) if rows else 0


__all__ = [
    "CODE_VERSION",
    "HORIZONS",
    "BackfillResult",
    "OutcomeFiller",
    "PaperRunActiveError",
    "ResearchDataError",
    "Series",
    "backfill",
    "event_studies",
    "event_study",
    "load_series",
    "pattern_signals",
    "render_report",
    "report",
    "repro_phase2",
    "walk_forward",
]

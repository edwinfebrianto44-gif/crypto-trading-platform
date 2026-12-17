"""Research runtime without a database: cached files, studies, report text, Phase 2 command (no network)."""

from __future__ import annotations

import dataclasses
import hashlib
import io
import math
import random
import shutil
import uuid
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.market.timeframes import Timeframe
from app.research import runner
from app.research.backtest import ALL_SCOPE, make_splits
from app.research.binance_vision import VisionCache, dataset_hash
from app.research.es_repro import PHASE2
from app.research.events import IN_SAMPLE, OUT_OF_SAMPLE, stat_rows
from app.ta.bars import Bar
from app.ta.candles20 import PATTERN_DIRECTION, Pattern20
from app.ta.context import STABLE_CANDLES
from app.ta.paper import AJAIB_ASSUMED

DATA = Path(__file__).parent / "data" / "research"
BASE = "https://data.binance.vision"
H1 = Timeframe.H1.duration_ms


def offline(requests: list[str]) -> httpx.AsyncClient:
    """A client that answers 404 to everything and records the URLs."""

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def cached(root: Path, name: str, interval: str) -> Path:
    """Copy a recorded zip and its checksum into the cache layout."""
    folder = root / "BTCUSDT" / interval
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(DATA / name, folder / name)
    shutil.copy(DATA / f"{name}.CHECKSUM", folder / f"{name}.CHECKSUM")
    return folder / name


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def walk(seed: int, start_ms: int, count: int, step: int = H1) -> list[Bar]:
    rng = random.Random(seed)
    bars, price = [], 100.0
    for i in range(count):
        close = price * math.exp(rng.gauss(0.0, 0.01))
        high = max(price, close) * (1 + abs(rng.gauss(0.0, 0.003)))
        low = min(price, close) * (1 - abs(rng.gauss(0.0, 0.003)))
        bars.append(Bar(start_ms + i * step, price, high, low, close))
        price = close
    return bars


async def test_load_series_uses_verified_cached_files_without_network(tmp_path: Path) -> None:
    cached(tmp_path, "BTCUSDT-1d-2026-11.zip", "1d")
    requests: list[str] = []
    async with offline(requests) as http:
        series = await runner.load_series(
            VisionCache(tmp_path, http, base=BASE),
            "BTCUSDT",
            Timeframe.D1,
            date(2026, 11, 1),
            date(2026, 12, 1),
        )
    assert requests == []
    assert len(series.bars) == 30
    assert series.bars[0].open_time == _ms(date(2026, 11, 1))
    digest = (DATA / "BTCUSDT-1d-2026-11.zip.CHECKSUM").read_text(encoding="ascii").split()[0]
    assert series.files == [("BTCUSDT-1d-2026-11.zip", digest)]


async def test_a_corrupted_file_is_never_used(tmp_path: Path) -> None:
    path = cached(tmp_path, "BTCUSDT-1d-2026-11.zip", "1d")
    path.write_bytes(path.read_bytes()[:-10] + b"0123456789")
    requests: list[str] = []
    async with offline(requests) as http:
        with pytest.raises(runner.ResearchDataError, match=r"not published BTCUSDT-1d-2026-11\.zip"):
            await runner.load_series(
                VisionCache(tmp_path, http, base=BASE),
                "BTCUSDT",
                Timeframe.D1,
                date(2026, 11, 1),
                date(2026, 12, 1),
            )
    assert requests  # the cached copy failed its check, so it was downloaded again
    assert requests[0].endswith("BTCUSDT-1d-2026-11.zip.CHECKSUM")


async def test_backfill_to_the_cache_lists_missing_months_and_hashes_the_files(tmp_path: Path) -> None:
    cached(tmp_path, "BTCUSDT-1d-2026-11.zip", "1d")
    requests: list[str] = []
    async with offline(requests) as http:
        result = await runner.backfill(
            VisionCache(tmp_path, http, base=BASE),
            None,
            symbols=["BTCUSDT"],
            timeframes=[Timeframe.D1],
            start=date(2026, 11, 1),
            end=date(2027, 1, 1),
        )
        with pytest.raises(ValueError, match="needs sessions"):
            await runner.backfill(
                VisionCache(tmp_path, http, base=BASE),
                None,
                symbols=["BTCUSDT"],
                timeframes=[Timeframe.D1],
                start=date(2026, 11, 1),
                end=date(2026, 12, 1),
                store=True,
            )
    assert result.missing == ["BTCUSDT-1d-2026-12.zip"]
    assert result.rejected == []
    assert result.stored == 0
    assert len(result.files) == 1
    assert result.dataset_hash == dataset_hash(result.files, runner.CODE_VERSION)


def test_pattern_signals_are_stable_and_directional() -> None:
    bars = walk(3, 0, 600)
    found = runner.pattern_signals(bars)
    assert found
    for name, indices in found.items():
        assert PATTERN_DIRECTION[Pattern20(name.removeprefix("pattern."))] != "neutral"
        assert indices == sorted(indices)
        assert min(indices) >= STABLE_CANDLES - 1


def _series(symbol: str, seed: int) -> runner.Series:
    start = _ms(date(2026, 1, 1))
    return runner.Series(symbol, Timeframe.H1, walk(seed, start, 24 * 59), [(f"{symbol}.zip", "0" * 64)])


def every_tenth(bars: Any) -> dict[str, list[int]]:
    return {"test.every10": list(range(0, len(bars), 10)), "test.every7": list(range(3, len(bars), 7))}


def test_event_studies_pool_all_assets_and_are_deterministic() -> None:
    series = [_series("BTCUSDT", 1), _series("ETHUSDT", 2)]
    _, ins, oos = make_splits(_ms(date(2026, 1, 1)), _ms(date(2026, 2, 1)), _ms(date(2026, 3, 1)))
    kwargs: dict[str, Any] = {
        "horizons": {Timeframe.H1: (4, 24)},
        "costs": AJAIB_ASSUMED,
        "overlap": False,
        "source": every_tenth,
    }
    first = runner.event_studies(series, (ins, oos), **kwargs)
    assert first == runner.event_studies(series, (ins, oos), **kwargs)
    assert len(first) == 2 * 2 * 2 * 3  # names x horizons x splits x (2 assets + ALL)
    for s in first:
        if s.scope != ALL_SCOPE:
            continue
        parts = [x for x in first if x.spec == s.spec and x.split == s.split and x.scope != ALL_SCOPE]
        assert s.events.n == sum(p.events.n for p in parts)
        assert s.baseline.n == sum(p.baseline.n for p in parts)
    assert {s.split for s in first} == {IN_SAMPLE, OUT_OF_SAMPLE}
    assert all(s.p_value <= s.q_value <= 1.0 for s in first)
    rows = stat_rows(
        first, run_id=uuid.uuid4(), dataset_hash="d", code_version=runner.CODE_VERSION, params_hash="p"
    )
    assert all(r["fold"] is None for r in rows)
    assert {r["passes_claim_rule"] is None for r in rows if r["split"] == IN_SAMPLE} == {True}


def test_params_hash_is_stable_and_depends_on_the_parameters() -> None:
    a = runner.params_hash({"kind": "event_study", "overlap": False})
    assert a == runner.params_hash({"overlap": False, "kind": "event_study"})
    assert a != runner.params_hash({"kind": "event_study", "overlap": True})
    assert len(a) == 12


def _row(**values: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "name": "pattern.bullish_engulfing",
        "timeframe": "1h",
        "horizon": "4h",
        "scope": "ALL",
        "split": "out_of_sample",
        "fold": None,
        "n": 150,
        "hit_rate": 0.61,
        "wilson_lo": 0.53,
        "wilson_hi": 0.68,
        "mean_net": 0.004,
        "passes_claim_rule": True,
        "details": {"grade": "A"},
        "period_start": datetime(2026, 1, 1, tzinfo=UTC),
        "period_end": datetime(2026, 12, 1, tzinfo=UTC),
        "dataset_hash": "ab" * 32,
        "code_version": runner.CODE_VERSION,
        "cost_model": "ajaib_assumed_v1",
    }
    return SimpleNamespace(**(base | values))


def test_report_shows_accuracy_only_for_rows_that_pass_the_claim_rule() -> None:
    run_id = uuid.uuid4()
    rows = [
        _row(),
        _row(name="pattern.hammer", passes_claim_rule=False, hit_rate=0.99, details={"grade": "C"}),
        _row(name="pattern.hammer", split="in_sample", passes_claim_rule=None),
    ]
    text = runner.render_report(run_id, rows)
    assert str(run_id) in text
    assert "hit 61.0% (Wilson 53.0%-68.0%), rata-rata 0.40% setelah biaya" in text
    hammer = next(line for line in text.splitlines() if "pattern.hammer" in line)
    assert "belum cukup bukti" in hammer
    assert "99" not in hammer
    assert "Lolos aturan klaim: 1 dari 2 uji OOS." in text
    assert "Tidak ada baris" in runner.render_report(run_id, [])


async def test_repro_phase2_reports_problems_and_mismatches(tmp_path: Path) -> None:
    lines: list[str] = []
    async with offline([]) as http:
        cache = VisionCache(tmp_path, http, base=BASE)
        assert await runner.repro_phase2(cache, out=lines.append) == 1
        assert "not published: BTCUSDT-15m-2025-12.zip" in lines
        cached(tmp_path, "BTCUSDT-15m-2026-11.zip", "15m")
        november = dataclasses.replace(PHASE2, start=date(2026, 11, 1), split_at=date(2026, 11, 16))
        lines.clear()
        # One month gives other numbers than the 12 months of Phase 2: the command must say so.
        assert await runner.repro_phase2(cache, spec=november, out=lines.append) == 1
    assert any(line.startswith("all: n 11, hits 4") for line in lines)
    assert any(line.startswith("MISMATCH all: n 11") for line in lines)


def _zip(name: str, lines: list[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name.replace(".zip", ".csv"), "\n".join(lines) + "\n")
    return buffer.getvalue()


async def test_gaps_reject_the_series(tmp_path: Path) -> None:
    start = _ms(date(2026, 1, 1))
    bars = [b for i, b in enumerate(walk(5, start, 24 * 31)) if i != 100]
    name = "BTCUSDT-1h-2026-01.zip"
    data = _zip(
        name,
        [
            f"{b.open_time},{b.open},{b.high},{b.low},{b.close},1,{b.open_time + H1 - 1},{b.close},1,0.5,1,0"
            for b in bars
        ],
    )
    folder = tmp_path / "BTCUSDT" / "1h"
    folder.mkdir(parents=True)
    (folder / name).write_bytes(data)
    (folder / f"{name}.CHECKSUM").write_text(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n", encoding="ascii"
    )
    async with offline([]) as http:
        with pytest.raises(runner.ResearchDataError, match="1 gaps"):
            await runner.load_series(
                VisionCache(tmp_path, http, base=BASE),
                "BTCUSDT",
                Timeframe.H1,
                date(2026, 1, 1),
                date(2026, 2, 1),
            )

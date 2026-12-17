"""Command-line steps of the intel pipeline (python -m app.cli news-..., fng-backfill and llm-usage). Data
only: no command sends a message or calls Gemini."""

from __future__ import annotations

import csv
import io
import json
import sys
from contextlib import contextmanager
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Final, TextIO

import httpx
from sqlalchemy import select

from app.core.clock import SystemClock
from app.core.config import DatabaseSettings, IntelSettings, LlmSettings, load_settings
from app.core.db import create_engine, create_session_factory
from app.intel.config import load_intel_config
from app.intel.labels import EXPORT_COLUMNS, export_rows, score
from app.intel.runner import IntelRunner
from app.models import NewsItem, NewsSource
from app.repositories import llm as llm_repo

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.repositories.llm import UsageRow

LABEL_SEED = 20261219  # SPEC §B.1 Q4
# File argument "-": standard input for a label CSV to read, standard output for the export.
STDIO: Final = Path("-")


async def _with_sessions(work: Callable[[async_sessionmaker[AsyncSession]], Awaitable[int]]) -> int:
    engine = create_engine(load_settings(DatabaseSettings), application_name="cli")
    try:
        return await work(create_session_factory(engine))
    finally:
        await engine.dispose()


async def _with_runner(work: Callable[[IntelRunner], Awaitable[int]]) -> int:
    """A runner without Redis: manual polls write no source heartbeat."""
    settings = load_settings(IntelSettings)
    config = load_intel_config(settings)
    timeout = httpx.Timeout(settings.request_timeout_s, connect=10.0)

    async def with_http(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with httpx.AsyncClient(timeout=timeout) as http:
            runner = IntelRunner(sessions, None, SystemClock(), settings, config=config, http=http)
            return await work(runner)

    return await _with_sessions(with_http)


@contextmanager
def _std_text(stream: BinaryIO, encoding: str) -> Iterator[TextIO]:
    """``stream`` (standard input or output) as UTF-8 text without newline translation, whatever the
    locale; the stream stays open afterwards."""
    wrapper = io.TextIOWrapper(stream, encoding=encoding, newline="")
    try:
        yield wrapper
    finally:
        wrapper.detach()  # flushes, keeps sys.stdin / sys.stdout usable


def read_labels(file: Path) -> list[dict[str, str]]:
    """Rows of a filled ``news-label-export`` CSV; ``-`` reads standard input (containers are read-only)."""
    if file == STDIO:
        with _std_text(sys.stdin.buffer, "utf-8-sig") as handle:
            return list(csv.DictReader(handle))
    with file.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _write_labels(handle: TextIO, rows: list[dict[str, str]]) -> None:
    writer = csv.DictWriter(handle, fieldnames=list(EXPORT_COLUMNS))
    writer.writeheader()
    writer.writerows(rows)


async def stored_impacts(session: AsyncSession, labels: list[dict[str, str]]) -> dict[int, tuple[str, str]]:
    """Item id -> (impact, assessed_by) of the stored items the label rows name."""
    ids = sorted({int(v) for row in labels if (v := (row.get("item_id") or "").strip()).isdigit()})
    rows = (
        await session.execute(
            select(NewsItem.id, NewsItem.impact, NewsItem.assessed_by).where(NewsItem.id.in_(ids))
        )
    ).all()
    return {r.id: (r.impact, r.assessed_by) for r in rows}


def rule_score(labels: list[dict[str, str]], stored: dict[int, tuple[str, str]]) -> dict[str, Any]:
    """``labels.score`` of the rules' own impacts (``rule_impact``) against the labels."""
    return score(labels, {i: rule_impact(impact, by) for i, (impact, by) in stored.items()})


async def label_rule_score(session: AsyncSession, labels: list[dict[str, str]]) -> dict[str, Any]:
    """Q4: the rule impacts of the stored items against the user's labels (``paper-report --labels``)."""
    return rule_score(labels, await stored_impacts(session, labels))


async def news_label_export(*, since: date, n: int, out: Path = STDIO) -> int:
    """Write a stratified sample of items first seen from ``since`` (00:00 UTC) to a CSV for labelling (rule
    labels are not exported). ``out`` ``-``: the CSV goes to standard output and the notes to standard
    error, so ``docker compose run -T ... > labels.csv`` works with the read-only container."""
    start = datetime.combine(since, time(0), tzinfo=UTC)

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            rows = (
                await session.execute(
                    select(
                        NewsItem.id,
                        NewsItem.first_seen_at,
                        NewsSource.name,
                        NewsItem.title,
                        NewsItem.url,
                        NewsItem.impact,
                    )
                    .join(NewsSource, NewsSource.id == NewsItem.source_id)
                    .where(NewsItem.first_seen_at >= start)
                    .order_by(NewsItem.id)
                )
            ).all()
        items = [
            {
                "id": r.id,
                "first_seen_at": r.first_seen_at,
                "source": r.name,
                "title": r.title,
                "url": r.url,
                "impact": r.impact,
            }
            for r in rows
        ]
        exported = export_rows(items, n=n, seed=LABEL_SEED)
        if out == STDIO:
            sys.stdout.flush()
            with _std_text(sys.stdout.buffer, "utf-8") as handle:
                _write_labels(handle, exported)
            target, notes = "standard output", sys.stderr
        else:
            with out.open("w", encoding="utf-8", newline="") as handle:
                _write_labels(handle, exported)
            target, notes = str(out), sys.stdout
        print(
            f"wrote {len(exported)} of {len(items)} items first seen since {start.isoformat()} to {target}",
            file=notes,
        )
        print(
            "fill label_impact (VERY_NEGATIVE ... UNCERTAIN) and label_relevant, then run news-label-score",
            file=notes,
        )
        return 0

    return await _with_sessions(work)


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def _print_score(result: dict[str, Any]) -> None:
    verdict = "passed" if result["q4_passed"] else "not passed"
    print(
        f"n {result['n']}, accuracy {_percent(result['accuracy'])} (Q4 {verdict}, minimum "
        f"{_percent(result['q4_min_accuracy'])}); skipped {result['skipped']}"
    )
    print("class            precision  recall  predicted  support")
    for cls, stats in result["per_class"].items():
        print(
            f"{cls:<16} {_percent(stats['precision']):>9} {_percent(stats['recall']):>7} "
            f"{stats['predicted']:>10} {stats['support']:>8}"
        )
    classes = list(result["confusion"])
    print("confusion (rows: label, columns: rule): " + " ".join(c[:6] for c in classes))
    for label, row in result["confusion"].items():
        print(f"{label:<16} " + " ".join(f"{row[c]:>6}" for c in classes))
    for miss in result["very_misclassified"]:
        print(f"VERY_* misclassified: item {miss['item_id']} label {miss['label']} rule {miss['rule']}")


def rule_impact(impact: str, assessed_by: str) -> str:
    """The rules' own class of a stored item: Gemini only refines items the rules left NEUTRAL, so an item
    with merged labels had the rule impact NEUTRAL."""
    return impact if assessed_by == "rules" else "NEUTRAL"


def compare_llm_scores(labels: list[dict[str, str]], stored: dict[int, tuple[str, str]]) -> dict[str, Any]:
    """Rules vs rules+LLM against the labels (SPEC §B.8 (b), reported as is). ``stored``: item id ->
    (impact, assessed_by)."""
    rules = score(labels, {i: rule_impact(impact, by) for i, (impact, by) in stored.items()})
    merged = score(labels, {i: impact for i, (impact, _) in stored.items()})
    with_llm = {i for i, (_, by) in stored.items() if by != "rules"}
    labelled = {
        int(v): (row.get("label_impact") or "").strip().upper().replace(" ", "_")
        for row in labels
        if (v := (row.get("item_id") or "").strip()).isdigit()
    }
    subset = [i for i in sorted(with_llm) if labelled.get(i)]
    changed = sum(1 for i in subset if stored[i][0] != "NEUTRAL")
    return {
        "rules": rules,
        "rules_llm": merged,
        "llm_items": {
            "labelled": len(subset),
            "impact_changed": changed,
            "rules_correct": sum(1 for i in subset if labelled[i] == "NEUTRAL"),
            "rules_llm_correct": sum(1 for i in subset if labelled[i] == stored[i][0]),
        },
    }


async def news_label_score(*, file: Path, json_out: Path | None, compare_llm: bool = False) -> int:
    """Score the rule impacts against the user's labels (BLUEPRINT Q4: accuracy >= 70 %). ``file`` ``-``:
    standard input. ``compare_llm``: also score the stored rules+LLM impacts and count the items Gemini
    changed."""
    labels = read_labels(file)

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        async with sessions() as session:
            stored = await stored_impacts(session, labels)
        output: dict[str, Any]
        if compare_llm:
            output = compare_llm_scores(labels, stored)
            print("rules:")
            _print_score(output["rules"])
            print("rules+llm:")
            _print_score(output["rules_llm"])
            llm = output["llm_items"]
            print(
                f"labelled items with a Gemini verdict: {llm['labelled']}, impact changed "
                f"{llm['impact_changed']}; correct: rules {llm['rules_correct']}, "
                f"rules+llm {llm['rules_llm_correct']}"
            )
        else:
            output = rule_score(labels, stored)
            _print_score(output)
        if json_out is not None:
            with json_out.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
            print(f"wrote {json_out}")
        return 0

    return await _with_sessions(work)


def _usage_lines(rows: list[UsageRow], *, used_today: int, daily_budget: int) -> list[str]:
    lines = ["day         purpose      status            calls  items  prompt_tok  output_tok"]
    lines += [
        f"{r.day.isoformat()}  {r.purpose:<12} {r.status:<16} {r.calls:>6} {r.items:>6} "
        f"{r.prompt_tokens:>11} {r.output_tokens:>11}"
        for r in rows
    ]
    if not rows:
        lines.append("(no Gemini calls)")
    left = max(daily_budget - used_today, 0)
    lines.append(
        f"today (UTC): {used_today} of {daily_budget} requests used, {left} left "
        "(budget_exhausted rows are refusals, not requests)"
    )
    return lines


async def llm_usage(*, days: int = 7) -> int:
    """Gemini calls per UTC day, purpose and status from ``llm_calls``, and today's budget."""
    llm = load_settings(LlmSettings)

    async def work(sessions: async_sessionmaker[AsyncSession]) -> int:
        now = SystemClock().now()
        async with sessions() as session:
            rows = await llm_repo.usage(session, now=now, days=days)
            used = await llm_repo.count_today(session, now=now)
        for line in _usage_lines(rows, used_today=used, daily_budget=llm.daily_budget):
            print(line)
        return 0

    return await _with_sessions(work)


async def fng_backfill() -> int:
    """Store the whole Fear & Greed history (``?limit=0``, back to 2018-02-01)."""

    async def work(runner: IntelRunner) -> int:
        days = await runner.fetch_fng(limit=0)
        if not days:
            print("no Fear & Greed values stored (see the log)")
            return 1
        print(f"stored {len(days)} days of Fear & Greed, {min(days).isoformat()} to {max(days).isoformat()}")
        return 0

    return await _with_runner(work)


async def news_poll_once(*, source: str | None) -> int:
    """Upsert the sources from feeds.yaml and poll every enabled source now (or only ``source``)."""

    async def work(runner: IntelRunner) -> int:
        await runner.sync_sources()
        summary = await runner.poll_once(code=source, force=True)
        if summary.polled == 0:
            print(f"no enabled source{' ' + source if source else ''} to poll")
            return 1
        print(
            f"polled {summary.polled}: {summary.succeeded} ok, {summary.failed} failed, "
            f"{summary.skipped} skipped, {summary.inserted} new items"
        )
        return 0 if summary.failed == 0 else 1

    return await _with_runner(work)

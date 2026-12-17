"""``python -m app.cli``: the S6/S7 and M4-M11 commands parse their arguments and reach their implementations,
and the module docstring lists exactly the commands the parser knows."""

from __future__ import annotations

import csv
import io
import re
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import cli
from app.intel import commands as intel_commands
from app.market.timeframes import Timeframe
from app.orchestrator import commands as orchestrator_commands
from app.paper import commands as paper_commands
from app.risk import commands as risk_commands
from app.ta import commands as ta_commands
from app.universe import commands as universe_commands

Calls = list[tuple[str, dict[str, Any]]]

# The M4-M11 fakes return a non-zero code, so the tests also show that main() returns the command's code.
NEW_EXIT = 3
RUN_ID = "0b6f2f4e-6d8a-4f57-9a43-2d1c1e0f5a10"


def _recorder(calls: Calls, name: str, exit_code: int) -> Callable[..., Awaitable[int]]:
    async def fake(**kwargs: Any) -> int:
        calls.append((name, kwargs))
        return exit_code

    return fake


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    recorded: Calls = []
    # app.cli calls these through the module objects, so patching the modules reaches its dispatch.
    for name in ("news_label_export", "news_label_score", "fng_backfill", "news_poll_once"):
        monkeypatch.setattr(intel_commands, name, _recorder(recorded, name, 0))
    monkeypatch.setattr(paper_commands, "paper_observe", _recorder(recorded, "paper_observe", 1))
    monkeypatch.setattr(paper_commands, "paper_report", _recorder(recorded, "paper_report", 0))
    targets: list[tuple[object, str]] = [
        (intel_commands, "llm_usage"),
        (orchestrator_commands, "notify_replay"),
        (orchestrator_commands, "notify_samples"),
        (ta_commands, "ta_scan"),
        (ta_commands, "ta_bench"),
        (risk_commands, "risk_evaluate"),
        (risk_commands, "risk_replay"),
        (risk_commands, "risk_precision"),
        (universe_commands, "universe_discover"),
        (universe_commands, "opportunity_replay"),
    ]
    # The research functions are imported by name into app.cli.
    targets += [
        (cli, name)
        for name in (
            "research_backfill",
            "research_event_study",
            "research_walk_forward",
            "research_report",
            "research_repro_phase2",
            "research_outcomes",
            "research_weekly",
        )
    ]
    for owner, name in targets:
        monkeypatch.setattr(owner, name, _recorder(recorded, name, NEW_EXIT))
    return recorded


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (
            ["news-label-export", "--since", "2026-12-19", "--out", "labels.csv"],
            ("news_label_export", {"since": date(2026, 12, 19), "n": 100, "out": Path("labels.csv")}),
        ),
        (
            ["news-label-export", "--since", "2026-12-19", "--n", "40", "--out", "x.csv"],
            ("news_label_export", {"since": date(2026, 12, 19), "n": 40, "out": Path("x.csv")}),
        ),
        (
            ["news-label-score", "labels.csv"],
            ("news_label_score", {"file": Path("labels.csv"), "json_out": None, "compare_llm": False}),
        ),
        (
            ["news-label-score", "labels.csv", "--json", "score.json"],
            (
                "news_label_score",
                {"file": Path("labels.csv"), "json_out": Path("score.json"), "compare_llm": False},
            ),
        ),
        (
            ["news-label-score", "labels.csv", "--compare-llm"],
            ("news_label_score", {"file": Path("labels.csv"), "json_out": None, "compare_llm": True}),
        ),
        (
            ["news-label-export", "--since", "2026-12-19"],
            ("news_label_export", {"since": date(2026, 12, 19), "n": 100, "out": Path("-")}),
        ),
        (
            ["news-label-score", "-"],
            ("news_label_score", {"file": Path("-"), "json_out": None, "compare_llm": False}),
        ),
        (["fng-backfill"], ("fng_backfill", {})),
        (["news-poll-once"], ("news_poll_once", {"source": None})),
        (["news-poll-once", "--source", "bi_press"], ("news_poll_once", {"source": "bi_press"})),
    ],
)
def test_news_commands_dispatch_with_their_arguments(
    argv: list[str], expected: tuple[str, dict[str, Any]], calls: Calls
) -> None:
    assert cli.main(argv) == 0
    assert calls == [expected]


def test_paper_observe_dispatches_and_returns_the_command_exit_code(calls: Calls) -> None:
    assert cli.main(["paper-observe", "--kind", "risk"]) == 1
    argv = ["paper-observe", "--code", "ptv-20261219", "--kind", "alert_quality", "--date", "2026-12-27"]
    assert cli.main(argv) == 1
    assert calls == [
        ("paper_observe", {"code": None, "kind": "risk", "date": None}),
        ("paper_observe", {"code": "ptv-20261219", "kind": "alert_quality", "date": date(2026, 12, 27)}),
    ]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["paper-report"], {"code": None, "out": None, "labels": None}),
        (
            ["paper-report", "--code", "ptv-20261219", "--out", "r.md", "--labels", "labels.csv"],
            {"code": "ptv-20261219", "out": Path("r.md"), "labels": Path("labels.csv")},
        ),
        (["paper-report", "--labels", "-"], {"code": None, "out": None, "labels": Path("-")}),
    ],
)
def test_paper_report_dispatches_with_the_labels_file(
    argv: list[str], expected: dict[str, Any], calls: Calls
) -> None:
    assert cli.main(argv) == 0
    assert calls == [("paper_report", expected)]


_REPLAY_DEFAULTS: dict[str, Any] = {"days": 7, "start": None, "end": None, "holdings": None, "as_json": False}


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["llm-usage"], ("llm_usage", {"days": 7})),
        (["llm-usage", "--days", "30"], ("llm_usage", {"days": 30})),
        (["notify-replay"], ("notify_replay", _REPLAY_DEFAULTS)),
        (
            [
                "notify-replay",
                "--from",
                "2026-12-01",
                "--to",
                "2026-12-07",
                "--holdings",
                "BTC,ETH",
                "--json",
            ],
            (
                "notify_replay",
                _REPLAY_DEFAULTS
                | {
                    "start": date(2026, 12, 1),
                    "end": date(2026, 12, 7),
                    "holdings": "BTC,ETH",
                    "as_json": True,
                },
            ),
        ),
        (
            ["notify-replay", "--from", "2026-12-07", "--to", "2026-12-07", "--days", "3"],
            (
                "notify_replay",
                _REPLAY_DEFAULTS | {"days": 3, "start": date(2026, 12, 7), "end": date(2026, 12, 7)},
            ),
        ),
        (
            ["notify-samples", "--kind", "risk_level_changed"],
            ("notify_samples", {"kind": "risk_level_changed", "n": 10, "days": None}),
        ),
        (
            ["notify-samples", "--kind", "news_critical", "--days", "5", "--limit", "3"],
            ("notify_samples", {"kind": "news_critical", "n": 3, "days": 5}),
        ),
        (["ta-scan"], ("ta_scan", {"days": 1.0, "assets": [], "store": False})),
        (
            ["ta-scan", "--days", "2.5", "--asset", "BTC", "--asset", "eth", "--store"],
            ("ta_scan", {"days": 2.5, "assets": ["BTC", "eth"], "store": True}),
        ),
        (["ta-bench"], ("ta_bench", {"passes": 5, "assets": []})),
        (["ta-bench", "--passes", "2", "--asset", "SOL"], ("ta_bench", {"passes": 2, "assets": ["SOL"]})),
        (["risk-evaluate"], ("risk_evaluate", {"portfolio": "utama"})),
        (["risk-evaluate", "--portfolio", "kedua"], ("risk_evaluate", {"portfolio": "kedua"})),
        (["risk-replay"], ("risk_replay", {"days": 30.0, "assets": []})),
        (["risk-replay", "--days", "3", "--asset", "BTC"], ("risk_replay", {"days": 3.0, "assets": ["BTC"]})),
        (["risk-precision"], ("risk_precision", {"days": 7.0})),
        (["risk-precision", "--days", "14"], ("risk_precision", {"days": 14.0})),
        (["universe-discover"], ("universe_discover", {"apply": False})),
        (["universe-discover", "--apply"], ("universe_discover", {"apply": True})),
        (["opportunity-replay"], ("opportunity_replay", {"days": 7.0, "assets": [], "store_rows": False})),
        (
            ["opportunity-replay", "--days", "1", "--asset", "XRP", "--store"],
            ("opportunity_replay", {"days": 1.0, "assets": ["XRP"], "store_rows": True}),
        ),
    ],
)
def test_m4_to_m11_commands_dispatch_with_their_arguments(
    argv: list[str], expected: tuple[str, dict[str, Any]], calls: Calls
) -> None:
    assert cli.main(argv) == NEW_EXIT
    assert calls == [expected]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["research", "backfill"], ("research_backfill", {"store": False, "start": None, "end": None})),
        (
            [
                "research",
                "backfill",
                "--symbols",
                "btcusdt, ETHUSDT",
                "--timeframes",
                "1h,4h",
                "--start",
                "2025-12-01",
                "--end",
                "2026-12-01",
                "--store",
            ],
            (
                "research_backfill",
                {
                    "store": True,
                    "start": date(2025, 12, 1),
                    "end": date(2026, 12, 1),
                    "symbols": ["BTCUSDT", "ETHUSDT"],
                    "timeframes": [Timeframe.H1, Timeframe.H4],
                },
            ),
        ),
        (
            ["research", "event-study"],
            ("research_event_study", {"split": None, "overlap": False, "start": None, "end": None}),
        ),
        (
            ["research", "event-study", "--split", "2026-08-01", "--overlap", "--timeframes", "15m"],
            (
                "research_event_study",
                {
                    "split": date(2026, 8, 1),
                    "overlap": True,
                    "start": None,
                    "end": None,
                    "timeframes": [Timeframe.M15],
                },
            ),
        ),
        (
            ["research", "walk-forward", "--symbols", "SOLUSDT", "--end", "2026-12-01"],
            (
                "research_walk_forward",
                {"overlap": False, "start": None, "end": date(2026, 12, 1), "symbols": ["SOLUSDT"]},
            ),
        ),
        (["research", "report", "--run-id", RUN_ID], ("research_report", {"run_id": uuid.UUID(RUN_ID)})),
        (["research", "repro-phase2"], ("research_repro_phase2", {})),
        (["research", "outcomes"], ("research_outcomes", {})),
        (["research", "weekly"], ("research_weekly", {})),
    ],
)
def test_research_subcommands_dispatch_with_their_arguments(
    argv: list[str], expected: tuple[str, dict[str, Any]], calls: Calls
) -> None:
    assert cli.main(argv) == NEW_EXIT
    assert calls == [expected]


@pytest.mark.parametrize(
    "argv",
    [
        ["paper-observe"],  # --kind is required
        ["paper-observe", "--kind", "news"],
        ["paper-observe", "--kind", "risk", "--date", "27-12-2026"],
        ["news-label-export", "--out", "x.csv"],  # --since is required
        ["news-label-export", "--since", "2026-12-19", "--out"],  # --out needs a file or -
        ["news-label-score"],  # the labels file is required
        ["news-label-score", "labels.csv", "--compare-llm", "yes"],  # a flag takes no value
        ["news-poll-once", "--source"],
        ["llm-usage", "--days", "0"],
        ["llm-usage", "--days", "seven"],
        ["notify-replay", "--from", "2026-12-08", "--to", "2026-12-07"],  # --from after --to
        ["notify-replay", "--from", "2999-01-01"],  # after today, the default --to
        ["notify-replay", "--from", "08-12-2026"],
        ["notify-replay", "--days", "0"],
        ["notify-replay", "--holdings"],
        ["notify-samples"],  # --kind is required
        ["notify-samples", "--kind", "risk_level_changed", "--limit", "0"],
        ["notify-samples", "--kind", "risk_level_changed", "--days", "-1"],
        ["ta-scan", "--days", "0"],
        ["ta-scan", "--days", "nan"],
        ["ta-scan", "--asset"],
        ["ta-bench", "--passes", "1.5"],
        ["risk-evaluate", "--portfolio"],
        ["risk-replay", "--days", "-3"],
        ["risk-precision", "--days", "inf"],
        ["universe-discover", "--apply", "yes"],
        ["opportunity-replay", "--days", "week"],
        ["research"],  # a subcommand is required
        ["research", "download"],
        ["research", "report"],  # --run-id is required
        ["research", "report", "--run-id", "not-a-uuid"],
        ["research", "backfill", "--timeframes", "7m"],
        ["research", "backfill", "--overlap"],  # only the studies take --overlap
        ["research", "walk-forward", "--split", "2026-08-01"],  # only event-study takes --split
        ["research", "event-study", "--start", "2026/01/01"],
        ["research", "outcomes", "--store"],
    ],
)
def test_invalid_arguments_exit_2_without_dispatch(
    argv: list[str], calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    assert calls == []
    assert "usage:" in capsys.readouterr().err


def _choices(argv: list[str], capsys: pytest.CaptureFixture[str]) -> list[str]:
    with pytest.raises(SystemExit):
        cli.main([*argv, "--help"])
    found = re.search(r"\{([a-z0-9,-]+)\}", capsys.readouterr().out)
    assert found is not None
    return found.group(1).split(",")


def test_docstring_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    commands = _choices([], capsys)
    assert cli.__doc__ is not None
    lines = [line for line in cli.__doc__.splitlines()[2:] if line.strip()]
    documented = [line.split()[0] for line in lines]
    assert documented == commands  # same commands, same order
    assert {
        "paper-observe",
        "news-label-export",
        "news-label-score",
        "fng-backfill",
        "news-poll-once",
        "llm-usage",
        "notify-replay",
        "notify-samples",
        "ta-scan",
        "ta-bench",
        "research",
        "risk-evaluate",
        "risk-replay",
        "risk-precision",
        "universe-discover",
        "opportunity-replay",
    } <= set(commands)
    # The research line names every research subcommand.
    research_line = next(line for line in lines if line.split()[0] == "research")
    subcommands = _choices(["research"], capsys)
    assert subcommands == [
        "backfill",
        "event-study",
        "walk-forward",
        "report",
        "repro-phase2",
        "outcomes",
        "weekly",
    ]
    assert all(re.search(rf"\b{re.escape(name)}\b", research_line) for name in subcommands)


# --- label files through stdin/stdout (the containers are read-only) and gate Q4 in paper-report ----------


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class _Session:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> _Rows:
        return _Rows(self._rows)


def _fake_db(monkeypatch: pytest.MonkeyPatch, module: object, rows: list[Any]) -> None:
    async def with_sessions(work: Callable[[Any], Awaitable[int]]) -> int:
        return await work(lambda: _Session(rows))

    monkeypatch.setattr(module, "_with_sessions", with_sessions)


STORED = [
    SimpleNamespace(id=7, impact="NEGATIVE", assessed_by="rules"),
    SimpleNamespace(id=8, impact="NEGATIVE", assessed_by="llm"),  # the rules said NEUTRAL
]


def test_label_export_without_out_writes_the_csv_to_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    item = SimpleNamespace(
        id=7,
        first_seen_at=datetime(2026, 12, 20, 1, 30, tzinfo=UTC),
        name="CoinDesk",
        title="Bitcoin naik ke Rp1,6 miliar \U0001f680",
        url="https://example.test/a",
        impact="POSITIVE",
    )
    _fake_db(monkeypatch, intel_commands, [item])
    assert cli.main(["news-label-export", "--since", "2026-12-19"]) == 0
    out, err = capsys.readouterr()
    rows = list(csv.DictReader(io.StringIO(out, newline="")))
    assert rows == [
        {
            "item_id": "7",
            "first_seen_at_wib": "2026-12-20 08:30",
            "source": "CoinDesk",
            "title": "Bitcoin naik ke Rp1,6 miliar \U0001f680",
            "url": "https://example.test/a",
            "label_impact": "",
            "label_relevant": "",
        }
    ]
    assert "wrote 1 of 1 items" in err
    assert "to standard output" in err


def test_label_score_reads_the_labels_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    labels = "\ufeffitem_id,label_impact\r\n7,NEGATIVE\r\n8,POSITIVE\r\n"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(labels.encode("utf-8"))))
    _fake_db(monkeypatch, intel_commands, STORED)
    assert cli.main(["news-label-score", "-"]) == 0
    assert capsys.readouterr().out.startswith("n 2, accuracy 50.0% (Q4 not passed, minimum 70.0%)")


def _fake_report(monkeypatch: pytest.MonkeyPatch, seen: dict[str, Any]) -> None:
    from app.paper import observations, report, verify

    async def daily_check(session: Any, run_id: uuid.UUID, *, now: datetime) -> Any:
        return SimpleNamespace(as_json=lambda: {"ok": True})

    async def final_report_checks(
        session: Any, run_id: uuid.UUID, *, now: datetime, labels_score: Any = None
    ) -> dict[str, list[str]]:
        seen["labels_score"] = labels_score
        return {"news": ["berita"]}

    async def final_report_markdown(session: Any, run_id: uuid.UUID, *, now: datetime, checks: Any) -> str:
        seen["checks"] = checks
        seen["q4"] = report._check(checks, "Q4")
        return "LAPORAN"

    async def run(session: Any, code: str | None) -> Any:
        return SimpleNamespace(id=uuid.UUID(RUN_ID))

    monkeypatch.setattr(verify, "daily_check", daily_check)
    monkeypatch.setattr(observations, "final_report_checks", final_report_checks)
    monkeypatch.setattr(report, "final_report_markdown", final_report_markdown)
    monkeypatch.setattr(paper_commands, "_run", run)
    _fake_db(monkeypatch, paper_commands, STORED)


def test_paper_report_labels_measure_gate_q4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}
    _fake_report(monkeypatch, seen)
    labels = tmp_path / "labels.csv"
    labels.write_text("item_id,label_impact\n7,NEGATIVE\n8,NEUTRAL\n9,\n", encoding="utf-8")
    assert cli.main(["paper-report", "--labels", str(labels)]) == 0
    assert capsys.readouterr().out == "LAPORAN\n"
    assert seen["labels_score"] == {
        "judul dinilai": 2,
        "akurasi": "100,0%",
        "minimum": "70,0%",
        "dilewati": 1,
    }
    assert seen["checks"]["Q4"] == {
        "passed": True,
        "measurable": True,
        "value": "akurasi 100,0% dari 2 judul berlabel",
    }
    assert seen["q4"] == ("lulus", "akurasi 100,0% dari 2 judul berlabel")

    # From stdin, with a failing score.
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"item_id,label_impact\n7,POSITIVE\n")))
    assert cli.main(["paper-report", "--labels", "-"]) == 0
    assert seen["q4"] == ("gagal", "akurasi 0,0% dari 1 judul berlabel")

    # Without --labels Q4 stays "tidak terukur" (no check is passed in).
    assert cli.main(["paper-report"]) == 0
    assert seen["labels_score"] is None
    assert "Q4" not in seen["checks"]


def test_q4_is_not_measurable_without_a_matching_label() -> None:
    result = intel_commands.rule_score([{"item_id": "99", "label_impact": "NEGATIVE"}], {})
    assert paper_commands.q4_check(result) == {
        "passed": None,
        "measurable": False,
        "value": "tidak ada judul berlabel yang cocok",
    }
    assert paper_commands.labels_summary(result)["dilewati"] == 1

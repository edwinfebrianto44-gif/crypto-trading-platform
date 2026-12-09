from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core.clock import FakeClock
from app.notifier.backup import (
    BackupMonitor,
    BackupRun,
    BackupRuns,
    InMemoryBackupStateStore,
    backup_summary,
    find_problems,
)
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.offsite import OffsiteSender

DAY = 24 * 3600.0
NOW = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)


def run(job: str, status: str, hours_ago: float, **details: Any) -> BackupRun:
    return BackupRun(job=job, status=status, finished_at=NOW - timedelta(hours=hours_ago), details=details)


def runs(*items: BackupRun) -> BackupRuns:
    latest: dict[str, BackupRun] = {}
    for item in sorted(items, key=lambda r: r.finished_at):
        latest[item.job] = item
    ok = [r for r in items if r.job == "backup_critical" and r.status == "succeeded"]
    return BackupRuns(latest=latest, last_daily_success=max(ok, key=lambda r: r.finished_at) if ok else None)


def test_fresh_install_has_a_grace_period_then_reports_missing_backups() -> None:
    empty = runs()
    assert find_problems(empty, now=NOW, watching_since=NOW - timedelta(hours=2), max_age_s=26 * 3600) == []
    problems = find_problems(empty, now=NOW, watching_since=NOW - timedelta(hours=27), max_age_s=26 * 3600)
    assert problems == [{"job": "backup_critical", "kind": "stale"}]


def test_old_success_is_stale_and_failed_runs_are_listed() -> None:
    history = runs(
        run("backup_critical", "succeeded", 30), run("restore_test", "failed", 1, error="mismatch")
    )
    problems = find_problems(history, now=NOW, watching_since=NOW, max_age_s=26 * 3600)
    assert {
        "job": "restore_test",
        "kind": "failed",
        "at": (NOW - timedelta(hours=1)).isoformat(),
        "error": "mismatch",
    } in problems
    assert {"job": "backup_critical", "kind": "stale"} in problems


def test_a_later_success_clears_an_earlier_failure() -> None:
    history = runs(run("backup_critical", "failed", 5), run("backup_critical", "succeeded", 1, bytes=2048))
    assert find_problems(history, now=NOW, watching_since=NOW, max_age_s=26 * 3600) == []
    summary = backup_summary(history)
    assert summary["last_success"] == {
        "status": "succeeded",
        "at": (NOW - timedelta(hours=1)).isoformat(),
        "bytes": 2048,
    }


async def test_monitor_alerts_once_and_recovers_once(clock: FakeClock) -> None:
    sent: list[NotificationRequest] = []
    current = {"runs": runs(run("backup_critical", "failed", 0))}

    async def notify(request: NotificationRequest) -> None:
        sent.append(request)

    async def load() -> BackupRuns:
        return current["runs"]

    monitor = BackupMonitor(
        load_runs=load,
        store=InMemoryBackupStateStore(),
        notify=notify,
        clock=clock,
        max_age_s=26 * 3600,
        interval_s=300,
    )
    for _ in range(5):
        await monitor.check_once()
        clock.advance(300)
    assert [r.kind for r in sent] == [NotificationKind.BACKUP_FAILED]

    current["runs"] = BackupRuns(
        latest={"backup_critical": BackupRun("backup_critical", "succeeded", clock.now(), {"bytes": 10})},
        last_daily_success=BackupRun("backup_critical", "succeeded", clock.now(), {"bytes": 10}),
    )
    await monitor.check_once()
    clock.advance(300)
    await monitor.check_once()
    assert [r.kind for r in sent] == [NotificationKind.BACKUP_FAILED, NotificationKind.BACKUP_RECOVERED]
    assert sent[1].data["bytes"] == 10


async def test_monitor_checks_at_most_once_per_interval(clock: FakeClock) -> None:
    calls = 0

    async def load() -> BackupRuns:
        nonlocal calls
        calls += 1
        return runs()

    async def notify(request: NotificationRequest) -> None:
        return None

    monitor = BackupMonitor(
        load_runs=load,
        store=InMemoryBackupStateStore(),
        notify=notify,
        clock=clock,
        max_age_s=26 * 3600,
        interval_s=300,
    )
    for _ in range(20):  # 20 health rounds of 15 s = 5 minutes
        await monitor.check_once()
        clock.advance(15)
    assert calls == 1


class FakeRedis:
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}

    async def sismember(self, key: str, value: str) -> bool:
        return value in self.sets.get(key, set())

    async def sadd(self, key: str, value: str) -> int:
        self.sets.setdefault(key, set()).add(value)
        return 1


class FakeSender:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str, bytes, str]] = []
        self.fail = False

    async def send_document(
        self,
        chat_id: int,
        filename: str,
        content: bytes,
        *,
        caption: str = "",
        disable_notification: bool = True,
    ) -> int:
        if self.fail:
            raise ConnectionError("telegram unreachable")
        self.calls.append((chat_id, filename, content, caption))
        return 42


class FakeRecorder:
    def __init__(self) -> None:
        self.finished: list[tuple[bool, dict[str, Any]]] = []

    async def start(self, details: dict[str, Any]) -> None:
        return None

    async def finish(self, job_id: object, *, succeeded: bool, details: dict[str, Any]) -> None:
        self.finished.append((succeeded, details))


def make_sender(tmp_path: Path, clock: FakeClock) -> tuple[OffsiteSender, FakeSender, FakeRecorder]:
    sender, recorder = FakeSender(), FakeRecorder()
    offsite = OffsiteSender(
        directory=tmp_path,
        sender=sender,
        chat_id=248936256,
        redis=FakeRedis(),  # type: ignore[arg-type]
        recorder=recorder,
        clock=clock,
        interval_s=300,
    )
    return offsite, sender, recorder


async def test_offsite_copy_is_sent_once(tmp_path: Path, clock: FakeClock) -> None:
    (tmp_path / "crypto_intel-critical-20261206T030000WIB.dump.enc").write_bytes(b"encrypted")
    offsite, sender, recorder = make_sender(tmp_path, clock)
    sent = await offsite.check_once()
    assert sent is not None
    assert sent.name.endswith(".dump.enc")
    chat_id, filename, content, caption = sender.calls[0]
    assert (chat_id, filename, content) == (248936256, sent.name, b"encrypted")
    assert "SALINAN BACKUP MINGGUAN" in caption
    assert recorder.finished == [(True, {"file": sent.name, "bytes": 9, "message_id": 42})]

    clock.advance(600)
    assert await offsite.check_once() is None  # already sent
    assert await offsite.check_once(force=True) is not None  # manual resend
    assert len(sender.calls) == 2


async def test_offsite_failure_is_recorded_and_retried(tmp_path: Path, clock: FakeClock) -> None:
    (tmp_path / "a.dump.enc").write_bytes(b"x")
    offsite, sender, recorder = make_sender(tmp_path, clock)
    sender.fail = True
    with pytest.raises(ConnectionError):
        await offsite.check_once()
    assert recorder.finished[0][0] is False
    assert "telegram unreachable" in recorder.finished[0][1]["error"]
    sender.fail = False
    clock.advance(300)
    assert await offsite.check_once() is not None


async def test_offsite_without_copies_or_folder_does_nothing(tmp_path: Path, clock: FakeClock) -> None:
    offsite, sender, _ = make_sender(tmp_path / "missing", clock)
    assert await offsite.check_once() is None
    assert sender.calls == []

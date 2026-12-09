from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import render

NOW = datetime(2026, 12, 9, 7, 20, tzinfo=UTC)  # 14:20 WIB


def test_database_outage_messages() -> None:
    down = render(
        NotificationRequest(
            kind=NotificationKind.DATABASE_DOWN,
            data={
                "database": "database",
                "down_since": (NOW - timedelta(minutes=3)).isoformat(),
                "last_seen": (NOW - timedelta(minutes=3)).isoformat(),
            },
        ),
        produced_at=NOW,
    )
    assert "DATABASE TIDAK BISA DIAKSES" in down
    assert "Tidak bisa diakses selama: 3 menit" in down
    assert "dikirim langsung" in down

    recovered = render(
        NotificationRequest(
            kind=NotificationKind.DATABASE_RECOVERED,
            data={
                "database": "database",
                "down_since": (NOW - timedelta(minutes=10)).isoformat(),
                "recovered_at": NOW.isoformat(),
            },
        ),
        produced_at=NOW,
    )
    assert "DATABASE PULIH" in recovered
    assert "10 menit (14:10 s.d. 14:20 WIB)" in recovered


def test_backup_failure_lists_each_problem_and_escapes_errors() -> None:
    text = render(
        NotificationRequest(
            kind=NotificationKind.BACKUP_FAILED,
            data={
                "problems": [
                    {"job": "backup_full", "kind": "failed", "at": NOW.isoformat(), "error": "disk <full>"},
                    {"job": "backup_critical", "kind": "stale"},
                ],
                "last_success_at": (NOW - timedelta(days=2)).isoformat(),
            },
        ),
        produced_at=NOW,
    )
    assert "BACKUP BERMASALAH" in text
    assert "backup penuh mingguan gagal" in text
    assert "disk &lt;full&gt;" in text
    assert "Tidak ada backup harian yang berhasil" in text
    assert "07 Des 2026 14:20 WIB" in text


def test_health_report_shows_backup_status_and_host_pauses() -> None:
    text = render(
        NotificationRequest(
            kind=NotificationKind.SYSTEM_HEALTH_REPORT,
            data={
                "services": [{"name": "database", "up": True}],
                "host_pauses_24h": 2,
                "backup": {
                    "last_success": {"status": "succeeded", "at": NOW.isoformat(), "bytes": 2_200_000},
                    "latest": {
                        "backup_critical": {"status": "succeeded", "at": NOW.isoformat()},
                        "restore_test": {"status": "failed", "at": NOW.isoformat()},
                    },
                },
            },
        ),
        produced_at=NOW,
    )
    assert "database ✅" in text
    assert "Host berhenti sementara (tidur/pause): 2 kali" in text
    assert "Backup harian: 09 Des 2026 14:20 WIB" in text
    assert "uji restore 09 Des 2026 ❌" in text


def test_health_report_without_any_backup() -> None:
    text = render(
        NotificationRequest(kind=NotificationKind.SYSTEM_HEALTH_REPORT, data={"backup": {"latest": {}}}),
        produced_at=NOW,
    )
    assert "Backup harian: belum pernah berhasil ❌" in text

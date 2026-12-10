"""Bot messages: help, notices, /status, polling alerts, and the bot line of the daily report."""

from __future__ import annotations

from datetime import UTC, datetime

from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import render
from app.telegram.router import BOT_COMMANDS

NOW = datetime(2026, 12, 10, 7, 5, tzinfo=UTC)  # 14:05 WIB
COMMANDS = [list(command) for command in BOT_COMMANDS]


def text(kind: NotificationKind, **data: object) -> str:
    return render(NotificationRequest(kind=kind, data=data), produced_at=NOW)


def test_help_lists_the_commands_and_the_disclaimer() -> None:
    out = text(NotificationKind.REPLY_HELP, reason="help", commands=COMMANDS)
    assert "/status – Kesehatan sistem" in out  # noqa: RUF001 - en dash on purpose
    assert "/help – Bantuan" in out  # noqa: RUF001
    assert "Informasi, bukan saran." in out


def test_help_variants() -> None:
    assert "Halo!" in text(NotificationKind.REPLY_HELP, reason="start", commands=COMMANDS)
    assert "Kalimat itu belum bisa saya baca" in text(
        NotificationKind.REPLY_HELP, reason="free_text", commands=[]
    )
    unknown = text(NotificationKind.REPLY_HELP, reason="unknown_command", command="/<b>x", commands=[])
    assert "Perintah <code>/&lt;b&gt;x</code> belum dikenal." in unknown


def test_notices() -> None:
    assert "maksimal 30 per menit" in text(NotificationKind.REPLY_NOTICE, reason="rate_limited", limit=30)
    assert "Maksimal 1000 karakter" in text(NotificationKind.REPLY_NOTICE, reason="too_long", limit=1000)


def test_status_reply_is_the_health_report_with_the_time() -> None:
    out = text(
        NotificationKind.REPLY_STATUS,
        services=[{"name": "bot", "up": True}, {"name": "ingestor", "up": False}],
        bot_24h={"handled": 4, "rejected": 2},
    )
    assert out.startswith("🩺 <b>STATUS SISTEM</b> · 10 Des 2026 14:05 WIB")
    assert "• ingestor ❌ TIDAK AKTIF" in out
    assert "• Bot: 4 pesan dijawab · 2 ditolak" in out


def test_daily_report_shows_failed_updates_only_when_there_are_some() -> None:
    clean = text(NotificationKind.SYSTEM_HEALTH_REPORT, bot_24h={"handled": 1})
    assert "gagal diproses" not in clean
    failed = text(NotificationKind.SYSTEM_HEALTH_REPORT, bot_24h={"handled": 1, "failed": 2})
    assert "2 gagal diproses" in failed
    assert "Bot:" not in text(NotificationKind.SYSTEM_HEALTH_REPORT)


def test_polling_alerts() -> None:
    blocked = text(
        NotificationKind.BOT_POLLING_BLOCKED,
        detail="Conflict: terminated by other getUpdates request",
        webhook_host="",
        retry_s=300,
    )
    assert "BOT TIDAK BISA MENERIMA PERINTAH" in blocked
    assert "program lain" in blocked
    assert "tiap 5 menit" in blocked
    assert "/revoke" in blocked
    webhook = text(NotificationKind.BOT_POLLING_BLOCKED, detail="Conflict", webhook_host="hooks.example.com")
    assert "webhook aktif ke <code>hooks.example.com</code>" in webhook
    resumed = text(NotificationKind.BOT_POLLING_RESUMED, stable_s=900)
    assert "BOT MENERIMA PERINTAH LAGI" in resumed
    assert "15 menit tanpa konflik" in resumed
    assert "Polling Telegram berjalan lagi." in text(NotificationKind.BOT_POLLING_RESUMED)

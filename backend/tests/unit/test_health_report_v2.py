"""Report E (system health report) v2: the lane and source-availability lines appear only when
``report_e.extra_health_fields`` supplied their keys; without them the text is byte-identical to v1."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.report_e import LANES
from app.notifier.templates import LANE_TEXT, render

NOW = datetime(2026, 12, 9, 0, 0, tzinfo=UTC)  # 07:00 WIB
V1_DATA: dict[str, Any] = {
    "services": [{"name": "notifier", "up": True}, {"name": "news", "up": False}],
    "sources": [{"name": "binance.ws", "up": True}, {"name": "okx.rest", "up": False}],
    "starts_24h": 3,
    "unclean_stops_24h": 1,
    "events_24h": {"WARNING": 4, "ERROR": 1, "CRITICAL": 0},
    "notifications_24h": {"sent": 12, "failed": 1, "expired": 2},
    "dead_letters": 0,
    "host_pauses_24h": 1,
    "alerts_24h": {"SENT": 2, "SHADOW": 5, "SUPPRESSED": 7},
    "bot_24h": {"handled": 6, "rejected": 1},
    "db_size_bytes": 1_500_000_000,
    "redis_used_bytes": 12_000_000,
    "redis_max_bytes": 268_435_456,
    "backup": {
        "last_success": {"status": "succeeded", "at": "2026-12-08T19:30:00+00:00", "bytes": 2_200_000},
        "latest": {"backup_critical": {"status": "succeeded", "at": "2026-12-08T19:30:00+00:00"}},
    },
}
# Rendered by the template before the v2 lines existed (17 Dec 2026).
V1_TEXT = """\
🩺 <b>SYSTEM HEALTH REPORT</b> · 09 Des 2026

<b>Service</b>
• notifier ✅ aktif
• news ❌ TIDAK AKTIF

<b>Sumber data</b>
• binance.ws ✅ data mengalir
• okx.rest ❌ TIDAK ADA DATA BARU

<b>24 jam terakhir</b>
• Service start: 3 · berhenti dengan error: 1
• Event WARNING: 4 · ERROR: 1 · CRITICAL: 0
• Notifikasi terkirim: 12 · gagal: 1 · kedaluwarsa: 2
• Pesan di dead-letter: 0
• Host berhenti sementara (tidur/pause): 1 kali
• Alert pasar: terkirim 2 · shadow 5 · ditahan 7
• Bot: 6 pesan dijawab · 1 ditolak (pengirim tidak dikenal atau terlalu sering)

<b>Resource</b>
• Database: 1,4 GB
• Redis: 11,4 MB dari 256,0 MB
• Backup harian: 09 Des 2026 02:30 WIB (19:30 UTC), 2,1 MB ✅

Data Timestamp: 09 Des 2026 07:00 WIB (00:00 UTC)"""
LANES_24H = {"P0": 1, "P1": 4, "P2": 2, "digest": 3, "held": 5, "shadow": 9, "expired": 1}
AVAILABILITY_24H = [
    {"name": "binance.ws", "availability_pct": 100.0, "outages": 0},
    {"name": "okx.rest", "availability_pct": 99.31, "outages": 2},
    {"name": "<x>", "availability_pct": 87.5, "outages": 1},
]


def health(data: dict[str, Any]) -> str:
    return render(NotificationRequest(kind=NotificationKind.SYSTEM_HEALTH_REPORT, data=data), produced_at=NOW)


def test_without_the_v2_fields_the_report_is_unchanged() -> None:
    assert health(V1_DATA) == V1_TEXT
    assert health({**V1_DATA, "source_availability_24h": []}) == V1_TEXT


def test_v2_fields_add_their_lines_after_the_bot_line() -> None:
    data = {**V1_DATA, "notification_lanes_24h": LANES_24H, "source_availability_24h": AVAILABILITY_24H}
    bot = "• Bot: 6 pesan dijawab · 1 ditolak (pengirim tidak dikenal atau terlalu sering)\n"
    expected = V1_TEXT.replace(
        bot,
        bot
        + "• Jalur notifikasi: P0 1 · P1 4 · P2 2 · digest 3 · ditahan 5 · shadow 9 · kedaluwarsa 1\n"
        + "• Ketersediaan sumber: binance.ws 100% · okx.rest 99,31% (2 gangguan) · "
        + "&lt;x&gt; 87,5% (1 gangguan)\n",
    )
    assert health(data) == expected


def test_each_v2_field_is_shown_on_its_own() -> None:
    lanes_only = health({**V1_DATA, "notification_lanes_24h": dict.fromkeys(LANES, 0)})
    assert (
        "• Jalur notifikasi: P0 0 · P1 0 · P2 0 · digest 0 · ditahan 0 · shadow 0 · kedaluwarsa 0"
        in lanes_only
    )
    assert "Ketersediaan sumber" not in lanes_only
    sources_only = health({**V1_DATA, "source_availability_24h": AVAILABILITY_24H[:1]})
    assert "• Ketersediaan sumber: binance.ws 100%\n" in sources_only
    assert "Jalur notifikasi" not in sources_only


def test_every_lane_has_a_name() -> None:
    assert tuple(LANE_TEXT) == LANES

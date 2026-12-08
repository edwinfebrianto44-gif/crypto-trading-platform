"""Telegram message templates (HTML parse mode).

Every dynamic value goes through ``esc`` so text from services, exceptions or (later) news feeds cannot
inject markup. Messages are built from lines that are each valid HTML on their own, so a message that is
too long can be shortened by dropping whole lines without breaking the markup.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from app.core.timefmt import WIB, format_bytes, format_date_wib, format_duration, format_wib
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.telegram import MAX_MESSAGE_LENGTH

_TRUNCATED = "<i>… (pesan dipotong)</i>"

SERVICE_IMPACT = {
    "ingestor": "Pengumpulan data pasar, berita, dan komunitas terhenti sampai service pulih.",
    "analysis": "Analisis dan alert pasar terhenti sampai service pulih.",
}

SOURCE_DESCRIPTION = {"binance.ws": "Binance WebSocket, candle live"}
SOURCE_IMPACT = {
    "binance.ws": "Candle live dari Binance berhenti; analisis pasar memakai data yang tertunda.",
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def fit_lines(lines: list[str], limit: int = MAX_MESSAGE_LENGTH) -> str:
    text = "\n".join(lines)
    if len(text) <= limit:
        return text
    kept = list(lines)
    while kept and len("\n".join([*kept, _TRUNCATED])) > limit:
        kept.pop()
    return "\n".join([*kept, _TRUNCATED])


def _parse_time(value: Any) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        raise ValueError("timestamps in notification data must include a time zone")
    return moment


def _footer(produced_at: datetime) -> list[str]:
    return ["", f"Data Timestamp: {esc(format_wib(produced_at))}"]


def _status_icon(up: bool) -> str:
    return "✅" if up else "❌"


def _render_system_online(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    services = data.get("services", [])
    service_text = ", ".join(f"{esc(s['name'])} {_status_icon(bool(s['up']))}" for s in services) or "-"
    lines = [
        "🟢 <b>CRYPTO INTEL AKTIF</b>",
        f"Versi: {esc(data.get('version', '?'))}",
        f"Service dipantau: {service_text}",
    ]
    if "daily_report_hour_wib" in data:
        lines.append(f"Laporan kesehatan harian: {int(data['daily_report_hour_wib']):02d}:00 WIB")
    return lines + _footer(produced_at)


def _render_service_down(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    service = str(data["service"])
    down_since = _parse_time(data["down_since"])
    lines = [
        "⚠️ <b>SERVICE TIDAK AKTIF</b>",
        f"Service: <code>{esc(service)}</code>",
    ]
    if data.get("last_seen"):
        lines.append(f"Heartbeat terakhir: {esc(format_wib(_parse_time(data['last_seen'])))}")
    lines += [
        f"Tidak aktif selama: {esc(format_duration((produced_at - down_since).total_seconds()))}",
        f"Dampak: {esc(SERVICE_IMPACT.get(service, 'Fungsi service ini terhenti sampai pulih.'))}",
        "Jika prosesnya crash, Docker me-restart otomatis. Jika tidak pulih, periksa "
        f"<code>docker compose logs {esc(service)}</code>.",
    ]
    return lines + _footer(produced_at)


def _render_service_recovered(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    down_since = _parse_time(data["down_since"]).astimezone(WIB)
    recovered_at = _parse_time(data["recovered_at"]).astimezone(WIB)
    downtime = format_duration((recovered_at - down_since).total_seconds())
    return [
        "✅ <b>SERVICE PULIH</b>",
        f"Service: <code>{esc(data['service'])}</code>",
        f"Tidak aktif: {esc(downtime)} ({down_since:%H:%M} s.d. {recovered_at:%H:%M} WIB)",
        *_footer(produced_at),
    ]


def _render_data_source_down(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    source = str(data["source"])
    down_since = _parse_time(data["down_since"])
    lines = [
        "⚠️ <b>DATA SOURCE FAILURE</b>",
        f"Sumber: <code>{esc(source)}</code> ({esc(SOURCE_DESCRIPTION.get(source, 'sumber data'))})",
    ]
    if data.get("last_seen"):
        lines.append(f"Data terakhir: {esc(format_wib(_parse_time(data['last_seen'])))}")
    lines.append(
        f"Tidak ada data baru selama: {esc(format_duration((produced_at - down_since).total_seconds()))}"
    )
    if data.get("last_error"):
        lines.append(f"Error terakhir: <code>{esc(str(data['last_error'])[:300])}</code>")
    lines += [
        f"Dampak: {esc(SOURCE_IMPACT.get(source, 'Data dari sumber ini tertunda.'))}",
        "Tindakan otomatis: menyambung ulang dengan backoff; data yang terlewat diisi ulang dari REST "
        "setelah pulih.",
    ]
    return lines + _footer(produced_at)


def _render_data_source_recovered(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    down_since = _parse_time(data["down_since"]).astimezone(WIB)
    recovered_at = _parse_time(data["recovered_at"]).astimezone(WIB)
    downtime = format_duration((recovered_at - down_since).total_seconds())
    return [
        "✅ <b>DATA SOURCE PULIH</b>",
        f"Sumber: <code>{esc(data['source'])}</code>",
        f"Tanpa data baru: {esc(downtime)} ({down_since:%H:%M} s.d. {recovered_at:%H:%M} WIB)",
        "Candle yang terlewat diisi ulang otomatis dari REST.",
        *_footer(produced_at),
    ]


def _render_health_report(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    events = data.get("events_24h", {})
    notifications = data.get("notifications_24h", {})
    lines = [
        f"🩺 <b>SYSTEM HEALTH REPORT</b> · {esc(format_date_wib(produced_at))}",
        "",
        "<b>Service</b>",
    ]
    for service in data.get("services", []):
        status = "aktif" if service["up"] else "TIDAK AKTIF"
        lines.append(f"• {esc(service['name'])} {_status_icon(bool(service['up']))} {status}")
    if data.get("sources"):
        lines += ["", "<b>Sumber data</b>"]
        for source in data["sources"]:
            status = "data mengalir" if source["up"] else "TIDAK ADA DATA BARU"
            lines.append(f"• {esc(source['name'])} {_status_icon(bool(source['up']))} {status}")
    lines += [
        "",
        "<b>24 jam terakhir</b>",
        f"• Service start: {int(data.get('starts_24h', 0))} · berhenti dengan error: "
        f"{int(data.get('unclean_stops_24h', 0))}",
        f"• Event WARNING: {int(events.get('WARNING', 0))} · ERROR: {int(events.get('ERROR', 0))} · "
        f"CRITICAL: {int(events.get('CRITICAL', 0))}",
        f"• Notifikasi terkirim: {int(notifications.get('sent', 0))}"
        f" · gagal: {int(notifications.get('failed', 0))}"
        f" · kedaluwarsa: {int(notifications.get('expired', 0))}",
        f"• Pesan di dead-letter: {int(data.get('dead_letters', 0))}",
        "",
        "<b>Resource</b>",
        f"• Database: {esc(format_bytes(data.get('db_size_bytes', 0)))}",
        f"• Redis: {esc(format_bytes(data.get('redis_used_bytes', 0)))} dari "
        f"{esc(format_bytes(data.get('redis_max_bytes', 0)))}",
        f"• Backup: {esc(data.get('backup_status', 'belum dikonfigurasi'))}",
    ]
    return lines + _footer(produced_at)


def _render_test(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    lines = ["🧪 <b>PESAN UJI</b>", "Jalur notifikasi Telegram berfungsi."]
    if data.get("note"):
        lines.append(esc(data["note"]))
    return lines + _footer(produced_at)


_RENDERERS: dict[NotificationKind, Callable[[Mapping[str, Any], datetime], list[str]]] = {
    NotificationKind.SYSTEM_ONLINE: _render_system_online,
    NotificationKind.SERVICE_DOWN: _render_service_down,
    NotificationKind.SERVICE_RECOVERED: _render_service_recovered,
    NotificationKind.DATA_SOURCE_DOWN: _render_data_source_down,
    NotificationKind.DATA_SOURCE_RECOVERED: _render_data_source_recovered,
    NotificationKind.SYSTEM_HEALTH_REPORT: _render_health_report,
    NotificationKind.TEST: _render_test,
}


def render(request: NotificationRequest, *, produced_at: datetime) -> str:
    return fit_lines(_RENDERERS[request.kind](request.data, produced_at))

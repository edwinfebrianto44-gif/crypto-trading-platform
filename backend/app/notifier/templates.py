"""Telegram message templates (HTML parse mode).

Every dynamic value goes through ``esc`` so text from services, exceptions or (later) news feeds cannot
inject markup. Messages are built from lines that are each valid HTML on their own, so a message that is
too long can be shortened by dropping whole lines without breaking the markup.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from app.core.timefmt import WIB, format_bytes, format_date_wib, format_duration, format_wib
from app.notifier.analysis_templates import ANALYSIS_RENDERERS
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.paper_templates import PAPER_RENDERERS
from app.notifier.portfolio_templates import PORTFOLIO_RENDERERS
from app.notifier.telegram import MAX_MESSAGE_LENGTH

_TRUNCATED = "<i>… (pesan dipotong)</i>"
# Typographic symbols used on purpose in messages.
SIGMA = "σ"  # noqa: RUF001
TIMES = "×"  # noqa: RUF001
MINUS = "−"  # noqa: RUF001
DISCLAIMER = "ℹ️ Informasi ini merupakan pemantauan pasar, bukan instruksi transaksi."  # noqa: RUF001
TIMEFRAME_TEXT = {"5m": "5 menit", "15m": "15 menit", "1h": "1 jam", "4h": "4 jam"}
SEVERITY_ICON = {"MODERATE": "🟡", "HIGH": "🟠", "EXTREME": "🔴"}

SERVICE_IMPACT = {
    "ingestor": "Pengumpulan data pasar, berita, dan komunitas terhenti sampai service pulih.",
    "analysis": "Analisis dan alert pasar terhenti sampai service pulih.",
}

SOURCE_DESCRIPTION = {
    "binance.ws": "Binance WebSocket, candle live",
    "binance.book": "Binance WebSocket, order book",
    "binance.fx": "Binance REST, kurs USDT/IDR",
    "indodax.rest": "Indodax REST, candle pasangan IDR",
    "okx.rest": "OKX REST, harga pembanding",
    "coingecko": "CoinGecko, harga agregat",
}
_CROSS_CHECK_IMPACT = (
    "Cek silang harga Binance dengan sumber ini berhenti; "
    "alert pasar diberi catatan bila tidak ada pembanding."
)
SOURCE_IMPACT = {
    "binance.ws": "Candle live dari Binance berhenti; analisis pasar memakai data yang tertunda.",
    "binance.book": "Spread dan likuiditas order book tidak diperbarui; data candle tidak terpengaruh.",
    "binance.fx": "Kurs USDT/IDR tidak diperbarui; harga paper trading dalam rupiah tertunda.",
    "indodax.rest": "Candle pasangan IDR tidak diperbarui; data Binance tidak terpengaruh.",
    "okx.rest": _CROSS_CHECK_IMPACT,
    "coingecko": _CROSS_CHECK_IMPACT,
}
CROSS_CHECK_SOURCE = {"okx": "OKX", "coingecko": "CoinGecko"}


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


def format_number(value: float, decimals: int) -> str:
    """Indonesian style: ``47.842,68``."""
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def format_price(value: float) -> str:
    decimals = 2 if value >= 100 else 4 if value >= 1 else 6
    return format_number(value, decimals)


def _signed_pct(value: float) -> str:
    return ("+" if value >= 0 else MINUS) + format_number(abs(value), 2) + "%"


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


def _render_database_down(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    down_since = _parse_time(data["down_since"])
    lines = ["🛑 <b>DATABASE TIDAK BISA DIAKSES</b>"]
    if data.get("last_seen"):
        lines.append(f"Terakhir bisa diakses: {esc(format_wib(_parse_time(data['last_seen'])))}")
    lines += [
        f"Tidak bisa diakses selama: {esc(format_duration((produced_at - down_since).total_seconds()))}",
        "Dampak: data pasar dan transaksi tidak tersimpan; alert dan laporan tertahan sampai pulih. "
        "Alert sumber data ditahan karena penyebabnya database, bukan sumbernya.",
        "Pesan ini dikirim langsung karena antrean notifikasi memakai database.",
        "Periksa <code>docker compose ps timescaledb</code> dan "
        "<code>docker compose logs timescaledb</code>.",
    ]
    return lines + _footer(produced_at)


def _render_database_recovered(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    down_since = _parse_time(data["down_since"]).astimezone(WIB)
    recovered_at = _parse_time(data["recovered_at"]).astimezone(WIB)
    downtime = format_duration((recovered_at - down_since).total_seconds())
    return [
        "✅ <b>DATABASE PULIH</b>",
        f"Tidak bisa diakses: {esc(downtime)} ({down_since:%H:%M} s.d. {recovered_at:%H:%M} WIB)",
        "Pesan dan data yang tertahan diproses kembali.",
        *_footer(produced_at),
    ]


BACKUP_JOB_TEXT = {
    "backup_critical": "backup harian",
    "backup_premigrate": "backup sebelum migrasi",
    "backup_full": "backup penuh mingguan",
    "restore_test": "uji restore",
    "backup_offsite": "salinan terenkripsi",
    "backup_offsite_send": "kirim salinan ke Telegram",
}


def _render_backup_failed(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    lines = ["⚠️ <b>BACKUP BERMASALAH</b>"]
    for problem in data.get("problems", []):
        job = BACKUP_JOB_TEXT.get(str(problem.get("job")), str(problem.get("job")))
        if problem.get("kind") == "stale":
            lines.append(f"• Tidak ada {esc(job)} yang berhasil dalam batas waktu.")
        else:
            when = format_wib(_parse_time(problem["at"])) if problem.get("at") else "?"
            lines.append(f"• {esc(job)} gagal ({esc(when)})")
            if problem.get("error"):
                lines.append(f"  Error: <code>{esc(str(problem['error'])[:300])}</code>")
    last_ok = data.get("last_success_at")
    last_text = format_wib(_parse_time(last_ok)) if last_ok else "belum pernah"
    lines += [
        f"Backup harian sukses terakhir: {esc(last_text)}",
        "Data portofolio hanya aman bila backup berjalan. Periksa <code>docker compose logs backup</code>, "
        "lalu ulangi dengan <code>bash infrastructure/scripts/backup-now.sh</code>.",
    ]
    return lines + _footer(produced_at)


def _render_backup_recovered(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    lines = ["✅ <b>BACKUP KEMBALI NORMAL</b>"]
    if data.get("last_success_at"):
        size = f" ({esc(format_bytes(data['bytes']))})" if data.get("bytes") else ""
        lines.append(f"Backup harian sukses: {esc(format_wib(_parse_time(data['last_success_at'])))}{size}")
    return lines + _footer(produced_at)


def _backup_report_lines(backup: Mapping[str, Any] | None) -> list[str]:
    if not backup:
        return ["• Backup: belum ada data"]
    latest = backup.get("latest", {})
    last_ok = backup.get("last_success")
    if last_ok:
        icon = "✅" if latest.get("backup_critical", {}).get("status") != "failed" else "❌"
        size = f", {format_bytes(last_ok['bytes'])}" if last_ok.get("bytes") else ""
        daily = f"{format_wib(_parse_time(last_ok['at']))}{size} {icon}"
    else:
        daily = "belum pernah berhasil ❌"
    lines = [f"• Backup harian: {esc(daily)}"]
    others = []
    for job in ("backup_full", "restore_test", "backup_offsite_send"):
        run = latest.get(job)
        if run:
            mark = "✅" if run.get("status") == "succeeded" else "❌"
            others.append(f"{BACKUP_JOB_TEXT[job]} {format_date_wib(_parse_time(run['at']))} {mark}")
    if others:
        lines.append(f"• {esc(' · '.join(others))}")
    return lines


def _render_health_report(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    events = data.get("events_24h", {})
    notifications = data.get("notifications_24h", {})
    alerts = data.get("alerts_24h", {})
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
        f"• Host berhenti sementara (tidur/pause): {int(data.get('host_pauses_24h', 0))} kali",
        f"• Alert pasar: terkirim {int(alerts.get('SENT', 0))} · shadow {int(alerts.get('SHADOW', 0))}"
        f" · ditahan {int(alerts.get('SUPPRESSED', 0))}",
        *_bot_report_lines(data.get("bot_24h")),
        *_lane_report_lines(data.get("notification_lanes_24h")),
        *_availability_report_lines(data.get("source_availability_24h")),
        "",
        "<b>Resource</b>",
        f"• Database: {esc(format_bytes(data.get('db_size_bytes', 0)))}",
        f"• Redis: {esc(format_bytes(data.get('redis_used_bytes', 0)))} dari "
        f"{esc(format_bytes(data.get('redis_max_bytes', 0)))}",
        *_backup_report_lines(data.get("backup")),
    ]
    return lines + _footer(produced_at)


def _alert_group(data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Alerts in one message. Messages from before grouping (2026-12-08) carried a single alert inline."""
    if "alerts" in data:
        return list(data["alerts"])
    return [data]


def _alert_header(title: str, data: Mapping[str, Any]) -> list[str]:
    """Title and market line. The message holds every pair that triggered on the same candle."""
    alerts = _alert_group(data)
    severity = str(data["severity"])
    lines = [f"{SEVERITY_ICON.get(severity, '⚠')} <b>{esc(title)} · {esc(severity)}</b>"]
    first = alerts[0]
    exchange = str(first["metrics"].get("exchange", "")).capitalize()
    if len(alerts) == 1:
        escalated = first.get("confirmation", {}).get("escalated_from")
        if escalated:
            lines.append(f"<b>UPDATE:</b> naik dari {esc(escalated)}")
        pair = first["metrics"].get("pair", first["asset"])
        lines.append(f"Aset: {esc(pair)} ({esc(exchange)}) · Timeframe {esc(data['timeframe'])}")
    else:
        lines.append(
            f"Timeframe {esc(data['timeframe'])} ({esc(exchange)}) · {len(alerts)} aset pada candle yang sama"
        )
    return lines


def _alert_footer(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    candle = _parse_time(data["candle_open_time"])
    return [
        f"Candle: {esc(format_wib(candle))}",
        "",
        DISCLAIMER,
        f"Data Timestamp: {esc(format_wib(produced_at))}",
    ]


def _bullet(alert: Mapping[str, Any]) -> str:
    pair = alert["metrics"].get("pair", alert["asset"])
    escalated = alert.get("confirmation", {}).get("escalated_from")
    update = f" (naik dari {esc(escalated)})" if escalated else ""
    return f"• <b>{esc(pair)}</b> · {esc(alert['severity'])}{update}: "


def _deviation(check: Mapping[str, Any]) -> str:
    return _signed_pct(float(check["deviation_bps"]) / 100)


def _cross_check_line(confirmation: Mapping[str, Any]) -> str | None:
    """Full line for a single-pair message; None for messages decided before cross-checking existed."""
    cross = confirmation.get("cross_check")
    if cross is None:
        return None
    sources = cross.get("sources", {})
    if cross.get("divergent"):
        parts = [
            f"{CROSS_CHECK_SOURCE.get(name, name)} {_deviation(sources[name])} dari Binance "
            f"(ambang {format_number(float(sources[name]['threshold_bps']) / 100, 2)}%)"
            for name in cross["divergent"]
        ]
        lowered = cross.get("downgraded_from")
        note = f"; severity diturunkan dari {esc(lowered)}" if lowered else ""
        return f"⚠ <b>PRICE DIVERGENCE</b>: {esc(', '.join(parts))}{note}"
    if not sources:
        return "Cek silang: sumber pembanding tidak tersedia"
    parts = [
        f"{CROSS_CHECK_SOURCE.get(name, name)} {_deviation(check)}" for name, check in sorted(sources.items())
    ]
    return f"Cek silang: {esc(', '.join(parts))} dari Binance ✅"


def _cross_check_short(confirmation: Mapping[str, Any]) -> str:
    """Suffix for one pair in a grouped message."""
    cross = confirmation.get("cross_check")
    if cross is None:
        return ""
    if cross.get("divergent"):
        name = cross["divergent"][0]
        return f" · ⚠ divergen {esc(CROSS_CHECK_SOURCE.get(name, name))} {_deviation(cross['sources'][name])}"
    return " · cek silang ✅" if cross.get("sources") else " · tanpa pembanding"


def _price_confirmation(confirmation: Mapping[str, Any]) -> str | None:
    if confirmation.get("by") != "higher_timeframe":
        return None
    how = "ditutup searah" if confirmation.get("same_direction") else "masih menahan sebagian besar gerakan"
    return f"candle {esc(confirmation.get('timeframe'))} {how} ✅"


def _render_price_movement(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    alerts = _alert_group(data)
    timeframe = str(data["timeframe"])
    lines = _alert_header("PERGERAKAN HARGA SIGNIFIKAN", data)
    for alert in alerts:
        metrics = alert["metrics"]
        move = _signed_pct(float(metrics["move_pct"]))
        sigma = f"{format_number(abs(float(metrics['z'])), 1)}{SIGMA}"
        prices = f"{format_price(float(metrics['prev_close']))} → {format_price(float(metrics['close']))}"
        confirmed = _price_confirmation(alert.get("confirmation", {}))
        if len(alerts) == 1:
            period = TIMEFRAME_TEXT.get(timeframe, timeframe)
            lines += [
                f"Pergerakan: {move} dalam {esc(period)} ({sigma}; gerak tipikal per candle "
                f"{format_number(float(metrics['sigma_pct']), 2)}%)",
                f"Harga: {prices}",
            ]
            if confirmed:
                lines.append(f"Konfirmasi: {confirmed}")
            # R2: the cross-check recorded at the candle close (absent before cross-checking existed).
            cross = _cross_check_line(alert.get("confirmation", {}))
            if cross:
                lines.append(cross)
        else:
            lines.append(
                f"{_bullet(alert)}{move} ({sigma}), {prices}"
                + (f" · {confirmed}" if confirmed else "")
                + _cross_check_short(alert.get("confirmation", {}))
            )
    return lines + _alert_footer(data, produced_at)


def _volume_confirmation(confirmation: Mapping[str, Any]) -> str | None:
    if confirmation.get("by") == "price":
        return "harga ikut bergerak signifikan ✅"
    if confirmation.get("by") == "persistence":
        next_z = format_number(float(confirmation.get("next_z") or 0), 1)
        return f"volume tetap tinggi di candle berikutnya (z = {next_z}) ✅"
    return None


def _render_volume_anomaly(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    alerts = _alert_group(data)
    lines = _alert_header("ANOMALI VOLUME", data)
    for alert in alerts:
        metrics = alert["metrics"]
        ratio = metrics.get("ratio")
        ratio_text = f"{format_number(float(ratio), 1)}{TIMES} median" if ratio else "di atas median"
        z = format_number(float(metrics["z"]), 1)
        move = _signed_pct(float(metrics["move_pct"])) if metrics.get("move_pct") is not None else None
        confirmed = _volume_confirmation(alert.get("confirmation", {}))
        if len(alerts) == 1:
            lines.append(
                f"Volume: {format_number(float(metrics['volume']), 2)} {esc(alert['asset'])} = {ratio_text} "
                f"pada jam yang sama 8 minggu terakhir (z = {z}; {int(float(metrics['samples']))} sampel)"
            )
            if move is not None:
                price_z = metrics.get("price_z")
                sigma = f" ({format_number(abs(float(price_z)), 1)}{SIGMA})" if price_z is not None else ""
                lines.append(f"Harga candle ini: {move}{sigma}")
            if confirmed:
                lines.append(f"Konfirmasi: {confirmed}")
            cross = _cross_check_line(alert.get("confirmation", {}))
            if cross:
                lines.append(cross)
        else:
            price = f", harga {move}" if move is not None else ""
            suffix = _cross_check_short(alert.get("confirmation", {}))
            lines.append(f"{_bullet(alert)}volume {ratio_text} (z = {z}){price}{suffix}")
    if len(alerts) > 1:
        lines.append("Pembanding: candle pada jam yang sama dalam 8 minggu terakhir.")
    return lines + _alert_footer(data, produced_at)


def _render_test(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    lines = ["🧪 <b>PESAN UJI</b>", "Jalur notifikasi Telegram berfungsi."]
    if data.get("note"):
        lines.append(esc(data["note"]))
    return lines + _footer(produced_at)


TREND_TEXT = {"up": "naik", "down": "turun"}
SIGNALS_IN_TEST = (
    "🧪 Sinyal BELI/JUAL dari aturan kode masih diuji (paper trading 14 hari) dan belum dikirim. "
    "Pesan ini tidak berisi rekomendasi."
)


def _market_line(market: Mapping[str, Any]) -> str:
    parts = [f"• <b>{esc(market.get('asset'))}</b> ${esc(format_price(float(market['price'])))}"]
    change = market.get("change_24h_pct")
    parts.append(f"24 jam {esc(_signed_pct(float(change)))}" if change is not None else "24 jam -")
    rsi = market.get("rsi_4h")
    if rsi is not None:
        parts.append(f"RSI 4j {esc(format_number(float(rsi), 1))}")
    trend = TREND_TEXT.get(str(market.get("trend_4h")))
    if trend:
        parts.append(f"tren 4j {trend}")
    return " · ".join(parts)


def _clock_wib(value: Any) -> str:
    return f"{_parse_time(value).astimezone(WIB):%H:%M} WIB"


def _render_news_digest(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    lines = ["📊 <b>PANTAUAN KRIPTO</b>"]
    markets = [m for m in data.get("markets") or [] if isinstance(m, Mapping) and m.get("price")]
    if markets:
        lines += ["", "<b>Pasar</b> (Binance, USDT)"]
        lines += [_market_line(m) for m in markets]
        price_at = markets[0].get("price_at")
        indicators_at = markets[0].get("indicators_at")
        timing = []
        if price_at:
            timing.append(f"harga = penutupan candle 1 jam pukul {_clock_wib(price_at)}")
        if indicators_at:
            timing.append(f"RSI dan tren dari candle 4 jam yang tutup {_clock_wib(indicators_at)}")
        if timing:
            lines.append(esc("Waktu data: " + "; ".join(timing) + "."))
    fear_greed = data.get("fear_greed")
    if isinstance(fear_greed, Mapping) and fear_greed.get("value") is not None:
        lines.append(
            f"Fear &amp; Greed: {esc(fear_greed['value'])}/100 "
            f"({esc(fear_greed.get('classification') or '-')})"
        )
    summary = str(data.get("summary") or "").strip()
    headlines = [h for h in data.get("headlines") or [] if isinstance(h, Mapping)]
    if summary:
        lines += ["", "<b>Berita</b> (ringkasan Gemini dari judul berita)"]
        lines += [esc(line) for line in summary.splitlines() if line.strip()]
    elif headlines:
        lines += ["", "<b>Berita</b> (judul terbaru, tanpa ringkasan LLM)"]
        lines += [f"• {esc(h.get('title'))} ({esc(h.get('source'))})" for h in headlines]
    if markets:
        lines += ["", esc(SIGNALS_IN_TEST), DISCLAIMER]
    return lines + _footer(produced_at)


def _bot_report_lines(counts: Mapping[str, Any] | None) -> list[str]:
    if counts is None:
        return []
    handled = int(counts.get("handled", 0))
    rejected = int(counts.get("rejected", 0))
    failed = int(counts.get("failed", 0))
    line = f"• Bot: {handled} pesan dijawab · {rejected} ditolak (pengirim tidak dikenal atau terlalu sering)"
    return [line + (f" · {failed} gagal diproses" if failed else "")]


# Report E v2 lanes (``report_e.LANES``) in report order with their names.
LANE_TEXT = {
    "P0": "P0",
    "P1": "P1",
    "P2": "P2",
    "digest": "digest",
    "held": "ditahan",
    "shadow": "shadow",
    "expired": "kedaluwarsa",
}


def _lane_report_lines(lanes: Mapping[str, Any] | None) -> list[str]:
    """Report E v2 (``report_e.notification_lanes``); nothing when the key is absent."""
    if lanes is None:
        return []
    counts = " · ".join(f"{name} {int(lanes.get(key, 0))}" for key, name in LANE_TEXT.items())
    return [f"• Jalur notifikasi: {counts}"]


def _percent_text(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",") + "%"


def _availability_report_lines(sources: Sequence[Mapping[str, Any]] | None) -> list[str]:
    """Report E v2 (``report_e.source_availability``); nothing when the key is absent or empty."""
    if not sources:
        return []
    parts = []
    for source in sources:
        outages = int(source.get("outages") or 0)
        gaps = f" ({outages} gangguan)" if outages else ""
        pct = source.get("availability_pct")
        shown = _percent_text(float(pct)) if isinstance(pct, int | float) else "-"
        parts.append(f"{esc(source.get('name') or '?')} {shown}{gaps}")
    return [f"• Ketersediaan sumber: {' · '.join(parts)}"]


HELP_INTRO = {
    "start": "Halo! Bot ini memantau pasar kripto dan kesehatan sistem Anda.",
    "help": "Perintah yang bisa dipakai sekarang:",
    "free_text": "Kalimat itu belum bisa saya baca. Pakai salah satu perintah di bawah.",
}


def _render_reply_help(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    reason = str(data.get("reason") or "help")
    if reason == "unknown_command":
        intro = f"Perintah <code>{esc(data.get('command') or '?')}</code> belum dikenal."
    else:
        intro = esc(HELP_INTRO.get(reason, HELP_INTRO["help"]))
    lines = ["🤖 <b>CRYPTO INTEL</b>", intro, ""]
    for command in data.get("commands") or []:
        name, description = str(command[0]), str(command[1])
        lines.append(f"/{esc(name)} – {esc(description)}")  # noqa: RUF001 - en dash on purpose
    lines += [
        "",
        'Kalimat juga bisa, misalnya "saya membeli BTC Rp10.000"; bot meminta konfirmasi dulu.',
        "Tambahkan <code>sim</code> untuk portofolio simulasi.",
        "Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda.",
    ]
    return lines


def _render_reply_status(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    lines = _render_health_report(data, produced_at)
    lines[0] = f"🩺 <b>STATUS SISTEM</b> · {esc(format_wib(produced_at, with_utc=False))}"
    return lines


def _render_reply_notice(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    reason = str(data.get("reason") or "")
    limit = int(data.get("limit") or 0)
    if reason == "rate_limited":
        return [
            f"⏳ Terlalu banyak pesan: maksimal {limit} per menit. "
            "Pesan berikutnya diabaikan sampai menit ini lewat."
        ]
    if reason == "too_long":
        return [f"✂️ Pesan terlalu panjang. Maksimal {limit} karakter."]
    if reason == "watchlist_off":
        return [
            "Perintah /watchlist belum aktif. Daftar pantauan memakai <code>config/watchlist.yaml</code>."
        ]
    return ["Pesan diterima, tetapi tidak diproses."]


def _render_bot_polling_blocked(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    retry_min = max(1, round(float(data.get("retry_s") or 300) / 60))
    webhook = data.get("webhook_host")
    cause = (
        f"Ada webhook aktif ke <code>{esc(webhook)}</code> pada token bot ini."
        if webhook
        else "Ada program lain yang menerima pesan dengan token bot ini."
    )
    lines = [
        "⚠ <b>BOT TIDAK BISA MENERIMA PERINTAH</b>",
        f"Telegram menolak polling (HTTP 409): {esc(str(data.get('detail') or '-')[:200])}",
        cause,
        "Dampak: perintah tidak dijawab. Alert dan laporan tetap terkirim.",
        f"Dicoba lagi tiap {retry_min} menit. Pastikan hanya satu mesin menjalankan service bot "
        "dengan token ini. Bila Anda tidak menjalankan program lain, cabut token lewat @BotFather "
        "(/revoke) dan isi token baru di .env.",
    ]
    return lines + _footer(produced_at)


def _render_bot_polling_resumed(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    stable_s = data.get("stable_s")
    detail = (
        f"Polling Telegram berjalan lagi, {max(1, round(float(stable_s) / 60))} menit tanpa konflik."
        if stable_s
        else "Polling Telegram berjalan lagi."
    )
    return ["✅ <b>BOT MENERIMA PERINTAH LAGI</b>", detail, *_footer(produced_at)]


_RENDERERS: dict[NotificationKind, Callable[[Mapping[str, Any], datetime], list[str]]] = {
    NotificationKind.SYSTEM_ONLINE: _render_system_online,
    NotificationKind.SERVICE_DOWN: _render_service_down,
    NotificationKind.SERVICE_RECOVERED: _render_service_recovered,
    NotificationKind.DATA_SOURCE_DOWN: _render_data_source_down,
    NotificationKind.DATA_SOURCE_RECOVERED: _render_data_source_recovered,
    NotificationKind.SYSTEM_HEALTH_REPORT: _render_health_report,
    NotificationKind.PRICE_MOVEMENT: _render_price_movement,
    NotificationKind.VOLUME_ANOMALY: _render_volume_anomaly,
    NotificationKind.TEST: _render_test,
    NotificationKind.DATABASE_DOWN: _render_database_down,
    NotificationKind.DATABASE_RECOVERED: _render_database_recovered,
    NotificationKind.BACKUP_FAILED: _render_backup_failed,
    NotificationKind.BACKUP_RECOVERED: _render_backup_recovered,
    NotificationKind.NEWS_DIGEST: _render_news_digest,
    NotificationKind.REPLY_HELP: _render_reply_help,
    NotificationKind.REPLY_STATUS: _render_reply_status,
    NotificationKind.REPLY_NOTICE: _render_reply_notice,
    NotificationKind.BOT_POLLING_BLOCKED: _render_bot_polling_blocked,
    NotificationKind.BOT_POLLING_RESUMED: _render_bot_polling_resumed,
    **PORTFOLIO_RENDERERS,
    **PAPER_RENDERERS,
    **ANALYSIS_RENDERERS,
}


def render(request: NotificationRequest, *, produced_at: datetime) -> str:
    return fit_lines(_RENDERERS[request.kind](request.data, produced_at))

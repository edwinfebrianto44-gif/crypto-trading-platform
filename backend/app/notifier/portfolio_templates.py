"""Replies to portfolio commands (docs/upgrade/TELEGRAM_COMMAND_DESIGN.md §6, docs/PORTFOLIO.md).

Amounts arrive as decimal strings. Rupiah is shown rounded to whole rupiah (``Rp10.000``); quantities keep up
to 10 decimals (``0,000003335``). Unknown values are written as unknown, never guessed.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from app.core.timefmt import format_duration, format_wib
from app.notifier.contracts import DetailContext
from app.notifier.messages import NotificationKind

MINUS = "−"  # noqa: RUF001 - typographic minus on purpose
INFO = "ℹ️"  # noqa: RUF001 - information emoji on purpose
TIMES = "×"  # noqa: RUF001 - multiplication sign on purpose
ARROW = "→"
REFERENCES_NOTE = f"IDX = Indodax, BUSD = Binance USDT {TIMES} USDT/IDR. Informasi, bukan saran."
STATUS_REAL = "Status: NYATA (dieksekusi manual di Ajaib)"
STATUS_SIMULATION = "Status: SIMULASI"
TX_STATUS = {"complete": "lengkap", "incomplete": "belum lengkap", "voided": "void"}
SIDE = {"buy": "beli", "sell": "jual"}
FIELD = {"qty": "jumlah", "harga": "harga", "fee": "fee", "terima": "uang diterima"}
USAGE = {
    "beli": "/beli ASET MODAL [qty=] [harga=] [fee=] [waktu=] [catatan=] [sim]\nContoh: /beli BTC 10000",
    "jual": "/jual ASET JUMLAH|PERSEN|semua [terima=] [harga=] [fee=] [waktu=] [sim]\n"
    "Contoh: /jual BTC 50% terima=6000",
    "lengkapi": "/lengkapi ID qty=... | harga=... | fee=... | terima=...\n"
    "Contoh: /lengkapi 12 qty=0,00000667",
    "hapus_transaksi": "/hapus_transaksi ID\nContoh: /hapus_transaksi 12",
    "riwayat": "/riwayat [ASET] [jumlah] [sim]\nContoh: /riwayat BTC 20",
    "catat": "/catat ASET teks\nContoh: /catat BTC tetap hold sampai support 1,45 M",
    "modal": "/modal [sim]",
    "portfolio": "/portfolio [sim]",
    "profit": "/profit [sim]",
    "detail": "/detail ASET\nContoh: /detail BTC",
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _group(whole: str) -> str:
    return f"{int(whole):,}".replace(",", ".")


def idr(value: Any, *, signed: bool = False) -> str:
    """``Rp10.000``; signed: ``+Rp1.000``, or the minus sign for losses."""
    amount = _dec(value)
    if amount is None:
        return "belum diketahui"
    rounded = amount.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    sign = ("+" if rounded >= 0 else MINUS) if signed else (MINUS if rounded < 0 else "")
    return f"{sign}Rp{_group(str(abs(rounded)))}"


def price(value: Any) -> str:
    """Execution or average price: whole rupiah from Rp1.000, otherwise decimals (``Rp0,001234``)."""
    amount = _dec(value)
    if amount is None:
        return "belum diketahui"
    if amount >= 1000:
        return idr(amount)
    text = format(amount.quantize(Decimal("1e-10"), rounding=ROUND_HALF_EVEN).normalize(), "f")
    whole, _, frac = text.partition(".")
    return f"Rp{_group(whole)}" + (f",{frac}" if frac else "")


def qty(value: Any) -> str:
    """``0,00000667``: up to 10 decimals, thousands with dots."""
    amount = _dec(value)
    if amount is None:
        return "belum diketahui"
    if amount >= Decimal("1e-10"):
        amount = amount.quantize(Decimal("1e-10"), rounding=ROUND_HALF_EVEN)
    text = format(amount.normalize(), "f")
    whole, _, frac = text.partition(".")
    return _group(whole) + (f",{frac}" if frac else "")


def pct(value: Any, *, decimals: int = 1) -> str:
    amount = _dec(value)
    if amount is None:
        return "belum diketahui"
    rounded = amount.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    sign = "+" if rounded >= 0 else MINUS
    return f"{sign}{abs(rounded)}%".replace(".", ",")


def _when(value: Any) -> str:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return format_wib(moment, with_utc=False)


def _status_line(portfolio: Any) -> str:
    return STATUS_SIMULATION if portfolio == "simulasi" else STATUS_REAL


def _amount_sold(tx: Mapping[str, Any]) -> str:
    fraction = _dec(tx.get("sell_fraction"))
    if fraction is not None:
        return "semua posisi" if fraction >= 1 else f"{qty(fraction * 100)}% posisi"
    return f"{qty(tx.get('quantity'))} {esc(tx.get('asset'))}"


def _position_parts(position: Mapping[str, Any]) -> str | None:
    """``modal Rp5.000 · jumlah 0,000003335 BTC · rata-rata Rp1.499.250.375``; None when closed."""
    if position.get("status") == "closed":
        return None
    asset = esc(position.get("asset"))
    parts = [f"modal {idr(position.get('cost_basis_idr'))}"]
    if position.get("quantity") is None:
        parts.append("jumlah menunggu input")
    else:
        estimate = " (perkiraan)" if position.get("quantity_estimated") else ""
        parts.append(f"jumlah {qty(position['quantity'])} {asset}{estimate}")
        if position.get("avg_cost_idr") is not None:
            parts.append(f"rata-rata {price(position['avg_cost_idr'])}{estimate}")
    return " · ".join(parts)


def _position_line(position: Mapping[str, Any]) -> str:
    parts = _position_parts(position)
    asset = esc(position.get("asset"))
    return f"Posisi {asset}: " + (parts or "tidak ada (sudah ditutup)")


def _cancelled_question(data: Mapping[str, Any]) -> list[str]:
    seqs = [int(s) for s in data.get("cancelled_question") or [] if s]
    if not seqs:
        return []
    ids = ", ".join(f"#{s}" for s in seqs)
    notice = f"Pertanyaan jumlah untuk {ids} dibatalkan. Lengkapi nanti dengan /lengkapi {seqs[0]} qty=..."
    return ["", f"{INFO} {notice}"]


def _render_recorded(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    tx = data["tx"]
    position = data["position"]
    asset = esc(tx["asset"])
    if tx["side"] == "sell":
        return _render_sale(data, tx, position) + _cancelled_question(data)
    lines = [
        "✅ <b>TRANSAKSI BERHASIL DICATAT</b>",
        f"Aset: {asset}",
        f"Modal: {idr(tx['cash_idr'])}",
        _status_line(data.get("portfolio")),
    ]
    extras = []
    if tx.get("price_idr") is not None:
        extras.append(f"harga eksekusi {price(tx['price_idr'])}")
    if tx.get("fee_idr") is not None:
        extras.append(f"fee {idr(tx['fee_idr'])}")
    if extras:
        lines.append("Rincian: " + " · ".join(extras))
    if not data.get("known_asset", True):
        lines.append(
            f"⚠️ Aset {asset} belum dikenal: harga referensi tidak tersedia. Salah ketik? Tekan Batalkan."
        )
    quantity = position.get("quantity")
    if quantity is None:
        amount_line = "menunggu input kuantitas atau harga eksekusi"
    elif position.get("quantity_estimated"):
        amount_line = f"{qty(quantity)} {asset} (perkiraan dari harga, fee belum diketahui)"
    else:
        amount_line = f"{qty(quantity)} {asset}"
    average = position.get("avg_cost_idr")
    if quantity is None or average is None:
        average_line = "belum lengkap"
    else:
        average_line = price(average) + (" (perkiraan)" if position.get("quantity_estimated") else "")
    lines += [
        "",
        "<b>CATATAN POSISI</b>",
        f"Tanggal: {_when(tx['executed_at'])}",
        f"ID transaksi: #{tx['seq']}",
        "",
        "Portfolio Memory:",
        f"- {asset}: {idr(position.get('cost_basis_idr'))}",
        f"- Jumlah aset: {amount_line}",
        f"- Harga rata-rata: {average_line}",
        "",
        "Catatan berhasil disimpan.",
    ]
    if data.get("note"):
        lines.append(f"Catatan: {esc(data['note'])}")
    if data.get("asks_quantity"):
        lines.append(
            f"Balas dengan jumlah {asset} yang diterima (lihat rincian order di Ajaib), contoh: 0,00000667"
        )
    return lines + _cancelled_question(data)


def _render_sale(data: Mapping[str, Any], tx: Mapping[str, Any], position: Mapping[str, Any]) -> list[str]:
    asset = esc(tx["asset"])
    received = idr(tx["cash_idr"]) if tx.get("cash_idr") is not None else "menunggu input"
    lines = [
        f"✅ <b>PENJUALAN BERHASIL DICATAT</b> · #{tx['seq']}",
        f"Aset: {asset} · Dijual: {_amount_sold(tx)} · Uang diterima: {received}",
        _status_line(data.get("portfolio")),
    ]
    sale = data.get("sale") or {}
    if sale.get("realized_idr") is not None:
        percent = f" ({pct(sale['realized_pct'])})" if sale.get("realized_pct") is not None else ""
        lines.append(f"P/L terealisasi transaksi ini: {idr(sale['realized_idr'], signed=True)}{percent}")
    else:
        lines.append("P/L terealisasi transaksi ini: belum bisa dihitung (uang diterima menunggu input)")
    remaining = _position_parts(position)
    lines.append(
        f"Sisa posisi: {remaining}" if remaining else f"Sisa posisi: tidak ada, posisi {asset} ditutup"
    )
    if tx.get("fee_idr") is not None:
        lines.append(f"Fee/pajak: fee {idr(tx['fee_idr'])} tercatat, sudah termasuk dalam uang diterima")
    else:
        lines.append("Fee/pajak: sudah termasuk dalam uang diterima (rincian belum diketahui)")
    if tx.get("cash_idr") is None:
        lines.append(f"Lengkapi uang diterima: /lengkapi {tx['seq']} terima=...")
    return lines


def _render_confirm(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    minutes = int(data.get("expires_minutes") or 10)
    if data.get("action") == "void":
        tx = data["tx"]
        before, after = data["before"], data["after"]
        return [
            f"🗑️ <b>VOID TRANSAKSI #{tx['seq']}?</b>",
            _history_line(tx),
            f"Dampak: modal {esc(tx['asset'])} {idr(before.get('cost_basis_idr'))} {ARROW} "
            f"{idr(after.get('cost_basis_idr'))} · jumlah {qty(before.get('quantity'))} {ARROW} "
            f"{qty(after.get('quantity'))}",
            f"Transaksi tetap tersimpan sebagai jejak. Tombol berlaku {minutes} menit.",
        ]
    trade = data["trade"]
    asset = esc(trade["asset"])
    if trade["side"] == "buy":
        reading = f"beli {asset} · modal {idr(trade.get('cash_idr'))}"
        if trade.get("quantity"):
            reading += f" · jumlah {qty(trade['quantity'])} {asset}"
    else:
        fraction = _dec(trade.get("sell_fraction"))
        if fraction is not None:
            amount = "semua posisi" if fraction >= 1 else f"{qty(fraction * 100)}% posisi"
        else:
            amount = f"{qty(trade.get('quantity'))} {asset}"
        received = idr(trade["cash_idr"]) if trade.get("cash_idr") else "menunggu input"
        reading = f"jual {asset} · {amount} · uang diterima {received}"
    if trade.get("price_idr"):
        reading += f" · harga {price(trade['price_idr'])}"
    lines = [
        "📝 <b>KONFIRMASI TRANSAKSI</b>",
        f"Saya membaca: {reading}",
        f"Portofolio: {esc(trade.get('portfolio') or 'utama')}",
    ]
    if trade.get("executed_at"):
        lines.append(f"Tanggal: {_when(trade['executed_at'])}")
    if not data.get("known_asset", True):
        lines.append(f"⚠️ Aset {asset} belum dikenal: harga referensi tidak tersedia.")
    lines.append(f"Benar? Tekan ✅ Konfirmasi dalam {minutes} menit. Sebelum itu tidak ada yang dicatat.")
    return lines


def _render_done(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    action = data.get("action")
    seq = data.get("seq")
    position = data.get("position")
    position_lines = [_position_line(position)] if position else []
    if action == "undone":
        return [f"↩️ Transaksi #{seq} dibatalkan (di-void). Posisi dihitung ulang.", *position_lines]
    if action == "voided":
        return [f"🗑️ Transaksi #{seq} di-void. Posisi dihitung ulang.", *position_lines]
    if action == "void_cancelled":
        return [f"Dibatalkan. Transaksi #{seq} tetap tercatat."]
    if action == "record_cancelled":
        return ["❌ Dibatalkan. Tidak ada yang dicatat."]
    if action == "question_skipped":
        return [f"Pertanyaan dilewati. Lengkapi kapan saja: /lengkapi {seq} qty=..."]
    if action == "completed":
        lines = [f"✅ <b>Transaksi #{seq} dilengkapi</b>"]
        for change in data.get("changes") or []:
            name = FIELD.get(str(change.get("field")), str(change.get("field")))
            old = change.get("old")
            old_text = "menunggu input" if old is None else _change_value(change["field"], old)
            lines.append(f"{esc(name)}: {old_text} {ARROW} {_change_value(change['field'], change['new'])}")
        return lines + position_lines
    if action == "note_saved":
        return [f"📝 Catatan disimpan untuk {esc(data.get('asset'))}"]
    if action == "expired":
        return ["Tombol ini sudah kedaluwarsa. Tidak ada yang diubah."]
    return ["Tombol ini sudah tidak berlaku. Tidak ada yang diubah."]


def _change_value(field: Any, value: Any) -> str:
    if field == "qty":
        return qty(value)
    if field == "harga":
        return price(value)
    return idr(value)


def _readings(data: Mapping[str, Any]) -> str:
    readings = data.get("readings") or []
    if data.get("kind") == "quantity":
        return " atau ".join(qty(r) for r in readings)
    return " atau ".join(price(r) for r in readings)


def _render_problem(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    reason = str(data.get("reason") or "")
    command = str(data.get("command") or "")
    usage = USAGE.get(command)
    seq = data.get("seq")
    value = esc(data.get("value") or "")
    texts: dict[str, str] = {
        "ambiguous_number": f"Angka <code>{esc(data.get('text') or '')}</code> bisa berarti "
        f"{_readings(data)}. Kirim ulang dengan angka yang jelas, misalnya 1,5jt atau 1500000 untuk rupiah.",
        "ask_sell_amount": f"Berapa {esc(data.get('asset') or '')} yang dijual? Kirim misalnya: "
        f"/jual {esc(data.get('asset') or 'BTC')} 50% terima=6000, atau semua terima=12500.",
        "ask_buy_amount": f"Berapa modal pembelian {esc(data.get('asset') or '')}? "
        f"Kirim misalnya: /beli {esc(data.get('asset') or 'BTC')} 10000",
        "text_unclear": "Kalimat itu belum bisa saya baca dengan pasti. Pakai perintah, misalnya "
        "/beli BTC 10000 atau /jual BTC 50% terima=6000.",
        "usage": "Format perintah belum sesuai.",
        "invalid_asset": f"Aset <code>{value}</code> tidak valid. Pakai simbol 2-10 huruf/angka, "
        "misalnya BTC.",
        "invalid_amount": f"Jumlah <code>{value}</code> tidak bisa dibaca.",
        "invalid_value": f"Nilai <code>{esc(data.get('option') or '')}={value}</code> tidak bisa dibaca.",
        "unknown_option": f"Opsi <code>{esc(data.get('option') or '')}=</code> tidak dikenal untuk "
        "perintah ini.",
        "duplicate_option": f"Opsi <code>{esc(data.get('option') or '')}=</code> ditulis dua kali.",
        "invalid_time": f"Waktu <code>{value}</code> tidak valid. Tulis tanggal dengan jamnya (WIB), contoh: "
        "14:05, 09/12_14:05, 09/12/2026_14:05, kemarin@20:00. Tidak boleh sesudah pesan dikirim.",
        "invalid_id": "ID transaksi tidak valid. Lihat ID di /riwayat.",
        "unknown_transaction": f"Transaksi #{seq} tidak ditemukan. Lihat ID di /riwayat.",
        "already_voided": f"Transaksi #{seq} sudah di-void.",
        "exceeds_balance": f"❌ Ditolak: jumlah jual {qty(data.get('requested'))} melebihi saldo tercatat "
        f"{qty(data.get('balance'))}.",
        "no_position": "❌ Ditolak: tidak ada saldo aset ini yang tercatat pada waktu penjualan itu.",
        "amount_out_of_range": f"❌ Angka <code>{value}</code> terlalu besar atau terlalu kecil "
        "untuk dicatat. Tidak ada yang disimpan.",
        "quantity_estimated": "❌ Ditolak: jumlah aset di posisi ini masih perkiraan dari harga, jadi "
        "penjualan per jumlah tidak bisa dicek. Jual dengan persen (misalnya 50% atau semua), atau isi "
        "jumlah asli pembelian dulu dengan /lengkapi.",
        "quantity_unknown": "❌ Ditolak: jumlah aset di posisi ini belum diketahui, jadi penjualan "
        "per jumlah tidak bisa dicek. Jual dengan persen (misalnya 50% atau semua), atau lengkapi "
        "jumlah pembelian dulu dengan /lengkapi.",
        "already_set": f"Kolom {esc(FIELD.get(str(data.get('field')), data.get('field')))} transaksi #{seq} "
        f"sudah terisi dan tidak bisa ditimpa. Untuk koreksi: /hapus_transaksi {seq}, lalu catat ulang.",
        "not_applicable": f"Kolom {esc(FIELD.get(str(data.get('field')), data.get('field')))} tidak berlaku "
        f"untuk transaksi #{seq}.",
        "void_blocked": f"❌ Transaksi #{seq} tidak bisa di-void: penjualan sesudahnya bergantung padanya. "
        "Void penjualan itu dulu.",
    }
    lines = [texts.get(reason, "Perintah tidak bisa diproses.")]
    if usage and reason in ("usage", "invalid_amount", "unknown_option", "invalid_value", "invalid_asset"):
        lines += [
            "",
            *[
                f"<code>{esc(line)}</code>" if i == 0 else esc(line)
                for i, line in enumerate(usage.split("\n"))
            ],
        ]
    return lines


def _history_line(tx: Mapping[str, Any]) -> str:
    asset = esc(tx["asset"])
    parts = [f"#{tx['seq']}", _when(tx["executed_at"]), f"{SIDE.get(tx['side'], tx['side'])} {asset}"]
    if tx["side"] == "buy":
        parts.append(idr(tx.get("cash_idr")))
        if tx.get("quantity") is not None:
            estimate = " (perkiraan)" if tx.get("quantity_source") == "estimated_from_price" else ""
            parts.append(f"{qty(tx['quantity'])} {asset}{estimate}")
    else:
        parts.append(_amount_sold(tx))
        parts.append(
            f"terima {idr(tx['cash_idr'])}" if tx.get("cash_idr") is not None else "terima menunggu input"
        )
    parts.append(TX_STATUS.get(str(tx.get("status")), str(tx.get("status"))))
    return " · ".join(parts)


def _render_history(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    scope = esc(data.get("portfolio") or "utama") + (f" · {esc(data['asset'])}" if data.get("asset") else "")
    lines = [f"🧾 <b>RIWAYAT TRANSAKSI</b> · {scope}"]
    rows = data.get("rows") or []
    if not rows:
        return [*lines, "Belum ada transaksi."]
    lines += [_history_line(row) for row in rows]
    incomplete = [row["seq"] for row in rows if row.get("status") == "incomplete"]
    if incomplete:
        lines += [
            "",
            f"Belum lengkap: {', '.join(f'#{s}' for s in incomplete)}. Lengkapi dengan /lengkapi ID ...",
        ]
    return lines


TITLES = {"modal": "💰 <b>MODAL</b>", "portfolio": "💼 <b>PORTOFOLIO</b>", "profit": "📈 <b>PROFIT</b>"}


def _render_positions(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    view = str(data.get("view") or "modal")
    code = esc(data.get("portfolio") or "utama")
    positions = list(data.get("positions") or [])
    if view == "detail":
        return _render_detail(data, positions, produced_at)
    lines = [f"{TITLES.get(view, TITLES['modal'])} · {code} · {format_wib(produced_at, with_utc=False)}"]
    open_positions = [p for p in positions if p.get("status") == "open"]
    if view in ("modal", "portfolio"):
        costs = [_dec(p.get("cost_basis_idr")) for p in open_positions]
        total = (
            None if any(c is None for c in costs) else sum((c for c in costs if c is not None), Decimal(0))
        )
        lines.append(f"Modal terbuka: {idr(total) if open_positions else 'Rp0'}")
        if not open_positions:
            lines.append("Belum ada posisi terbuka.")
        elif view == "modal":
            # /portfolio lists the positions together with their value (_value_summary).
            lines += [f"• {esc(p['asset'])} · {_position_parts(p)}" for p in open_positions]
    if view in ("modal", "profit"):
        bought = sum((_dec(p.get("total_bought_idr")) or Decimal(0) for p in positions), Decimal(0))
        sold = sum((_dec(p.get("total_sold_idr")) or Decimal(0) for p in positions), Decimal(0))
        if view == "modal":
            lines.append(
                f"Uang keluar (beli): {idr(bought)} · uang masuk (jual): {idr(sold)} · "
                f"selisih kas: {idr(sold - bought, signed=True)}"
            )
    valuations: Mapping[str, Any] = data.get("valuations") or {}
    if view == "portfolio" and open_positions:
        lines += _value_summary(open_positions, valuations, data)
    realized = [_dec(p.get("realized_pnl_idr")) for p in positions]
    if view == "profit":
        for p in positions:
            lines.append(_profit_line(p, valuations.get(p["asset"])))
        if not positions:
            lines.append("Belum ada transaksi.")
    if positions:
        known = [r for r in realized if r is not None]
        total_realized = idr(sum(known, Decimal(0)), signed=True)
        suffix = " (sebagian belum bisa dihitung)" if len(known) < len(realized) else ""
        lines.append(f"P/L terealisasi: {total_realized}{suffix}")
    if view in ("portfolio", "profit") and open_positions:
        lines += _price_footer(open_positions, valuations, data)
    incomplete = sum(int(p.get("incomplete") or 0) for p in positions)
    if incomplete:
        lines.append(
            f"Data belum lengkap: {incomplete} transaksi. Lihat /riwayat dan lengkapi dengan /lengkapi."
        )
    return lines


def _age(seconds: Any) -> str:
    return format_duration(float(seconds or 0))


def _primary(valuation: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if not valuation or not valuation.get("primary"):
        return None
    prices: Mapping[str, Any] = valuation.get("prices") or {}
    return prices.get(str(valuation["primary"]))


def _price_text(price_data: Mapping[str, Any]) -> str:
    state = "basi, umur" if price_data.get("stale") else "umur"
    return (
        f"{esc(price_data['ref'])} {price(price_data['price_idr'])} ({state} {_age(price_data.get('age_s'))})"
    )


def _value_text(valuation: Mapping[str, Any] | None, position: Mapping[str, Any]) -> str:
    """``nilai Rp10.238 (+2,4%) · IDX Rp1.535.000.000 (umur 35 detik)`` or why there is no value."""
    primary = _primary(valuation)
    if primary is None:
        return "harga tidak tersedia"
    if valuation is None or valuation.get("value_idr") is None:
        return f"nilai belum bisa dihitung (jumlah belum diisi) · {_price_text(primary)}"
    estimate = " perkiraan" if valuation.get("estimated") else ""
    change = f" ({pct(valuation['unrealized_pct'])})" if valuation.get("unrealized_pct") is not None else ""
    return f"nilai{estimate} {idr(valuation['value_idr'])}{change} · {_price_text(primary)}"


def _value_summary(
    open_positions: list[Any], valuations: Mapping[str, Any], data: Mapping[str, Any]
) -> list[str]:
    valued = [(p, valuations.get(p["asset"])) for p in open_positions]
    values = [v for _, v in valued if v and v.get("value_idr") is not None]
    lines = [f"• {esc(p['asset'])} · {_position_parts(p)} · {_value_text(v, p)}" for p, v in valued]
    if not values:
        return ["Nilai pasar: belum bisa dihitung untuk posisi mana pun.", *lines]
    total = sum((Decimal(v["value_idr"]) for v in values), Decimal(0))
    unrealized = sum((Decimal(v["unrealized_idr"]) for v in values if v.get("unrealized_idr")), Decimal(0))
    exit_pnl = sum((Decimal(v["exit_pnl_idr"]) for v in values if v.get("exit_pnl_idr")), Decimal(0))
    cost = sum(
        (Decimal(v["value_idr"]) - Decimal(v["unrealized_idr"]) for v in values if v.get("unrealized_idr")),
        Decimal(0),
    )
    share = f" ({pct(unrealized / cost * 100)})" if cost else ""
    partial = "" if len(values) == len(open_positions) else " (hanya aset yang bisa dinilai)"
    costs = data.get("assumptions") or {}

    def percent(key: str, default: float) -> str:
        return qty(Decimal(str(costs.get(key, default))) * 100) + "%"

    fee, tax, slip = percent("fee", 0.003), percent("sell_tax", 0.0021), percent("slippage", 0.001)
    assumption = f"fee {fee} + PPh {tax} + slippage {slip}"
    return [
        f"Nilai pasar{partial}: {idr(total)} · P/L belum terealisasi: {idr(unrealized, signed=True)}{share}",
        f"Jika dijual sekarang (asumsi {assumption}): {idr(exit_pnl, signed=True)}",
        *lines,
    ]


def _profit_line(position: Mapping[str, Any], valuation: Mapping[str, Any] | None) -> str:
    asset = esc(position["asset"])
    parts = []
    if position.get("realized_pnl_idr") is None:
        parts.append("terealisasi belum bisa dihitung (data penjualan belum lengkap)")
    else:
        parts.append(f"terealisasi {idr(position['realized_pnl_idr'], signed=True)}")
    if position.get("status") == "open":
        if valuation and valuation.get("unrealized_idr") is not None:
            parts.append(f"belum terealisasi {idr(valuation['unrealized_idr'], signed=True)}")
        else:
            parts.append("belum terealisasi: " + _value_text(valuation, position))
    return f"• {asset}: " + " · ".join(parts)


def _price_footer(
    open_positions: list[Any], valuations: Mapping[str, Any], data: Mapping[str, Any]
) -> list[str]:
    parts = []
    if data.get("usdt_idr"):
        parts.append(f"USDT/IDR {price(data['usdt_idr'])} (umur {_age(data.get('usdt_idr_age_s'))})")
    else:
        parts.append("USDT/IDR belum tersedia, jadi pembanding BUSD tidak ada")
    differences = [
        f"{esc(p['asset'])} {pct(valuations[p['asset']]['idx_vs_busd_pct'], decimals=2)}"
        for p in open_positions
        if (valuations.get(p["asset"]) or {}).get("idx_vs_busd_pct") is not None
    ]
    if differences:
        parts.append("selisih IDX vs BUSD: " + ", ".join(differences))
    return ["", "Harga: " + " · ".join(parts), REFERENCES_NOTE]


def _render_detail(data: Mapping[str, Any], positions: list[Any], produced_at: datetime) -> list[str]:
    asset = esc(data.get("asset") or "")
    code = esc(data.get("portfolio") or "utama")
    lines = [f"🔎 <b>DETAIL {asset}</b> · {code} · {format_wib(produced_at, with_utc=False)}"]
    if not positions:
        return [*lines, f"Belum ada transaksi {asset}."]
    position = positions[0]
    lines.append(_position_line(position))
    if position.get("realized_pnl_idr") is not None:
        lines.append(f"P/L terealisasi: {idr(position['realized_pnl_idr'], signed=True)}")
    valuation = (data.get("valuations") or {}).get(position["asset"])
    if position.get("status") == "open":
        lines.append("Nilai: " + _value_text(valuation, position))
        prices: Mapping[str, Any] = (valuation or {}).get("prices") or {}
        if prices:
            lines.append(
                "Harga: " + " · ".join(_price_text(prices[ref]) for ref in ("IDX", "BUSD") if ref in prices)
            )
        if valuation and valuation.get("idx_vs_busd_pct") is not None:
            lines.append(f"Selisih IDX vs BUSD: {pct(valuation['idx_vs_busd_pct'], decimals=2)}")
        if valuation and valuation.get("exit_pnl_idr") is not None:
            # No "jual sekarang" in risk texts (SPEC §B.6, NO PANIC SELL).
            lines.append(
                "P/L setelah biaya keluar (perkiraan, asumsi biaya Ajaib): "
                f"{idr(valuation['exit_pnl_idr'], signed=True)} · "
                f"titik impas {price(valuation['break_even_idr'])}"
            )
    recent = data.get("recent") or []
    if recent:
        lines += ["", "Transaksi terakhir:", *[_history_line(tx) for tx in recent]]
    note = data.get("note")
    if note:
        lines += ["", f"Catatan terakhir ({_when(note['created_at'])}): {esc(note['text'])}"]
    # Imported here: analysis_templates imports this module at module level.
    from app.notifier.analysis_templates import detail_sections

    context: DetailContext = data.get("context") or DetailContext(risk=None, technical=None, news=[])
    return [*lines, "", *detail_sections(context)]


PORTFOLIO_RENDERERS: dict[NotificationKind, Callable[[Mapping[str, Any], datetime], list[str]]] = {
    NotificationKind.REPLY_PORTFOLIO_RECORDED: _render_recorded,
    NotificationKind.REPLY_PORTFOLIO_CONFIRM: _render_confirm,
    NotificationKind.REPLY_PORTFOLIO_DONE: _render_done,
    NotificationKind.REPLY_PORTFOLIO_PROBLEM: _render_problem,
    NotificationKind.REPLY_PORTFOLIO_HISTORY: _render_history,
    NotificationKind.REPLY_PORTFOLIO_POSITIONS: _render_positions,
}

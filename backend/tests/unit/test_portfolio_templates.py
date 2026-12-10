"""Portfolio replies: the /beli template word for word (TELEGRAM_COMMAND_DESIGN §6), sales, other replies."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.models import PortfolioTransaction
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.portfolio_templates import idr, price, qty
from app.notifier.templates import render
from app.portfolio.bot import position_view, tx_view
from app.portfolio.ledger import Entry, rebuild

SENT = datetime(2026, 12, 9, 7, 5, tzinfo=UTC)  # 14:05 WIB
D = Decimal


def tx(seq: int, side: str, **values: Any) -> PortfolioTransaction:
    return PortfolioTransaction(
        seq=seq,
        side=side,
        asset_symbol="BTC",
        status=values.pop("status", "incomplete"),
        executed_at=SENT,
        **values,
    )


def text(kind: NotificationKind, data: dict[str, Any]) -> str:
    return render(NotificationRequest(kind=kind, data=data), produced_at=SENT)


BUY_TEMPLATE = """✅ <b>TRANSAKSI BERHASIL DICATAT</b>
Aset: BTC
Modal: Rp10.000
Status: NYATA (dieksekusi manual di Ajaib)

<b>CATATAN POSISI</b>
Tanggal: 09 Des 2026 14:05 WIB
ID transaksi: #12

Portfolio Memory:
- BTC: Rp10.000
- Jumlah aset: menunggu input kuantitas atau harga eksekusi
- Harga rata-rata: belum lengkap

Catatan berhasil disimpan.
Balas dengan jumlah BTC yang diterima (lihat rincian order di Ajaib), contoh: 0,00000667"""


def test_buy_reply_is_the_design_template() -> None:
    purchase = tx(12, "buy", cash_idr=D("10000"))
    position = rebuild([Entry(12, "buy", SENT, cash_idr=D("10000"))])
    data = {
        "portfolio": "utama",
        "tx": tx_view(purchase, "utama"),
        "position": position_view("BTC", position),
        "asks_quantity": True,
        "known_asset": True,
    }
    assert text(NotificationKind.REPLY_PORTFOLIO_RECORDED, data) == BUY_TEMPLATE


def test_simulation_buy_with_quantity_and_unknown_asset() -> None:
    purchase = tx(14, "buy", cash_idr=D("25000"), quantity=D("0.0005"), quantity_source="user")
    purchase.asset_symbol = "FOO"
    position = rebuild([Entry(14, "buy", SENT, cash_idr=D("25000"), quantity=D("0.0005"))])
    out = text(
        NotificationKind.REPLY_PORTFOLIO_RECORDED,
        {
            "portfolio": "simulasi",
            "tx": tx_view(purchase),
            "position": position_view("FOO", position),
            "known_asset": False,
            "cancelled_question": [12],
        },
    )
    assert "Status: SIMULASI" in out
    assert "- Jumlah aset: 0,0005 FOO" in out
    assert "- Harga rata-rata: Rp50.000.000" in out
    assert "Aset FOO belum dikenal" in out
    assert "Pertanyaan jumlah untuk #12 dibatalkan" in out
    assert "Balas dengan jumlah" not in out


SELL_TEMPLATE = """✅ <b>PENJUALAN BERHASIL DICATAT</b> · #13
Aset: BTC · Dijual: 50% posisi · Uang diterima: Rp6.000
Status: NYATA (dieksekusi manual di Ajaib)
P/L terealisasi transaksi ini: +Rp1.000 (+20,0%)
Sisa posisi: modal Rp5.000 · jumlah 0,000003335 BTC · rata-rata Rp1.499.250.375
Fee/pajak: sudah termasuk dalam uang diterima (rincian belum diketahui)"""


def test_sell_reply_follows_the_design_example() -> None:
    entries = [
        Entry(12, "buy", SENT, cash_idr=D("10000"), quantity=D("0.00000667")),
        Entry(13, "sell", SENT, cash_idr=D("6000"), sell_fraction=D("0.5")),
    ]
    position = rebuild(entries)
    sale = position.sale(13)
    assert sale is not None
    data = {
        "portfolio": "utama",
        "tx": tx_view(tx(13, "sell", cash_idr=D("6000"), sell_fraction=D("0.5"), status="complete")),
        "position": position_view("BTC", position),
        "sale": {"realized_idr": str(sale.realized_idr), "realized_pct": "20.0000"},
    }
    assert text(NotificationKind.REPLY_PORTFOLIO_RECORDED, data) == SELL_TEMPLATE


def test_sale_without_cash_asks_to_complete_it() -> None:
    entries = [
        Entry(1, "buy", SENT, cash_idr=D("10000"), quantity=D("0.001")),
        Entry(2, "sell", SENT, quantity=D("0.001")),
    ]
    position = rebuild(entries)
    out = text(
        NotificationKind.REPLY_PORTFOLIO_RECORDED,
        {
            "tx": tx_view(
                tx(2, "sell", quantity=D("0.001"), quantity_source="user", price_idr=D("52000000"))
            ),
            "position": position_view("BTC", position),
            "sale": None,
        },
    )
    assert "Uang diterima: menunggu input" in out
    assert "belum bisa dihitung" in out
    assert "Sisa posisi: tidak ada, posisi BTC ditutup" in out
    assert "/lengkapi 2 terima=..." in out


def test_formatting_helpers() -> None:
    assert idr("10000") == "Rp10.000"
    assert idr("1234567.5") == "Rp1.234.568"
    assert idr("-1000", signed=True) == "−Rp1.000"  # noqa: RUF001
    assert idr(None) == "belum diketahui"
    assert price("0.001234") == "Rp0,001234"
    assert price("2350000") == "Rp2.350.000"
    assert qty("1234567.5") == "1.234.567,5"
    assert qty("0.00000667") == "0,00000667"


def test_confirmation_history_positions_and_problems() -> None:
    confirm = text(
        NotificationKind.REPLY_PORTFOLIO_CONFIRM,
        {
            "action": "record",
            "trade": {
                "side": "buy",
                "asset": "ETH",
                "cash_idr": "25000",
                "price_idr": "52000000",
                "portfolio": "utama",
                "executed_at": SENT.isoformat(),
            },
            "expires_minutes": 10,
        },
    )
    assert "Saya membaca: beli ETH · modal Rp25.000 · harga Rp52.000.000" in confirm
    assert "Tekan ✅ Konfirmasi dalam 10 menit" in confirm

    history = text(
        NotificationKind.REPLY_PORTFOLIO_HISTORY,
        {"portfolio": "utama", "rows": [tx_view(tx(12, "buy", cash_idr=D("10000")))]},
    )
    assert "#12 · 09 Des 2026 14:05 WIB · beli BTC · Rp10.000 · belum lengkap" in history
    assert "Belum lengkap: #12" in history
    empty = text(NotificationKind.REPLY_PORTFOLIO_HISTORY, {"portfolio": "utama", "rows": []})
    assert "Belum ada transaksi." in empty

    position = position_view("BTC", rebuild([Entry(1, "buy", SENT, cash_idr=D("10000"))]))
    capital = text(
        NotificationKind.REPLY_PORTFOLIO_POSITIONS,
        {"view": "modal", "portfolio": "utama", "positions": [{**position, "total_bought_idr": "10000"}]},
    )
    assert "Modal terbuka: Rp10.000" in capital
    assert "• BTC · modal Rp10.000 · jumlah menunggu input" in capital
    assert "Data belum lengkap: 1 transaksi" in capital

    exceeds = text(
        NotificationKind.REPLY_PORTFOLIO_PROBLEM,
        {"reason": "exceeds_balance", "requested": "0.5", "balance": "0.0001"},
    )
    assert exceeds == "❌ Ditolak: jumlah jual 0,5 melebihi saldo tercatat 0,0001."
    ambiguous = text(
        NotificationKind.REPLY_PORTFOLIO_PROBLEM,
        {"reason": "ambiguous_number", "text": "1.5", "kind": "amount", "readings": ["1.5", "1500000"]},
    )
    assert "bisa berarti Rp1,5 atau Rp1.500.000" in ambiguous
    usage = text(NotificationKind.REPLY_PORTFOLIO_PROBLEM, {"reason": "usage", "command": "beli"})
    assert "<code>/beli ASET MODAL" in usage

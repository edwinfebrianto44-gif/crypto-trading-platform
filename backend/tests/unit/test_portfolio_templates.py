"""Portfolio replies: the /beli template word for word (TELEGRAM_COMMAND_DESIGN §6), sales, other replies."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.models import PortfolioTransaction
from app.notifier import portfolio_templates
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


CHECKS = (
    ("candle_close_drop", "yes"),
    ("support_break", "yes"),
    ("beyond_noise", "yes"),
    ("selling_pressure", "yes"),
    ("higher_tf_weak", "yes"),
    ("weaker_than_market", "no"),
    ("risk_off", "yes"),
    ("verified_bad_news", "unknown"),
    ("liquidity_worse", "no"),
    ("position_impact", "yes"),
)


def scenario(name: str, price_idr: str, pct: float) -> dict[str, Any]:
    return {
        "name": name,
        "price_idr": price_idr,
        "pct_from_price": pct,
        "pnl_after_exit_idr": "-1",
        "drawdown_pct": -1.0,
        "portfolio_share_pct": -0.1,
        "distance_atr": -1.0,
        "source": {},
        "note": None,
    }


def detail_data(context: dict[str, Any] | None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "view": "detail",
        "portfolio": "utama",
        "asset": "BTC",
        "positions": [
            {
                "asset": "BTC",
                "quantity": "0.00000667",
                "cost_basis_idr": "10000",
                "avg_cost_idr": "1499250374.8125937",
                "realized_pnl_idr": "0",
                "total_bought_idr": "10000",
                "total_sold_idr": "0",
                "status": "open",
                "incomplete": 0,
            }
        ],
        "valuations": {
            "BTC": {
                "primary": "IDX",
                "prices": {
                    "IDX": {
                        "ref": "IDX",
                        "price_idr": "1440000000",
                        "observed_at": "2026-12-09T07:04:25+00:00",
                        "age_s": 35,
                        "stale": False,
                    }
                },
                "value_idr": "9604.8",
                "unrealized_idr": "-395.2",
                "unrealized_pct": "-3.952",
                "exit_value_idr": "9545.73",
                "exit_pnl_idr": "-454.27",
                "break_even_idr": "1508440000",
                "idx_vs_busd_pct": None,
                "estimated": False,
            }
        },
        "recent": [],
        "note": None,
    }
    if context is not None:
        data["context"] = context
    return data


DETAIL_RISK: dict[str, Any] = {
    "portfolio": "utama",
    "asset": "BTC",
    "level": "HIGH",
    "previous_level": "ELEVATED",
    "evaluated_at": "2026-12-09T07:00:30+00:00",
    "level_since": "2026-12-09T03:00:30+00:00",
    "rules_version": 1,
    "quantity": "0.00000667",
    "cost_basis_idr": "10000",
    "avg_cost_idr": "1499250374.8125937",
    "prices": [{"ref": "IDX", "price_idr": "1440000000", "age_s": 35, "stale": False}],
    "idx_vs_busd_pct": None,
    "unrealized_idr": "-395.2",
    "unrealized_pct": -3.95,
    "exit_pnl_idr": "-454.27",
    "checklist": [
        {"number": n, "code": code, "answer": answer, "evidence": {}}
        for n, (code, answer) in enumerate(CHECKS, start=1)
    ],
    "counts": {"yes": 7, "no": 2, "unknown": 1},
    "scenarios": [
        scenario("normal", "1420000000", -1.39),
        scenario("bearish", "1392000000", -3.33),
        scenario("severe", "1300000000", -9.72),
        scenario("recovery", "1508440000", 4.75),
    ],
    "assumptions": {"fee": 0.003, "slippage": 0.001, "sell_tax": 0.0021},
    "slippage_warning": False,
    "verified_support": True,
    "insufficient": [],
}

DETAIL_HEAD = """🔎 <b>DETAIL BTC</b> · utama · 09 Des 2026 14:05 WIB
Posisi BTC: modal Rp10.000 · jumlah 0,00000667 BTC · rata-rata Rp1.499.250.375
P/L terealisasi: +Rp0
Nilai: nilai Rp9.605 (−4,0%) · IDX Rp1.440.000.000 (umur 35 detik)
Harga: IDX Rp1.440.000.000 (umur 35 detik)
P/L setelah biaya keluar (perkiraan, asumsi biaya Ajaib): −Rp454 · titik impas Rp1.508.440.000
"""  # noqa: RUF001

DETAIL_FULL = (
    DETAIL_HEAD
    + """
Risiko: HIGH RISK sejak 09 Des 2026 10:00 WIB · 7 ya · 2 tidak · 1 tidak diketahui (risk_rules v1)
Skenario: Normal Rp1.420.000.000 · Bearish Rp1.392.000.000 ← cut-loss · Severe Rp1.300.000.000 · impas Rp1.508.440.000
Teknikal: tren 15m turun · 1h turun · 4h datar · S1 Rp1.400.000.000 (2,5 ATR) · R1 Rp1.520.000.000 · RSI 1h 31,2 · ATR% 1h 1,23
Berita terkonfirmasi 24 jam: 2 · Indodax &lt;maintenance&gt; selesai
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: E501
)

DETAIL_EMPTY = (
    DETAIL_HEAD
    + """
Risiko: belum dinilai
Skenario: belum tersedia
Teknikal: belum tersedia
Berita terkonfirmasi 24 jam: 0
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""
)


def test_full_detail_is_the_design_template() -> None:
    context = {
        "risk": DETAIL_RISK,
        "technical": {
            "trends": {"15m": "down", "1h": "down", "4h": "flat"},
            "s1_idr": "1400000000",
            "s1_atr": 2.5,
            "r1_idr": "1520000000",
            "rsi_1h": 31.25,
            "atr_pct_1h": 1.234,
        },
        "news": [{"title": "Indodax <maintenance> selesai", "impact": "NEUTRAL"}, {"title": "older"}],
    }
    detail = text(NotificationKind.REPLY_PORTFOLIO_POSITIONS, detail_data(context))
    assert detail == DETAIL_FULL
    assert "jual sekarang" not in detail.lower()


def test_detail_without_risk_context_says_so() -> None:
    detail = text(NotificationKind.REPLY_PORTFOLIO_POSITIONS, detail_data(None))
    assert detail == DETAIL_EMPTY
    assert "(M7)" not in detail
    assert "jual sekarang" not in detail.lower()


def test_detail_imports_the_analysis_templates_lazily() -> None:
    source = Path(portfolio_templates.__file__).read_text(encoding="utf-8")
    module_level = [line for line in source.splitlines() if line.startswith(("from ", "import "))]
    assert not any("analysis_templates" in line for line in module_level)

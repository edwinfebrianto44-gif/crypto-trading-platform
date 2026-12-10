"""Valuation against hand calculations for three sample portfolios (M3 pass criterion), and its replies."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import render
from app.portfolio.prices import Price
from app.portfolio.valuation import assumptions, exit_factor, valuation_view, value_position

NOW = datetime(2026, 12, 10, 7, 10, tzinfo=UTC)  # 14:10 WIB
D = Decimal


def idx(value: str, age_s: int) -> Price:
    return Price("IDX", D(value), NOW - timedelta(seconds=age_s))


def busd(usdt: str, rate: str, age_s: int) -> Price:
    return Price(
        "BUSD",
        D(usdt) * D(rate),
        NOW - timedelta(seconds=age_s),
        native_price=D(usdt),
        native_quote="USDT",
        usdt_idr=D(rate),
    )


def test_exit_factor_uses_the_assumed_ajaib_costs() -> None:
    # (1 - 0,10% slippage) x (1 - 0,30% fee - 0,21% PPh) = 0,999 x 0,9949
    assert exit_factor() == D("0.9939051")


def test_portfolio_a_one_complete_position_with_a_fresh_indodax_price() -> None:
    valuation = value_position(
        "BTC",
        quantity=D("0.00000667"),
        cost_basis_idr=D("10000"),
        prices={"IDX": idx("1535000000", 35)},
        now=NOW,
    )
    assert valuation.primary is not None
    assert valuation.primary.ref == "IDX"
    # 0,00000667 x 1.535.000.000 = 10.238,45
    assert valuation.value_idr == D("10238.45")
    assert valuation.unrealized_idr == D("238.45")
    assert valuation.unrealized_pct == D("2.3845")
    # 10.238,45 x 0,9939051 = 10.176,047671...
    assert valuation.exit_value_idr == D("10176.05")
    assert valuation.exit_pnl_idr == D("176.05")
    # 10.000 / (0,00000667 x 0,9939051) = 1.508.444.191,31...
    assert valuation.break_even_idr is not None
    assert valuation.break_even_idr.quantize(D(1)) == D("1508444191")
    assert valuation.idx_vs_busd_pct is None


def test_portfolio_b_stale_indodax_falls_back_to_busd_and_unknown_quantity_is_not_valued() -> None:
    eth = value_position(
        "ETH",
        quantity=D("0.0005"),
        cost_basis_idr=D("25000"),
        prices={"IDX": idx("52000000", 400), "BUSD": busd("2825.5", "18414", 20)},
        now=NOW,
    )
    assert eth.primary is not None
    assert eth.primary.ref == "BUSD"  # IDX is 400 s old (stale after 180 s)
    # 2.825,5 USDT x 18.414 = 52.028.757; x 0,0005 = 26.014,3785
    assert eth.value_idr == D("26014.38")
    assert eth.unrealized_idr == D("1014.38")
    assert eth.unrealized_pct == D("4.0575")
    # A 400-second-old IDX is not compared with a fresh BUSD: the gap would mostly be market movement.
    assert eth.idx_vs_busd_pct is None
    both_fresh = value_position(
        "ETH",
        quantity=D("0.0005"),
        cost_basis_idr=D("25000"),
        prices={"IDX": idx("52000000", 100), "BUSD": busd("2825.5", "18414", 20)},
        now=NOW,
    )
    # (52.000.000 - 52.028.757) / 52.028.757 = -0,0553 %
    assert both_fresh.idx_vs_busd_pct == D("-0.0553")
    btc = value_position(
        "BTC", quantity=None, cost_basis_idr=D("10000"), prices={"IDX": idx("1535000000", 35)}, now=NOW
    )
    assert btc.primary is not None
    assert (btc.value_idr, btc.unrealized_idr, btc.exit_value_idr) == (None, None, None)


def test_portfolio_c_without_any_price() -> None:
    sol = value_position("SOL", quantity=D("0.01"), cost_basis_idr=D("20000"), prices={}, now=NOW)
    assert sol.primary is None
    assert sol.value_idr is None


def test_only_stale_prices_are_still_used_and_labelled() -> None:
    valuation = value_position(
        "BTC",
        quantity=D("0.001"),
        cost_basis_idr=D("1500000"),
        prices={"IDX": idx("1500000000", 900), "BUSD": busd("82000", "18400", 600)},
        now=NOW,
    )
    assert valuation.primary is not None
    assert valuation.primary.ref == "BUSD"  # the newer of two stale prices
    view = valuation_view(valuation, NOW)
    assert view["prices"]["BUSD"]["stale"] is True
    assert view["prices"]["BUSD"]["age_s"] == 600
    detail = render(
        NotificationRequest(
            kind=NotificationKind.REPLY_PORTFOLIO_POSITIONS,
            data={
                "view": "detail",
                "portfolio": "utama",
                "asset": "BTC",
                "positions": [
                    {
                        "asset": "BTC",
                        "quantity": "0.001",
                        "cost_basis_idr": "1500000",
                        "avg_cost_idr": "1500000000",
                        "realized_pnl_idr": "0",
                        "total_bought_idr": "1500000",
                        "total_sold_idr": "0",
                        "status": "open",
                        "incomplete": 0,
                    }
                ],
                "valuations": {"BTC": view},
                "assumptions": assumptions(),
            },
        ),
        produced_at=NOW,
    )
    # 0,001 x 82.000 x 18.400 = 1.508.800
    assert "nilai Rp1.508.800 (+0,6%) · BUSD Rp1.508.800.000 (basi, umur 10 menit)" in detail
    assert "IDX Rp1.500.000.000 (basi, umur 15 menit)" in detail


def _positions_reply(view: str) -> str:
    btc = value_position(
        "BTC",
        quantity=D("0.00000667"),
        cost_basis_idr=D("10000"),
        prices={"IDX": idx("1535000000", 35), "BUSD": busd("83400", "18414", 10)},
        now=NOW,
    )
    eth = value_position("ETH", quantity=None, cost_basis_idr=D("25000"), prices={}, now=NOW)
    data = {
        "view": view,
        "portfolio": "utama",
        "asset": "BTC" if view == "detail" else None,
        "positions": [
            {
                "asset": "BTC",
                "quantity": "0.00000667",
                "cost_basis_idr": "10000",
                "avg_cost_idr": "1499250374.8",
                "realized_pnl_idr": "0",
                "total_bought_idr": "10000",
                "total_sold_idr": "0",
                "status": "open",
                "incomplete": 0,
            },
            {
                "asset": "ETH",
                "quantity": None,
                "cost_basis_idr": "25000",
                "realized_pnl_idr": "0",
                "total_bought_idr": "25000",
                "total_sold_idr": "0",
                "status": "open",
                "incomplete": 1,
            },
        ][: 1 if view == "detail" else 2],
        "valuations": {"BTC": valuation_view(btc, NOW), "ETH": valuation_view(eth, NOW)},
        "usdt_idr": "18414",
        "usdt_idr_age_s": 10,
        "assumptions": assumptions(),
    }
    return render(
        NotificationRequest(kind=NotificationKind.REPLY_PORTFOLIO_POSITIONS, data=data), produced_at=NOW
    )


def test_portfolio_reply_shows_value_age_assumptions_and_the_idx_busd_difference() -> None:
    out = _positions_reply("portfolio")
    assert (
        "Nilai pasar (hanya aset yang bisa dinilai): Rp10.238 · P/L belum terealisasi: +Rp238 (+2,4%)" in out
    )
    assert "Jika dijual sekarang (asumsi fee 0,3% + PPh 0,21% + slippage 0,1%): +Rp176" in out
    assert (
        "• BTC · modal Rp10.000 · jumlah 0,00000667 BTC · rata-rata Rp1.499.250.375 · nilai Rp10.238 (+2,4%)"
        in out
    )
    assert "IDX Rp1.535.000.000 (umur 35 detik)" in out
    assert "• ETH · modal Rp25.000 · jumlah menunggu input · harga tidak tersedia" in out
    assert (out.count("• BTC"), out.count("• ETH")) == (1, 1)  # each position listed once (E2E finding)
    assert "USDT/IDR Rp18.414 (umur 10 detik)" in out
    # (1.535.000.000 - 83.400 x 18.414) / (83.400 x 18.414) = -0,0474 %
    assert "selisih IDX vs BUSD: BTC −0,05%" in out  # noqa: RUF001


def test_profit_and_detail_replies() -> None:
    profit = _positions_reply("profit")
    assert "• BTC: terealisasi +Rp0 · belum terealisasi +Rp238" in profit
    assert "• ETH: terealisasi +Rp0 · belum terealisasi: harga tidak tersedia" in profit
    detail = _positions_reply("detail")
    assert "Nilai: nilai Rp10.238 (+2,4%) · IDX Rp1.535.000.000 (umur 35 detik)" in detail
    assert "Harga: IDX Rp1.535.000.000 (umur 35 detik) · BUSD Rp1.535.727.600 (umur 10 detik)" in detail
    assert "titik impas Rp1.508.444.191" in detail
    assert "Selisih IDX vs BUSD: −0,05%" in detail  # noqa: RUF001

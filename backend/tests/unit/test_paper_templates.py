"""Paper-trading messages (BLUEPRINT §11): golden texts, the 4096-character limit, escaping, /paper routing.

The trade amounts come from app.paper.accounts with the ajaib_assumed_v1 costs, so the samples match what the
engine stores; the report samples have the shape of app.paper.report's output.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.clock import FakeClock
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.paper_templates import SIMULATION_LABEL, almost_text, reason_text
from app.notifier.telegram import MAX_MESSAGE_LENGTH
from app.notifier.templates import render
from app.paper.accounts import AJAIB_COSTS, buy_with_cash, sell_all
from app.paper.prices import mid_price
from app.telegram.router import BOT_COMMANDS, PORTFOLIO_COMMANDS, BotAction, CommandRateLimiter, route
from app.telegram.updates import parse_update

D = Decimal
T0 = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)  # Sabtu 07:00 WIB
NOW = datetime(2026, 12, 21, 0, 5, tzinfo=UTC)  # Senin 07:05 WIB, day 3
MINUTE = timedelta(minutes=1)


def text(kind: NotificationKind, data: dict[str, Any], produced_at: datetime = NOW) -> str:
    return render(NotificationRequest(kind=kind, data=data), produced_at=produced_at)


def iso(moment: datetime) -> str:
    return moment.isoformat()


# --- engine notices --------------------------------------------------------------------------------------

BTC_USDT, RATE = D("95123.45"), D("16650.5")
BTC_MID = mid_price(BTC_USDT, RATE)
BTC_BUY = buy_with_cash(D("100000.00"), BTC_MID, AJAIB_COSTS)


def initial_buy() -> dict[str, Any]:
    """The engine's trade notice for the initial BTC purchase of the strategy account."""
    return {
        "asset": "BTC",
        "side": "buy",
        "initial": True,
        "reasons": ["initial_allocation"],
        "decision_time": iso(T0),
        "fill_time": iso(T0 + MINUTE),
        "late_s": 12.5,
        "price_usdt": str(BTC_USDT),
        "usdt_idr": str(RATE),
        "mid_price_idr": str(BTC_BUY.mid_price_idr),
        "idx_price_idr": "1585000000.0000000000",
        "quantity": str(BTC_BUY.quantity),
        "cash_idr": str(BTC_BUY.cash_idr),
        "fee_idr": str(BTC_BUY.fee_idr),
        "tax_idr": str(BTC_BUY.tax_idr),
        "slippage_idr": str(BTC_BUY.slippage_idr),
        "sleeve_cash_after_idr": "0.00",
    }


SOL_BUY = buy_with_cash(D("100000.00"), mid_price(D("201.37"), RATE), AJAIB_COSTS)
SOL_USDT = D("178.42")
SOL_SELL = sell_all(SOL_BUY.quantity, mid_price(SOL_USDT, D("16655")), AJAIB_COSTS)


def late_exit() -> dict[str, Any]:
    """An X2 exit of SOL processed 2 hours 6 minutes after its decision time (the service was down)."""
    pnl = SOL_SELL.cash_idr - SOL_BUY.cash_idr
    decided = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    return {
        "asset": "SOL",
        "side": "sell",
        "initial": False,
        "reasons": ["X2", "X2 2/2", "X1 3/4 (close_below_swing_low)"],
        "decision_time": iso(decided),
        "fill_time": iso(decided + timedelta(hours=2, minutes=6)),
        "late_s": 7530.0,
        "price_usdt": str(SOL_USDT),
        "usdt_idr": "16655",
        "mid_price_idr": str(SOL_SELL.mid_price_idr),
        "idx_price_idr": None,
        "quantity": str(SOL_SELL.quantity),
        "cash_idr": str(SOL_SELL.cash_idr),
        "fee_idr": str(SOL_SELL.fee_idr),
        "tax_idr": str(SOL_SELL.tax_idr),
        "slippage_idr": str(SOL_SELL.slippage_idr),
        "sleeve_cash_after_idr": str(SOL_SELL.cash_idr),
        "entry_cash_idr": str(SOL_BUY.cash_idr),
        "pnl_idr": str(pnl),
        "pnl_pct": float(pnl / SOL_BUY.cash_idr * 100),
    }


def started() -> dict[str, Any]:
    prices = {"BTC": BTC_BUY, "SOL": SOL_BUY}
    return {
        "code": "forward-2026-12-19",
        "t0": iso(T0),
        "t_end": iso(T0 + timedelta(days=30)),
        "capital_idr": "500000.00",
        "config_sha256": "3f1c9a7be2d04c55a1e8f6b9d2c47e10aa5b3c2d1e0f9a8b7c6d5e4f3a2b1c0d",
        "code_sha256": "9b8a7c6d5e4f30211f2e3d4c5b6a79881a2b3c4d5e6f708192a3b4c5d6e7f809",
        "fills": [
            {
                "asset": asset,
                "fill_time": iso(T0 + MINUTE),
                "mid_price_idr": str(fill.mid_price_idr),
                "quantity": str(fill.quantity),
                "cash_idr": str(fill.cash_idr),
            }
            for asset, fill in prices.items()
        ],
    }


def cancelled_fill() -> dict[str, Any]:
    """The engine's notice as built today: the cancellation's own reason replaces "fill_cancelled"."""
    return {
        "reason": "no_price",
        "decision_id": "6f1c7a52-3f0e-4c1b-9d61-2a7f4d8e5b10",
        "asset": "SOL",
        "action": "exit",
        "fill_minute": "2026-12-20T08:01:00+00:00",
    }


def hash_mismatch() -> dict[str, Any]:
    return {
        "reason": "frozen_hash_mismatch",
        "code_expected": "9b8a7c6d5e4f30211f2e3d4c",
        "code_found": "0c1d2e3f4a5b6c7d8e9f0a1b",
        "config_expected": "3f1c9a7be2d04c55a1e8f6b9",
        "config_found": "3f1c9a7be2d04c55a1e8f6b9",
    }


ACCOUNTS = (
    # code, kind, strategy, market value, liquidation value, rank
    ("utama", "strategy", "risk_overlay_v1", "489512.35", "487050.12", 5),
    ("bh_ew5", "benchmark", "buy_and_hold", "486200.00", "483750.40", 6),
    ("bh_btc", "benchmark", "buy_and_hold", "507350.10", "504800.00", 3),
    ("bh_eth", "benchmark", "buy_and_hold", "472477.90", "470100.55", 7),
    ("bh_sol", "benchmark", "buy_and_hold", "440917.60", "438700.00", 8),
    ("bh_bnb", "benchmark", "buy_and_hold", "512477.00", "509900.20", 2),
    ("bh_xrp", "benchmark", "buy_and_hold", "543986.90", "541250.75", 1),
    ("kas", "benchmark", "cash", "500000.00", "500000.00", 4),
)
AS_OF = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)


def accounts() -> list[dict[str, Any]]:
    rows = []
    for code, kind, strategy, market, liquid, rank in ACCOUNTS:
        pnl = D(liquid) - D("500000.00")
        rows.append(
            {
                "code": code,
                "kind": kind,
                "strategy": strategy,
                "initial_cash_idr": "500000.00",
                "ts": iso(AS_OF),
                "market_value_idr": market,
                "liquidation_value_idr": liquid,
                "pnl_idr": str(pnl),
                "pnl_pct": float(pnl / D("500000.00") * 100),
                "rank": rank,
            }
        )
    return rows


def run(day: int, status: str = "running") -> dict[str, Any]:
    return {
        "code": "forward-2026-12-19",
        "kind": "forward",
        "status": status,
        "t0": iso(T0),
        "t_end": iso(T0 + timedelta(days=30)),
        "capital_idr": "500000.00",
        "assets": ["BTC", "ETH", "SOL", "BNB", "XRP"],
        "day": day,
        "days": 30,
    }


def sleeves() -> list[dict[str, Any]]:
    held = {"BTC": "100950.20", "ETH": "94010.10", "BNB": "102480.00", "XRP": "104336.42"}
    shares = {"BTC": 20.62, "ETH": 19.2, "SOL": 17.92, "BNB": 20.94, "XRP": 21.31}
    quantities = {"BTC": "0.000062885441860054", "ETH": "0.001791206311", "BNB": "0.008808", "XRP": "2.7243"}
    rows: list[dict[str, Any]] = []
    for asset in ("BTC", "ETH", "SOL", "BNB", "XRP"):
        if asset == "SOL":
            rows.append(
                {
                    "asset": "SOL",
                    "holding": False,
                    "cash_idr": "87735.63",
                    "quantity": "0",
                    "value_idr": None,
                    "share_pct": shares["SOL"],
                    "last_fill_side": "sell",
                    "last_fill_time": "2026-12-20T10:06:00+00:00",
                }
            )
            continue
        rows.append(
            {
                "asset": asset,
                "holding": True,
                "cash_idr": "0.00",
                "quantity": quantities[asset],
                "value_idr": held[asset],
                "share_pct": shares[asset],
                "last_fill_side": "buy",
                "last_fill_time": iso(T0 + MINUTE),
            }
        )
    return rows


BRIEFING = (
    # asset, price IDR, 24h %, 7d %, trends 1d/4h/1h/15m/5m, note, RSI 1d, ATR% 4h, structure, patterns
    ("BTC", "1583853004.2250000000", 1.23, -3.41, "down down up up up", "bounce_in_downtrend", 41.27, 1.84,
     "LH_LL", [("1h", "hammer", "bullish", 4)]),
    ("ETH", "52345678.9000000000", 0.42, -5.1, "down down down down down", "aligned_down", 35.9, 2.31,
     "LH_LL", []),
    ("SOL", "2971585.1000000000", -2.75, -11.02, "down down down neutral up", "unclear", 28.4, 3.12,
     "LH_LL", [("4h", "engulfing", "bullish", 3)]),
    ("BNB", "11655350.0000000000", 0.1, 1.9, "up up down down down", "pullback_in_uptrend", 55.2, 1.2,
     "HH_HL", []),
    ("XRP", "38296.1500000000", 3.5, 8.2, "up up up up up", "aligned_up", 62.0, 2.0, "mixed",
     [("1d", "doji", "neutral", 3)]),
)  # fmt: skip


def briefing() -> list[dict[str, Any]]:
    rows = []
    for asset, price_idr, day, week, trends, note, rsi, atr, structure, patterns in BRIEFING:
        rows.append(
            {
                "asset": asset,
                "available": True,
                "price_idr": price_idr,
                "price_source": "hourly_mark",
                "change_24h_pct": day,
                "change_7d_pct": week,
                "trends": dict(zip(("1d", "4h", "1h", "15m", "5m"), trends.split(), strict=True)),
                "mtf_note": note,
                "rsi14_1d": rsi,
                "atr14_pct_4h": atr,
                "structure_4h": structure,
                "patterns": [
                    {"timeframe": tf, "name": name, "direction": direction, "passed": passed}
                    for tf, name, direction, passed in patterns
                ],
                "missing": [],
            }
        )
    return rows


EXIT_REASONS = ["X2", "X2 2/2", "X1 3/4 (close_below_swing_low)"]


def observations() -> dict[str, Any]:
    """market["fear_greed" | "community" | "news" | "risks"] as daily_report() fills them (CONTRACTS-S6S7)."""
    return {
        "fear_greed": {
            "available": True,
            "value": 25,
            "classification": "Extreme Fear",
            "day": "2026-12-21",
            "value_7d": 31,
            "source": "alternative.me",
        },
        "community": {
            "assets": [
                {"asset": "BTC", "mentions_24h": 1234, "z": 0.84},
                {"asset": "ETH", "mentions_24h": 456, "z": -0.31},
                {"asset": "SOL", "mentions_24h": 78, "z": None},
            ],
            "since": "2026-12-20T00:05:00+00:00",
        },
        "news": {
            "verified_24h": 2,
            "relevant_24h": 9,
            "items": [
                {
                    "title": "Indodax halts withdrawals after hot wallet exploit",
                    "impact": "VERY_NEGATIVE",
                    "sources": ["CoinDesk", "Decrypt"],
                    "first_seen_at": "2026-12-20T13:12:00+00:00",
                    "assets": [],
                    "verification": "confirmed",
                },
                {
                    "title": "SEC menggugat bursa kripto & token XRP",
                    "impact": "NEGATIVE",
                    "sources": ["SEC"],
                    "first_seen_at": "2026-12-20T23:30:00+00:00",
                    "assets": ["XRP", "BTC"],
                    "verification": "official",
                },
            ],
        },
        "risks": {
            "items": [
                {
                    "code": "concentration",
                    "level": "high",
                    "value": 41.2,
                    "unit": "pct",
                    "asset": "BTC",
                    "detail": {},
                },
                {
                    "code": "drawdown_excess",
                    "level": "medium",
                    "value": 1.37,
                    "unit": "pp",
                    "asset": None,
                    "detail": {},
                },
                {
                    "code": "liquidity",
                    "level": "low",
                    "value": 3.1,
                    "unit": "pct",
                    "asset": "SOL",
                    "detail": {},
                },
            ],
            "scenario": {
                "shock_pct": -20.0,
                "value_exit_idr": "401234.56",
                "value_hold_idr": "405000.00",
                "liquidation_now_idr": "498765.43",
                "assumption": False,
            },
            "cost_model": "ajaib_assumed_v1",
            "as_of": "2026-12-20T23:45:00+00:00",
        },
    }


def daily() -> dict[str, Any]:
    """daily_report() on day 3: SOL left by X2 yesterday, processed late after an outage."""
    exit_decision = {
        "decision_time": "2026-12-20T08:00:00+00:00",
        "asset": "SOL",
        "action": "exit",
        "reasons": EXIT_REASONS,
        "late_s": 7530.0,
        "late": True,
        "initial": False,
    }
    almost = [
        {
            "decision_time": "2026-12-20T04:00:00+00:00",
            "asset": "SOL",
            "rules": [
                {"rule": "X1", "met": 3, "total": 4, "failed": ["close_below_swing_low"], "blocked": None},
                {"rule": "X2", "met": 1, "total": 2, "failed": ["below_peak_minus_atr"], "blocked": None},
            ],
        },
        {
            "decision_time": "2026-12-20T20:00:00+00:00",
            "asset": "ETH",
            "rules": [
                {"rule": "X2", "met": 1, "total": 2, "failed": ["below_peak_minus_atr"], "blocked": None}
            ],
        },
        {
            "decision_time": "2026-12-21T00:00:00+00:00",
            "asset": "SOL",
            "rules": [{"rule": "N", "met": 5, "total": 5, "failed": [], "blocked": "cooldown"}],
        },
    ]
    fill = {
        "fill_time": "2026-12-20T10:06:00+00:00",
        "asset": "SOL",
        "side": "sell",
        "quantity": str(SOL_SELL.quantity),
        "mid_price_idr": str(SOL_SELL.mid_price_idr),
        "cash_idr": str(SOL_SELL.cash_idr),
        "costs_idr": str(SOL_SELL.fee_idr + SOL_SELL.tax_idr + SOL_SELL.slippage_idr),
        "pnl_idr": str(SOL_SELL.cash_idr - SOL_BUY.cash_idr),
        "pnl_pct": float((SOL_SELL.cash_idr - SOL_BUY.cash_idr) / SOL_BUY.cash_idr * 100),
        "initial": False,
        "reasons": EXIT_REASONS,
    }
    return {
        "report": "daily",
        "generated_at": iso(NOW),
        "run": run(3),
        "as_of": iso(AS_OF),
        "market": {"assets": briefing(), **observations()},
        "accounts": accounts(),
        "rank": {"position": 5, "of": 8, "by": "liquidation_value", "leader": "bh_xrp"},
        "utama": {"code": "utama", "sleeves": sleeves()},
        "decisions": {
            "total": 30,
            "counts": {"hold": 28, "enter": 0, "exit": 1, "skip": 1},
            "waiting": 4,
            "late": 5,
            "skips": {"data_missing": 1},
            "trades": [exit_decision],
            "almost": almost,
        },
        "trades": [fill],
        "benchmark_fills": 0,
    }


WEEKLY_NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)  # Minggu 19:00 WIB


def weekly() -> dict[str, Any]:
    """weekly_report() on day 9: one closed round trip (SOL), Sharpe not yet computable."""
    rows = accounts()
    drawdowns = {"utama": 4.12, "bh_ew5": 4.87, "bh_btc": 2.95, "bh_eth": 7.4, "bh_sol": 15.3, "bh_bnb": 1.85}
    for row in rows:
        maximum = drawdowns.get(row["code"], 0.0 if row["code"] == "kas" else 1.02)
        row["drawdown_market"] = {"max_pct": maximum, "recovered": False}
        row["daily_returns"] = 8
        row["sharpe"] = None
        row["sharpe_interval"] = None
    return {
        "report": "weekly",
        "generated_at": iso(WEEKLY_NOW),
        "run": run(9),
        "as_of": "2026-12-27T11:00:00+00:00",
        "accounts": rows,
        "rank": {"position": 5, "of": 8},
        "round_trips": {
            "count": 1,
            "wins": 0,
            "losses": 1,
            "win_rate_pct": 0.0,
            "wilson_lo_pct": 0.0,
            "wilson_hi_pct": 79.34583,
            "avg_win_idr": None,
            "avg_loss_idr": "-12264.37",
            "profit_factor": 0.0,
            "total_pnl_idr": "-12264.37",
            "avg_r": None,
            "r_count": 0,
            "open_legs": 4,
        },
        "costs": {
            # The initial purchases of all accounts and the SOL exit.
            "all": {
                "fee_idr": "10733.06",
                "tax_idr": "185.19",
                "slippage_idr": "3574.27",
                "total_idr": "14492.52",
            },
            # The SOL exit: fee 264.56 + tax 185.19 + slippage 88.27.
            "utama_strategy": {"total_idr": "538.02", "pct_of_capital": 0.107604, "max_fills_per_sleeve": 1},
        },
        "sleeves": [
            {
                "asset": "BTC",
                "utama_idr": "100650.10",
                "benchmark_idr": "100650.10",
                "difference_idr": "0.00",
            },
            {"asset": "ETH", "utama_idr": "93700.33", "benchmark_idr": "93700.33", "difference_idr": "0.00"},
            {
                "asset": "SOL",
                "utama_idr": "87735.63",
                "benchmark_idr": "82450.10",
                "difference_idr": "5285.53",
            },
            {
                "asset": "BNB",
                "utama_idr": "102180.40",
                "benchmark_idr": "102180.40",
                "difference_idr": "0.00",
            },
            {
                "asset": "XRP",
                "utama_idr": "104010.80",
                "benchmark_idr": "104010.80",
                "difference_idr": "0.00",
            },
        ],
        "exits": [
            {
                "asset": "SOL",
                "exit_time": "2026-12-20T10:06:00+00:00",
                "exit_price_idr": "2971585.1000000000",
                "changes_pct": {"24h": -4.12, "72h": 1.35, "7d": None, "end": None},
            }
        ],
        "whipsaws": 0,
        "coverage": {"pct": 97.2549, "due": 255, "on_time": 248, "late": 5, "skipped": 2, "missing": 0},
        "data_quality": {
            "candles_1m": [
                {"market": market, "pct": share}
                for market, share in zip(
                    ("BTC", "ETH", "SOL", "BNB", "XRP", "USDTIDR"),
                    (99.98, 100.0, 99.95, 100.0, 99.99, 99.71),
                    strict=True,
                )
            ],
            "idx_vs_busd": [
                {"asset": asset, "median_pct": spread}
                for asset, spread in zip(
                    ("BTC", "ETH", "SOL", "BNB", "XRP"), (0.12, 0.25, -0.31, 0.4, 0.18), strict=True
                )
            ],
            "missing_marks": {code: 0 for code, *_ in ACCOUNTS},
            "missing_midnights": 0,
            "incidents": 1,
            "fill_cancelled": 0,
        },
        "accounting": {"checked": 16, "problems": []},
    }


def paper_reply() -> dict[str, Any]:
    """status_view() for /paper on day 3."""
    x1_none = "X1 0/4 (trend_1d_down, trend_4h_down, close_below_swing_low, macd_hist_negative)"
    x2_none = "X2 0/2 (below_peak_minus_atr, trend_4h_down)"
    reasons = {
        "XRP": ["hold", x1_none, x2_none],
        "SOL": ["wait", "N 2/5 (trend_4h_up, close_above_swing_high, macd_hist_positive)"],
        "ETH": ["hold", "X1 3/4 (close_below_swing_low)", "X2 1/2 (below_peak_minus_atr)"],
        "BTC": ["hold", "X1 2/4 (trend_1d_down, macd_hist_negative)", x2_none],
        "BNB": ["hold", x1_none, x2_none],
    }
    recent = [
        {"decision_time": "2026-12-21T00:00:00+00:00", "asset": asset, "action": "hold", "reasons": codes}
        for asset, codes in reasons.items()
    ]
    return {
        "generated_at": "2026-12-21T05:30:00+00:00",
        "run": run(3),
        "as_of": "2026-12-21T05:00:00+00:00",
        "accounts": accounts(),
        "rank": {"position": 5, "of": 8},
        "utama": {"code": "utama", "sleeves": sleeves()},
        "recent_decisions": recent,
    }


def closed() -> dict[str, Any]:
    """The engine's closed notice: the last mark of every account."""
    end = iso(T0 + timedelta(days=30))
    return {
        "final": {
            code: {"ts": end, "market_value_idr": market, "liquidation_value_idr": liquid}
            for code, _, _, market, liquid, _ in ACCOUNTS
        }
    }


# --- golden texts ----------------------------------------------------------------------------------------

BUY_TEXT = """\
🟢 <b>BELI BTC</b> · akun utama
🧪 <i>SIMULASI, bukan uang sungguhan</i>
Alasan: pembelian awal saat T0 (alokasi awal setiap kantong)
Keputusan: 19 Des 2026 07:00 WIB · fill: 19 Des 2026 07:01 WIB
Harga: Rp1.583.853.004 (95.123,45 USDT × USDT/IDR 16.650,5) · IDX Rp1.585.000.000
Jumlah: 0,0000628854 BTC · dibayar Rp100.000
Biaya: fee Rp299 · pajak Rp0 · slippage Rp100 (sudah termasuk)
Kas kantong BTC sesudahnya: Rp0"""  # noqa: RUF001

SELL_TEXT = """\
🔴 <b>JUAL SOL</b> · akun utama
🧪 <i>SIMULASI, bukan uang sungguhan</i>
Alasan: X2 pengaman (close 4h ≤ close 4h tertinggi sejak masuk − 3×ATR14 4h, tren 4h turun)
Status aturan: X2 2/2 syarat; X1 3/4 syarat, belum: close 4h di bawah swing low
Keputusan: 20 Des 2026 15:00 WIB · fill: 20 Des 2026 17:06 WIB
Harga: Rp2.971.585 (178,42 USDT × USDT/IDR 16.655)
Jumlah: 0,0297059154 SOL · diterima Rp87.736
Biaya: fee Rp265 · pajak Rp185 · slippage Rp88 (sudah termasuk)
P/L round trip: −Rp12.264 (−12,3%) dari modal masuk Rp100.000
Kas kantong SOL sesudahnya: Rp87.736
⚠️ Diproses 2 jam 5 menit setelah waktu keputusan: fill memakai harga saat diproses, bukan harga saat \
keputusan."""  # noqa: RUF001

DAILY_TEXT = """\
📋 <b>LAPORAN HARIAN PAPER TRADING</b> · Hari 3/30 · 21 Des 2026
🧪 <i>SIMULASI, bukan uang sungguhan</i>

<b>Briefing pasar</b> (harga BUSD = Binance USDT × USDT/IDR; perubahan dalam USDT)
• <b>BTC</b> Rp1.583.853.004 · 24 jam +1,2% · 7 hari −3,4%
  Tren 1d turun, 4h turun, 1h naik, 15m naik, 5m naik → pantulan jangka pendek dalam tren turun
  RSI 1d 41,3 · ATR 4h 1,84% · struktur 4h LH/LL (turun) · pola hammer 1h (naik, 4/5 cek konteks)
• <b>ETH</b> Rp52.345.679 · 24 jam +0,4% · 7 hari −5,1%
  Tren 1d turun, 4h turun, 1h turun, 15m turun, 5m turun → semua timeframe turun
  RSI 1d 35,9 · ATR 4h 2,31% · struktur 4h LH/LL (turun)
• <b>SOL</b> Rp2.971.585 · 24 jam −2,8% · 7 hari −11,0%
  Tren 1d turun, 4h turun, 1h turun, 15m netral, 5m naik → arah campuran
  RSI 1d 28,4 · ATR 4h 3,12% · struktur 4h LH/LL (turun) · pola engulfing 4h (naik, 3/5 cek konteks)
• <b>BNB</b> Rp11.655.350 · 24 jam +0,1% · 7 hari +1,9%
  Tren 1d naik, 4h naik, 1h turun, 15m turun, 5m turun → koreksi jangka pendek dalam tren naik
  RSI 1d 55,2 · ATR 4h 1,20% · struktur 4h HH/HL (naik)
• <b>XRP</b> Rp38.296 · 24 jam +3,5% · 7 hari +8,2%
  Tren 1d naik, 4h naik, 1h naik, 15m naik, 5m naik → semua timeframe naik
  RSI 1d 62,0 · ATR 4h 2,00% · struktur 4h campuran · pola doji 1d (netral, 3/5 cek konteks)
Fear &amp; Greed: 25/100 (Extreme Fear) · 7 hari lalu 31 · sumber Alternative.me
Percakapan Bluesky 24 jam: BTC 1.234 (z 0,8) · ETH 456 (z −0,3) · SOL 78 (z -) · data tipis, bukan sinyal

<b>Berita terverifikasi 24 jam</b> (maks. 3 · 2 terverifikasi dari 9 relevan)
• [sangat negatif] Indodax halts withdrawals after hot wallet exploit · CoinDesk + Decrypt · 20:12 WIB
• [negatif] SEC menggugat bursa kripto &amp; token XRP · SEC · 06:30 WIB · XRP, BTC

<b>Risiko utama</b> (akun simulasi utama · 06:45 WIB)
1. Konsentrasi BTC: 41,2% (tinggi)
2. Drawdown utama melebihi bh_ew5: 1,4 pp (sedang)
3. Likuiditas SOL: 3,1% (rendah)
Skenario −20% (beta ke BTC): jika keluar Rp401.235 · jika tahan Rp405.000 · biaya asumsi ajaib_assumed_v1

<b>Nilai akun</b> (nilai likuidasi setelah biaya jual · 21 Des 2026 07:00 WIB)
• #1 bh_xrp Rp541.251 · P/L +Rp41.251 (+8,3%) · pasar Rp543.987
• #2 bh_bnb Rp509.900 · P/L +Rp9.900 (+2,0%) · pasar Rp512.477
• #3 bh_btc Rp504.800 · P/L +Rp4.800 (+1,0%) · pasar Rp507.350
• #4 kas Rp500.000 · P/L +Rp0 (+0,0%) · pasar Rp500.000
• #5 <b>utama</b> Rp487.050 · P/L −Rp12.950 (−2,6%) · pasar Rp489.512
• #6 bh_ew5 Rp483.750 · P/L −Rp16.250 (−3,2%) · pasar Rp486.200
• #7 bh_eth Rp470.101 · P/L −Rp29.899 (−6,0%) · pasar Rp472.478
• #8 bh_sol Rp438.700 · P/L −Rp61.300 (−12,3%) · pasar Rp440.918
Posisi utama: peringkat 5 dari 8 akun (nilai likuidasi).

<b>Alokasi utama</b> (kas atau aset dipegang)
• BTC: dipegang Rp100.950 (20,6%) · 0,0000628854 BTC
• ETH: dipegang Rp94.010 (19,2%) · 0,0017912063 ETH
• SOL: kas Rp87.736 (17,9%) · keluar 20 Des 17:06
• BNB: dipegang Rp102.480 (20,9%) · 0,008808 BNB
• XRP: dipegang Rp104.336 (21,3%) · 2,7243 XRP

<b>Keputusan 24 jam</b> (akun utama)
Tahan 24 · tunggu di kas 4 · masuk 0 · keluar 1 · dilewati 1
• 20 Des 15:00 SOL KELUAR: X2 pengaman; X2 2/2 syarat; X1 3/4 syarat, belum: close 4h di bawah swing low · \
terlambat 2 jam 5 menit
Hampir terpicu (semua syarat kecuali satu, atau tertahan batas waktu):
• 20 Des 11:00 SOL: X1 3/4, belum: close 4h di bawah swing low; X2 1/2, belum: close 4h ≤ puncak − 3×ATR
• 21 Des 03:00 ETH: X2 1/2, belum: close 4h ≤ puncak − 3×ATR
• 21 Des 07:00 SOL: N 5/5 terpenuhi, tetapi belum 24 jam sejak keluar

<b>Transaksi 24 jam</b> (akun utama)
• 20 Des 17:06 JUAL SOL 0,0297059154 @ Rp2.971.585 · terima Rp87.736 · biaya Rp538 · P/L −Rp12.264 \
(−12,3%)"""  # noqa: RUF001

WEEKLY_TEXT = """\
📊 <b>LAPORAN MINGGUAN PAPER TRADING</b> · Hari 9/30 · 27 Des 2026
🧪 <i>SIMULASI, bukan uang sungguhan</i>

<b>Akun sejak T0</b> (nilai likuidasi; DD = drawdown nilai pasar · 27 Des 2026 18:00 WIB)
• #1 bh_xrp Rp541.251 · P/L +Rp41.251 (+8,3%) · pasar Rp543.987 · DD 1,0%
• #2 bh_bnb Rp509.900 · P/L +Rp9.900 (+2,0%) · pasar Rp512.477 · DD 1,8%
• #3 bh_btc Rp504.800 · P/L +Rp4.800 (+1,0%) · pasar Rp507.350 · DD 3,0%
• #4 kas Rp500.000 · P/L +Rp0 (+0,0%) · pasar Rp500.000 · DD 0,0%
• #5 <b>utama</b> Rp487.050 · P/L −Rp12.950 (−2,6%) · pasar Rp489.512 · DD 4,1%
• #6 bh_ew5 Rp483.750 · P/L −Rp16.250 (−3,2%) · pasar Rp486.200 · DD 4,9%
• #7 bh_eth Rp470.101 · P/L −Rp29.899 (−6,0%) · pasar Rp472.478 · DD 7,4%
• #8 bh_sol Rp438.700 · P/L −Rp61.300 (−12,3%) · pasar Rp440.918 · DD 15,3%
Posisi utama: peringkat 5 dari 8 akun (nilai likuidasi).
Sharpe: belum dihitung (perlu ≥ 20 return harian; baru 8).

<b>Round trip utama</b> (bersih biaya)
1 ditutup · menang 0 · kalah 1 · win rate 0,0% (Wilson 95%: 0,0%–79,3%)
Rata-rata rugi −Rp12.264 · profit factor 0,00 · total −Rp12.264
Posisi terbuka: 4 kantong.

<b>Biaya</b> (semua fill, semua akun)
fee Rp10.733 · pajak Rp185 · slippage Rp3.574 · total Rp14.493
Biaya strategi utama di luar pembelian awal: Rp538 (0,11% modal) · transaksi per kantong maks 1

<b>Nilai keputusan per aset</b> (kantong utama − kantong bh_ew5, nilai likuidasi)
• BTC: +Rp0 (utama Rp100.650 · bh_ew5 Rp100.650)
• ETH: +Rp0 (utama Rp93.700 · bh_ew5 Rp93.700)
• SOL: +Rp5.286 (utama Rp87.736 · bh_ew5 Rp82.450)
• BNB: +Rp0 (utama Rp102.180 · bh_ew5 Rp102.180)
• XRP: +Rp0 (utama Rp104.011 · bh_ew5 Rp104.011)

<b>Keluar vs tetap memegang</b> (perubahan harga sesudah keluar; negatif = penurunan terhindar)
• SOL 20 Des 17:06 @ Rp2.971.585: 24 jam −4,1% · 72 jam +1,4% · 7 hari belum · akhir belum
Whipsaw (keluar lalu masuk lagi lebih mahal dalam 72 jam): 0

<b>Cakupan dan kualitas data</b>
Cakupan keputusan: 97,3% (248 dari 255 tepat waktu) · terlambat 5 · dilewati 2 · tidak ada 0
Candle 1m lengkap: BTC 99,98% · ETH 100,00% · SOL 99,95% · BNB 100,00% · XRP 99,99% · USDTIDR 99,71%
IDX vs BUSD (median): BTC +0,12% · ETH +0,25% · SOL −0,31% · BNB +0,40% · XRP +0,18%
Nilai per jam hilang: 0 · tengah malam UTC tanpa nilai: 0 · insiden: 1
Replay akuntansi vs nilai per jam terakhir: 16 dari 16 kantong cocok"""  # noqa: RUF001

STARTED_TEXT = """\
🚀 <b>PAPER TRADING DIMULAI</b> · <code>forward-2026-12-19</code>
🧪 <i>SIMULASI, bukan uang sungguhan</i>
Periode: 19 Des 2026 07:00 WIB s.d. 18 Jan 2027 07:00 WIB
Modal setiap akun: Rp500.000. Akun utama mengikuti strategi; benchmark memakai harga, fill, dan biaya yang \
sama.

<b>Pembelian awal akun utama</b>
• BTC: Rp100.000 @ Rp1.583.853.004 · 0,0000628854 BTC · 19 Des 07:01
• SOL: Rp100.000 @ Rp3.352.911 · 0,0297059154 SOL · 19 Des 07:01

Dibekukan: konfigurasi <code>3f1c9a7be2d0…</code> · kode <code>9b8a7c6d5e4f…</code>"""

CLOSED_TEXT = """\
🏁 <b>PAPER TRADING SELESAI</b>
🧪 <i>SIMULASI, bukan uang sungguhan</i>

<b>Nilai akhir</b> (nilai likuidasi setelah biaya jual · 18 Jan 2027 07:00 WIB)
• #1 bh_xrp Rp541.251 · pasar Rp543.987
• #2 bh_bnb Rp509.900 · pasar Rp512.477
• #3 bh_btc Rp504.800 · pasar Rp507.350
• #4 kas Rp500.000 · pasar Rp500.000
• #5 <b>utama</b> Rp487.050 · pasar Rp489.512
• #6 bh_ew5 Rp483.750 · pasar Rp486.200
• #7 bh_eth Rp470.101 · pasar Rp472.478
• #8 bh_sol Rp438.700 · pasar Rp440.918

Metrik dan status kesiapan dihitung terpisah dan masuk laporan akhir (PAPER_TRADING_30_DAY_FINAL_REPORT.md). \
Untung atau rugi tidak menentukan status."""

REPLY_TEXT = """\
🧮 <b>PAPER TRADING</b> · <code>forward-2026-12-19</code> · Hari 3/30 · berjalan
🧪 <i>SIMULASI, bukan uang sungguhan</i>
Periode: 19 Des 2026 07:00 WIB s.d. 18 Jan 2027 07:00 WIB · modal per akun Rp500.000

<b>Nilai akun</b> (nilai likuidasi · 21 Des 2026 12:00 WIB)
• #1 bh_xrp Rp541.251 · P/L +Rp41.251 (+8,3%) · pasar Rp543.987 · beli-tahan XRP
• #2 bh_bnb Rp509.900 · P/L +Rp9.900 (+2,0%) · pasar Rp512.477 · beli-tahan BNB
• #3 bh_btc Rp504.800 · P/L +Rp4.800 (+1,0%) · pasar Rp507.350 · beli-tahan BTC
• #4 kas Rp500.000 · P/L +Rp0 (+0,0%) · pasar Rp500.000 · kas tanpa bunga
• #5 <b>utama</b> Rp487.050 · P/L −Rp12.950 (−2,6%) · pasar Rp489.512 · strategi risk_overlay_v1
• #6 bh_ew5 Rp483.750 · P/L −Rp16.250 (−3,2%) · pasar Rp486.200 · beli-tahan semua aset, bobot sama
• #7 bh_eth Rp470.101 · P/L −Rp29.899 (−6,0%) · pasar Rp472.478 · beli-tahan ETH
• #8 bh_sol Rp438.700 · P/L −Rp61.300 (−12,3%) · pasar Rp440.918 · beli-tahan SOL
Posisi utama: peringkat 5 dari 8 akun (nilai likuidasi).

<b>Kantong utama</b>
• BTC: dipegang Rp100.950 (20,6%) · 0,0000628854 BTC
• ETH: dipegang Rp94.010 (19,2%) · 0,0017912063 ETH
• SOL: kas Rp87.736 (17,9%) · keluar 20 Des 17:06
• BNB: dipegang Rp102.480 (20,9%) · 0,008808 BNB
• XRP: dipegang Rp104.336 (21,3%) · 2,7243 XRP

<b>Keputusan terakhir</b> (akun utama)
• 21 Des 07:00 XRP tahan: X1 0/4 syarat; X2 0/2 syarat
• 21 Des 07:00 SOL tunggu: N 2/5 syarat
• 21 Des 07:00 ETH tahan: X1 3/4 syarat, belum: close 4h di bawah swing low; X2 1/2 syarat, belum: \
close 4h ≤ puncak − 3×ATR
• 21 Des 07:00 BTC tahan: X1 2/4 syarat; X2 0/2 syarat
• 21 Des 07:00 BNB tahan: X1 0/4 syarat; X2 0/2 syarat"""  # noqa: RUF001

CANCELLED_TEXT = """\
⚠️ <b>FILL PAPER DIBATALKAN</b> · SOL
🧪 <i>SIMULASI, bukan uang sungguhan</i>
Keputusan: keluar · menit fill 20 Des 2026 15:01 WIB
Penyebab: tidak ada candle 1m aset atau USDT/IDR untuk menit fill dalam batas waktu.
Dampak: transaksi ini tidak terjadi; kantong SOL tetap seperti sebelumnya. Jadwal keputusan berikutnya tetap \
berjalan."""

HASH_TEXT = """\
🛑 <b>PAPER TRADING BERHENTI</b>
🧪 <i>SIMULASI, bukan uang sungguhan</i>
Hash kode atau konfigurasi berbeda dari yang dibekukan.
• Kode: dibekukan <code>9b8a7c6d5e4f…</code>, sekarang <code>0c1d2e3f4a5b…</code> (berbeda)
• Konfigurasi: dibekukan <code>3f1c9a7be2d0…</code>, sekarang <code>3f1c9a7be2d0…</code> (sama)
Dampak: tidak ada keputusan, fill, atau nilai per jam sampai kode dan konfigurasi yang dibekukan dipakai \
lagi. Perubahan strategi hanya lewat prosedur (Blueprint §3)."""


def test_initial_buy_message() -> None:
    assert text(NotificationKind.PAPER_TRADE, initial_buy()) == BUY_TEXT


def test_late_exit_message_names_the_rule_the_loss_and_the_delay() -> None:
    assert text(NotificationKind.PAPER_TRADE, late_exit()) == SELL_TEXT


def test_a_decision_within_15_minutes_is_not_late() -> None:
    on_time = {**late_exit(), "late_s": 900.0}
    assert "Diproses" not in text(NotificationKind.PAPER_TRADE, on_time)


def test_daily_report_message() -> None:
    assert text(NotificationKind.PAPER_DAILY, daily()) == DAILY_TEXT


MISSING_LINES = {
    "fear_greed": "Fear &amp; Greed: belum tersedia",
    "community": "Percakapan Bluesky 24 jam: belum tersedia",
    "news": "Berita terverifikasi 24 jam: belum tersedia (modul berita belum berjalan).",
    "risks": "Risiko utama: belum tersedia (belum ada laporan risiko hari ini).",
}
PRESENT_TEXT = {
    "fear_greed": "Fear &amp; Greed: 25/100",
    "community": "Percakapan Bluesky 24 jam: BTC",
    "news": "<b>Berita terverifikasi 24 jam</b>",
    "risks": "<b>Risiko utama</b>",
}


def test_daily_report_without_observations() -> None:
    head = DAILY_TEXT[: DAILY_TEXT.index("Fear &amp; Greed")]
    tail = DAILY_TEXT[DAILY_TEXT.index("\n\n<b>Nilai akun</b>") :]
    expected = head + "\n".join(MISSING_LINES.values()) + tail
    data = daily()
    data["market"].update(fear_greed={"available": False}, community=None, news=None, risks=None)
    assert text(NotificationKind.PAPER_DAILY, data) == expected
    data["market"] = {"assets": briefing()}  # reports written before the observation modules
    assert text(NotificationKind.PAPER_DAILY, data) == expected


@pytest.mark.parametrize("part", list(MISSING_LINES))
def test_daily_report_with_one_observation_missing(part: str) -> None:
    data = daily()
    data["market"][part] = {"available": False} if part == "fear_greed" else None
    out = text(NotificationKind.PAPER_DAILY, data)
    assert MISSING_LINES[part] in out
    assert PRESENT_TEXT[part] not in out
    for other, present in PRESENT_TEXT.items():
        if other != part:
            assert present in out, other
            assert MISSING_LINES[other] not in out, other


def test_daily_observation_edge_cases() -> None:
    data = daily()
    market = data["market"]
    market["fear_greed"]["value_7d"] = None
    market["news"] = {"verified_24h": 0, "relevant_24h": 4, "items": []}
    market["risks"] = {**market["risks"], "items": [], "scenario": None}
    out = text(NotificationKind.PAPER_DAILY, data)
    assert "Fear &amp; Greed: 25/100 (Extreme Fear) · 7 hari lalu - · sumber Alternative.me\n" in out
    assert "(maks. 3 · 0 terverifikasi dari 4 relevan)\nTidak ada berita terverifikasi.\n" in out
    assert "06:45 WIB)\nTidak ada risiko di atas ambang.\nSkenario −20%: belum tersedia\n" in out  # noqa: RUF001

    data = daily()
    market = data["market"]
    market["news"]["items"][0]["sources"] = ["A", "B", "C", "D"]
    market["risks"]["scenario"]["assumption"] = True
    market["risks"]["items"] = [
        {"code": "volatility", "level": "high", "value": 96, "unit": "percentile", "asset": "ETH"},
        {"code": "news_negative", "level": "medium", "value": 2, "unit": "count", "asset": None},
        {"code": "new_code", "level": "odd", "value": None, "unit": None, "asset": None},
    ]
    out = text(NotificationKind.PAPER_DAILY, data)
    assert " · A + B + C + 1 lainnya · 20:12 WIB\n" in out
    assert (
        "1. Volatilitas ETH: persentil 96 (tinggi)\n2. Berita negatif: 2 (sedang)\n3. new_code: - (odd)\n"
        in out
    )
    assert "Skenario −20% (beta ke BTC, sebagian beta asumsi 1): jika keluar Rp401.235 · " in out  # noqa: RUF001

    # Extreme conditions name their reason from the detail (Fear & Greed, ATR% percentile).
    data = daily()
    data["market"]["risks"]["items"] = [
        {
            "code": "extreme_conditions",
            "level": "high",
            "value": None,
            "unit": None,
            "asset": None,
            "detail": {"fear_greed": 6, "atr_percentile_1d": 97.4},
        },
        {"code": "extreme_conditions", "level": "high", "value": None, "unit": None, "asset": None},
    ]
    out = text(NotificationKind.PAPER_DAILY, data)
    assert (
        "1. Kondisi pasar ekstrem: Fear &amp; Greed 6, persentil ATR% 1d 97 (tinggi)\n"
        "2. Kondisi pasar ekstrem: - (tinggi)\n"
    ) in out


def test_weekly_report_message() -> None:
    assert text(NotificationKind.PAPER_WEEKLY, weekly(), WEEKLY_NOW) == WEEKLY_TEXT


def test_started_message() -> None:
    assert text(NotificationKind.PAPER_STARTED, started(), T0 + 2 * MINUTE) == STARTED_TEXT


def test_closed_message_ranks_the_final_values() -> None:
    assert text(NotificationKind.PAPER_CLOSED, closed()) == CLOSED_TEXT


def test_closed_message_shows_the_result_when_the_capital_is_given() -> None:
    out = text(
        NotificationKind.PAPER_CLOSED, {**closed(), "code": "forward-2026-12-19", "capital_idr": "500000"}
    )
    assert "🏁 <b>PAPER TRADING SELESAI</b> · <code>forward-2026-12-19</code>" in out
    assert "• #5 <b>utama</b> Rp487.050 · P/L −Rp12.950 (−2,6%) · pasar Rp489.512" in out  # noqa: RUF001
    unmarked = text(NotificationKind.PAPER_CLOSED, {"final": {"utama": None}})
    assert "• <b>utama</b>: belum ada nilai" in unmarked


def test_paper_reply() -> None:
    assert text(NotificationKind.REPLY_PAPER, paper_reply()) == REPLY_TEXT


def test_paper_reply_without_a_run_and_before_t0() -> None:
    none = text(NotificationKind.REPLY_PAPER, {"run": None})
    assert none == (
        "🧮 <b>PAPER TRADING</b>\n🧪 <i>SIMULASI, bukan uang sungguhan</i>\n"
        "Belum ada run paper trading. Run dibuat dan dibekukan sebelum T0 (Blueprint §3)."
    )
    frozen = text(NotificationKind.REPLY_PAPER, {"run": run(0, status="frozen"), "accounts": []})
    assert "· Belum mulai · dibekukan, menunggu T0" in frozen
    assert frozen.endswith("Akun simulasi dibuat saat T0.")


def test_fills_after_the_hourly_value_are_named() -> None:
    # /paper between 07:01 and 08:00 WIB on day 1: the mark at T0 counts no fills, the initial buys came at
    # 07:01, so every sleeve still shows its cash.
    at_t0 = [
        {
            "asset": asset,
            "holding": False,
            "cash_idr": "100000.00",
            "quantity": "0",
            "value_idr": None,
            "share_pct": 20.0,
            "last_fill_side": "buy",
            "last_fill_time": iso(T0 + MINUTE),
        }
        for asset in ("BTC", "ETH", "SOL", "BNB", "XRP")
    ]
    reply = paper_reply() | {"as_of": iso(T0), "utama": {"code": "utama", "sleeves": at_t0}}
    out = text(NotificationKind.REPLY_PAPER, reply)
    assert (
        "• XRP: kas Rp100.000 (20,0%)\n"
        "Belum termasuk di atas (transaksi sesudah 19 Des 07:00): BTC, ETH, SOL, BNB, XRP beli 19 Des 07:01."
    ) in out
    # A sell after the mark of the daily report is named too; fills before the mark are not.
    report = daily() | {"as_of": "2026-12-20T10:00:00+00:00"}
    assert "(transaksi sesudah 20 Des 17:00): SOL jual 20 Des 17:06." in text(
        NotificationKind.PAPER_DAILY, report
    )


def test_incident_messages() -> None:
    assert text(NotificationKind.PAPER_INCIDENT, cancelled_fill()) == CANCELLED_TEXT
    # The shape the notice was meant to have reads the same.
    meant = {**cancelled_fill(), "reason": "fill_cancelled", "cause": "no_price"}
    assert text(NotificationKind.PAPER_INCIDENT, meant) == CANCELLED_TEXT
    assert text(NotificationKind.PAPER_INCIDENT, hash_mismatch()) == HASH_TEXT
    markets = {"reason": "markets_missing", "assets": ["SOL", "XRP"], "fx": "USDTIDR"}
    assert "Pasar Binance USDT belum ada: SOL, XRP." in text(NotificationKind.PAPER_INCIDENT, markets)
    fx_only = text(NotificationKind.PAPER_INCIDENT, {**markets, "assets": []})
    assert "Pasar kurs USDTIDR belum ada." in fx_only
    assert "PAPER TRADING BELUM BISA MULAI" in fx_only


def test_unknown_incidents_get_a_generic_message() -> None:
    out = text(NotificationKind.PAPER_INCIDENT, {"reason": "<disk_full>", "path": "/var/<x>", "free": 0})
    assert out.startswith("⚠️ <b>GANGGUAN PAPER TRADING</b>\n🧪 <i>SIMULASI, bukan uang sungguhan</i>")
    assert "Jenis: <code>&lt;disk_full&gt;</code>" in out
    assert "Rincian: <code>path=/var/&lt;x&gt;, free=0</code>" in out
    assert "Jenis: <code>tidak diketahui</code>" in text(NotificationKind.PAPER_INCIDENT, {})


def test_every_paper_message_carries_the_simulation_label() -> None:
    samples: dict[NotificationKind, dict[str, Any]] = {
        NotificationKind.PAPER_STARTED: started(),
        NotificationKind.PAPER_TRADE: initial_buy(),
        NotificationKind.PAPER_DAILY: daily(),
        NotificationKind.PAPER_WEEKLY: weekly(),
        NotificationKind.PAPER_INCIDENT: hash_mismatch(),
        NotificationKind.PAPER_CLOSED: closed(),
        NotificationKind.REPLY_PAPER: paper_reply(),
    }
    assert set(samples) == {kind for kind in NotificationKind if "paper" in kind.value}
    for kind, data in samples.items():
        assert SIMULATION_LABEL in text(kind, data), kind


# --- limits and escaping ---------------------------------------------------------------------------------


def test_long_lists_end_with_a_count_and_messages_stay_within_telegram_limit() -> None:
    data = daily()
    data["market"]["assets"] = briefing() * 8
    data["decisions"]["trades"] = data["decisions"]["trades"] * 200
    data["decisions"]["almost"] = data["decisions"]["almost"] * 150
    data["trades"] = data["trades"] * 300
    data["market"]["news"]["items"] = data["market"]["news"]["items"] * 30
    data["market"]["community"]["assets"] = data["market"]["community"]["assets"] * 30
    data["market"]["risks"]["items"] = data["market"]["risks"]["items"] * 30
    out = text(NotificationKind.PAPER_DAILY, data)
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert "pesan dipotong" not in out  # shortened by the renderer, not cut by fit_lines
    assert out.count(" lainnya") >= 7
    for section in ("<b>Berita terverifikasi 24 jam</b>", "<b>Risiko utama</b>", "<b>Transaksi 24 jam</b>"):
        assert section in out  # every section is still there
    assert "Skenario −20% (beta ke BTC)" in out  # noqa: RUF001

    long_weekly = weekly()
    long_weekly["exits"] = long_weekly["exits"] * 400
    out = text(NotificationKind.PAPER_WEEKLY, long_weekly, WEEKLY_NOW)
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert "pesan dipotong" not in out
    assert "… dan " in out
    assert out.endswith("16 dari 16 kantong cocok")

    reply = paper_reply()
    reply["recent_decisions"] = reply["recent_decisions"] * 100
    out = text(NotificationKind.REPLY_PAPER, reply)
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert "… dan 490 lainnya" in out

    many = started()
    many["fills"] = many["fills"] * 200
    out = text(NotificationKind.PAPER_STARTED, many)
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert "… dan 390 lainnya" in out


def test_values_are_html_escaped() -> None:
    data = daily()
    data["market"]["assets"][0]["asset"] = "<b>BTC</b>"
    data["accounts"][0]["code"] = "a&b"
    data["decisions"]["trades"][0]["reasons"] = ["<script>alert(1)</script>"]
    market = data["market"]
    market["fear_greed"]["classification"] = "<Fear>"
    market["community"]["assets"][0]["asset"] = "<u>BTC</u>"
    market["news"]["items"][0].update(title="<b>hack</b>", sources=["<i>src</i>"], assets=["A&B"])
    market["risks"]["items"][0].update(code="<script>", asset="<x>", level="<y>")
    market["risks"]["cost_model"] = "<cost>"
    out = text(NotificationKind.PAPER_DAILY, data)
    assert "<b>&lt;b&gt;BTC&lt;/b&gt;</b>" in out
    assert "a&amp;b" in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "<script>" not in out
    assert "(&lt;Fear&gt;)" in out
    assert "&lt;u&gt;BTC&lt;/u&gt; 1.234" in out
    assert "&lt;b&gt;hack&lt;/b&gt; · &lt;i&gt;src&lt;/i&gt; · 20:12 WIB · A&amp;B" in out
    assert "1. &lt;script&gt; &lt;x&gt;: 41,2% (&lt;y&gt;)" in out
    assert "biaya asumsi &lt;cost&gt;" in out

    trade = text(NotificationKind.PAPER_TRADE, {**late_exit(), "asset": "<i>SOL"})
    assert "&lt;i&gt;SOL" in trade
    assert "<i>SOL" not in trade

    reply = paper_reply()
    reply["run"]["code"] = "<run>"
    assert "<code>&lt;run&gt;</code>" in text(NotificationKind.REPLY_PAPER, reply)


def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValueError, match="time zone"):
        text(NotificationKind.PAPER_TRADE, {**initial_buy(), "fill_time": "2026-12-19T00:01:00"})


# --- text helpers ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("X1", "X1 tren patah"),
        ("X2", "X2 pengaman"),
        ("N", "N masuk lagi"),
        ("X1 3/4 (macd_hist_negative)", "X1 3/4 syarat, belum: histogram MACD 4h negatif"),
        ("X1 0/4 (trend_1d_down, trend_4h_down, close_below_swing_low, macd_hist_negative)", "X1 0/4 syarat"),
        ("N 4/5 (volume_confirmed)", "N 4/5 syarat, belum: volume 4h ≥ median 20 candle"),
        ("N 5/5", "N 5/5 syarat"),
        ("X1 blocked: min_hold", "X1 terpenuhi, tetapi belum 24 jam sejak masuk"),
        ("N blocked: cooldown", "N terpenuhi, tetapi belum 24 jam sejak keluar"),
        ("N blocked: entry_limit", "N terpenuhi, tetapi sudah 1 kali masuk dalam 24 jam"),
        ("superseded", "sistem terlambat, hanya jadwal terbaru yang diputuskan"),
        ("fill_pending", "fill sebelumnya belum selesai"),
        ("data_missing", "data belum lengkap"),
        ("latest_candle:4h", "candle 4h terakhir belum ada"),
        ("history:1d", "histori 1d kurang"),
        ("initial_allocation", "pembelian awal saat T0"),
        ("hold", "tahan posisi"),
        ("wait", "tunggu di kas"),
        ("something_new", "something_new"),
    ],
)
def test_reason_codes_in_indonesian(code: str, expected: str) -> None:
    assert reason_text(code) == expected


def test_reason_details_and_almost_text() -> None:
    assert reason_text("X2 0/2 (below_peak_minus_atr, trend_4h_down)", detail=True) == (
        "X2 0/2 syarat, belum: close 4h ≤ puncak − 3×ATR, tren 4h turun"  # noqa: RUF001
    )
    rules = [
        {"rule": "X1", "met": 4, "total": 4, "failed": [], "blocked": "min_hold"},
        {"rule": "X2", "met": 1, "total": 2, "failed": ["trend_4h_down"], "blocked": None},
    ]
    assert (
        almost_text(rules)
        == "X1 4/4 terpenuhi, tetapi belum 24 jam sejak masuk; X2 1/2, belum: tren 4h turun"
    )


# --- final report: readiness and "almost" decisions, without a database ----------------------------------


def summary(**changes: Any) -> dict[str, Any]:
    """The parts of weekly_report() that readiness_gates() reads: a full, clean 30-day run."""
    data: dict[str, Any] = {
        "run": {
            "status": "closed",
            "t0": iso(T0),
            "t_end": iso(T0 + timedelta(days=30)),
            "closed_at": iso(T0 + timedelta(days=30, minutes=3)),
            "planned_days": 30,
            "day": 30,
            "days": 30,
            "capital_idr": "500000.00",
        },
        "accounts": [
            {"code": "utama", "drawdown_market": {"max_pct": 6.1}},
            {"code": "bh_ew5", "drawdown_market": {"max_pct": 5.0}},
        ],
        "coverage": {
            "pct": 99.0,
            "on_time": 891,
            "due": 900,
            "step_hours": 4.0,
            "max_late_s": 1200.0,
            "longest_streak": 1,
        },
        "accounting": {"checked": 16, "problems": []},
        "look_ahead": {"decisions": 910, "cutoff_after_decision": 0, "fills_not_after_processing": 0},
        "data_quality": {"candles_1m": [{"market": "BTC", "pct": 99.9}, {"market": "USDTIDR", "pct": 99.8}]},
        "costs": {
            "utama_strategy": {"total_idr": "3012.50", "pct_of_capital": 0.6025, "max_fills_per_sleeve": 4}
        },
    }
    for key, value in changes.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    return data


ALL_PASSED = {code: True for code in ("H1", "H2", "H3", "H4", "H5", "H6", "H7", "Q3", "Q4", "Q5", "Q6")}


def gate_results(data: dict[str, Any], checks: dict[str, Any] | None = None) -> dict[str, str]:
    from app.paper.config import Criteria
    from app.paper.report import readiness_gates

    return {g["code"]: g["result"] for g in readiness_gates(data, Criteria(), checks or {})}


def status_of(data: dict[str, Any], checks: dict[str, Any] | None = None) -> tuple[str, str | None]:
    from app.paper.config import Criteria
    from app.paper.report import readiness_gates, readiness_status

    return readiness_status(readiness_gates(data, Criteria(), checks or {}))


def test_readiness_without_check_results_is_undecided_with_a_ceiling() -> None:
    results = gate_results(summary())
    assert {code: results[code] for code in ("E1", "E2", "E3", "Q1", "Q2")} == dict.fromkeys(
        ("E1", "E2", "E3", "Q1", "Q2"), "lulus"
    )
    assert {results[f"H{n}"] for n in range(1, 8)} == {"belum dihitung"}
    assert (results["Q3"], results["Q4"]) == ("belum dihitung", "tidak terukur")
    assert status_of(summary()) == ("BELUM DITENTUKAN", "CONDITIONALLY READY FOR FURTHER PAPER TESTING")
    assert status_of(summary(), ALL_PASSED) == ("READY FOR LIMITED MANUAL REVIEW", None)
    unmeasured = {**ALL_PASSED, "Q4": {"passed": None, "measurable": False}}
    assert gate_results(summary(), unmeasured)["Q4"] == "tidak terukur"
    assert status_of(summary(), unmeasured) == ("CONDITIONALLY READY FOR FURTHER PAPER TESTING", None)


def test_a_failure_in_the_database_beats_a_passed_check() -> None:
    broken = summary(accounting={"problems": [{"account": "utama", "asset": "BTC"}]})
    assert gate_results(broken, ALL_PASSED)["H1"] == "gagal"
    assert status_of(broken, ALL_PASSED) == ("NOT READY", None)
    early = summary(look_ahead={"fills_not_after_processing": 1})
    assert status_of(early, ALL_PASSED) == ("NOT READY", None)
    gaps = summary(data_quality={"candles_1m": [{"market": "SOL", "pct": 99.4}]})
    assert gate_results(gaps, ALL_PASSED)["H4"] == "gagal"


@pytest.mark.parametrize(
    ("changes", "gate", "result"),
    [
        ({"coverage": {"pct": 94.9}}, "E2", "gagal"),
        ({"run": {"status": "running", "closed_at": None}}, "E1", "belum dihitung"),
        ({"run": {"status": "aborted"}}, "E1", "gagal"),
        ({"run": {"t_end": iso(T0 + timedelta(days=12))}}, "E1", "gagal"),
        ({"coverage": {"longest_streak": 5}}, "E3", "lulus"),  # 16 to 24 hours
        ({"coverage": {"longest_streak": 6}}, "E3", "belum dihitung"),  # 20 to 28 hours
        ({"coverage": {"longest_streak": 8}}, "E3", "gagal"),  # at least 28 hours
        ({"coverage": {"max_late_s": 26 * 3600.0}}, "E3", "gagal"),
        (
            {
                "accounts": [
                    {"code": "utama", "drawdown_market": {"max_pct": 7.1}},
                    {"code": "bh_ew5", "drawdown_market": {"max_pct": 5.0}},
                ]
            },
            "Q1",
            "gagal",
        ),
        (
            {
                "costs": {
                    "utama_strategy": {
                        "total_idr": "5000.01",
                        "pct_of_capital": 1.000002,
                        "max_fills_per_sleeve": 2,
                    }
                }
            },
            "Q2",
            "gagal",
        ),
        (
            {
                "costs": {
                    "utama_strategy": {"total_idr": "100", "pct_of_capital": 0.02, "max_fills_per_sleeve": 5}
                }
            },
            "Q2",
            "gagal",
        ),
    ],
)
def test_computed_gates(changes: dict[str, Any], gate: str, result: str) -> None:
    assert gate_results(summary(**changes))[gate] == result


def test_an_evidence_gap_caps_the_status() -> None:
    assert status_of(summary(coverage={"pct": 90.0}), ALL_PASSED) == ("INSUFFICIENT EVIDENCE", None)
    undecided = status_of(summary(coverage={"pct": 90.0}))
    assert undecided == ("BELUM DITENTUKAN", "INSUFFICIENT EVIDENCE")


def test_almost_rules() -> None:
    from app.models import PaperDecision
    from app.paper.report import almost_rules

    def decision(action: str, reasons: list[str], checks: dict[str, Any]) -> PaperDecision:
        return PaperDecision(action=action, reasons=reasons, checks=checks)

    x1 = {
        "trend_1d_down": True,
        "trend_4h_down": True,
        "close_below_swing_low": False,
        "macd_hist_negative": True,
    }
    x2 = {"below_peak_minus_atr": False, "trend_4h_down": True}
    holding = decision(
        "hold",
        ["hold", "X1 3/4 (close_below_swing_low)", "X2 1/2 (below_peak_minus_atr)"],
        {"X1": x1, "X2": x2},
    )
    assert almost_rules(holding) == [
        {"rule": "X1", "met": 3, "total": 4, "failed": ["close_below_swing_low"], "blocked": None},
        {"rule": "X2", "met": 1, "total": 2, "failed": ["below_peak_minus_atr"], "blocked": None},
    ]
    blocked = decision(
        "hold",
        ["hold", "X1 4/4", "X2 0/2 (...)", "X1 blocked: min_hold"],
        {"X1": dict.fromkeys(x1, True), "X2": dict.fromkeys(x2, False)},
    )
    assert almost_rules(blocked) == [
        {"rule": "X1", "met": 4, "total": 4, "failed": [], "blocked": "min_hold"}
    ]
    far = decision(
        "hold", ["wait", "N 2/5 (...)"], {"N": {"a": True, "b": True, "c": False, "d": False, "e": False}}
    )
    assert almost_rules(far) == []
    assert almost_rules(decision("exit", ["X2", "X2 2/2"], {"X2": dict.fromkeys(x2, True)})) == []
    assert almost_rules(decision("skip", ["data_missing"], {})) == []


# --- /paper ----------------------------------------------------------------------------------------------


def paper_update(text_value: str = "/paper") -> Any:
    return parse_update(
        {
            "update_id": 501,
            "message": {
                "message_id": 77,
                "from": {"id": 248936256, "is_bot": False},
                "chat": {"id": 248936256, "type": "private"},
                "date": 1_796_800_000,
                "text": text_value,
            },
        }
    )


def test_paper_command_is_in_the_menu_and_goes_to_the_portfolio_handler() -> None:
    assert ("paper", "Paper trading: nilai simulasi dan benchmark") in BOT_COMMANDS
    assert "paper" in PORTFOLIO_COMMANDS
    decision = route(
        paper_update(),
        chat_id=248936256,
        allowed_users=frozenset({248936256}),
        limiter=CommandRateLimiter(30, FakeClock()),
        max_text_chars=1000,
        bot_username="cnyocrypto_bot",
    )
    assert (decision.status, decision.reason, decision.reply) == ("handled", "command:paper", None)
    assert decision.action == BotAction("command", "paper", "")


class _Session:
    @asynccontextmanager
    async def begin(self) -> AsyncIterator[_Session]:
        yield self


@asynccontextmanager
async def _session() -> AsyncIterator[_Session]:
    yield _Session()


async def test_paper_reply_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.portfolio import bot

    reads: list[datetime] = []
    plans: list[tuple[int, dict[str, Any]]] = []
    view = paper_reply()

    async def status(session: Any, *, now: datetime) -> dict[str, Any]:
        reads.append(now)
        return view

    async def store_plan(session: Any, update_id: int, plan: dict[str, Any]) -> None:
        plans.append((update_id, plan))

    async def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("/paper must not close an open quantity question")

    monkeypatch.setattr(bot, "paper_status", status)
    monkeypatch.setattr(bot, "store_reply_plan", store_plan)
    monkeypatch.setattr(bot.store, "close_questions", forbidden)
    commands = bot.PortfolioCommands(sessions=_session, clock=FakeClock(NOW))  # type: ignore[arg-type]
    update = paper_update("/paper semua")
    handled = await commands.handle(BotAction("command", "paper", "semua"), update)

    assert handled.outcome == "paper"
    assert handled.reply.kind is NotificationKind.REPLY_PAPER
    assert handled.reply.data == view
    assert reads == [NOW]
    assert plans == [(501, handled.to_json())]
    assert text(handled.reply.kind, handled.reply.data) == REPLY_TEXT

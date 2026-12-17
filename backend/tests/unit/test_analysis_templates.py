"""Analysis messages (SPEC M4-M11 §B.3, §B.6-§B.8; TELEGRAM_COMMAND_DESIGN §8 A-D): golden texts per kind and
per missing-data variant, escaping, Telegram's length limit, naive timestamps, NO PANIC SELL."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.notifier.analysis_templates import (
    ANALYSIS_RENDERERS,
    DISCLAIMER,
    TEMPLATE_VERSIONS,
    detail_sections,
    summary_lines,
)
from app.notifier.contracts import (
    DetailContext,
    DigestData,
    MarketMoveData,
    NewsAlertData,
    OpportunityData,
    PortfolioReportData,
    RiskAlertData,
    RiskCheckData,
    SamplesReplyData,
    ScenarioData,
    WatchlistReplyData,
)
from app.notifier.messages import NotificationKind
from app.notifier.telegram import MAX_MESSAGE_LENGTH
from app.notifier.templates import fit_lines

K = NotificationKind
NOW = datetime(2026, 12, 9, 7, 20, tzinfo=UTC)  # Rabu 14:20 WIB
REPORT_AT = datetime(2026, 12, 9, 0, 10, tzinfo=UTC)  # 07:10 WIB
TICK = datetime(2026, 12, 9, 0, 0, tzinfo=UTC)  # digest tick 07:00 WIB
NEWS_AT = datetime(2026, 12, 8, 23, 16, tzinfo=UTC)  # 06:16 WIB
PAYLOAD = "<b>&x</b>"
ESCAPED = "&lt;b&gt;&amp;x&lt;/b&gt;"
FORBIDDEN = "jual sekarang"

SPEC_KINDS = {
    K.DIGEST,
    K.P1_CATCHUP,
    K.REPORT_PORTFOLIO_DAILY,
    K.REPLY_SAMPLES,
    K.MARKET_MOVE,
    K.RISK_LEVEL_CHANGED,
    K.RISK_REMINDER,
    K.OPPORTUNITY_REPORT,
    K.NEWS_CRITICAL,
    K.NEWS_IMPORTANT,
    K.REPLY_WATCHLIST,
}


def text(kind: NotificationKind, data: Mapping[str, Any], produced_at: datetime = NOW) -> str:
    lines = ANALYSIS_RENDERERS[kind](data, produced_at)
    out = "\n".join(lines)
    assert fit_lines(lines) == out  # fits Telegram's limit without cutting lines
    return out


def iso(moment: datetime) -> str:
    return moment.isoformat()


# --- data -------------------------------------------------------------------------------------------------


def check(number: int, code: str, answer: Any, **evidence: Any) -> RiskCheckData:
    return {"number": number, "code": code, "answer": answer, "evidence": evidence}


def scenario(
    name: Any, price_idr: str | None, pct: float | None, pnl: str | None, **source: Any
) -> ScenarioData:
    return {
        "name": name,
        "price_idr": price_idr,
        "pct_from_price": pct,
        "pnl_after_exit_idr": pnl,
        "drawdown_pct": None,
        "portfolio_share_pct": None,
        "distance_atr": None,
        "source": source,
        "note": None,
    }


def risk_alert() -> RiskAlertData:
    """The TELEGRAM_COMMAND_DESIGN §8 B example (BTC HIGH, up from ELEVATED)."""
    return {
        "portfolio": "utama",
        "asset": "BTC",
        "level": "HIGH",
        "previous_level": "ELEVATED",
        "evaluated_at": iso(NOW),
        "rules_version": 1,
        "quantity": "0.00000667",
        "cost_basis_idr": "10000",
        "avg_cost_idr": "1499250375",
        "prices": [
            {"ref": "IDX", "price_idr": "1452000000", "age_s": 15, "stale": False},
            {"ref": "BUSD", "price_idr": "1453400000", "age_s": 20, "stale": False},
        ],
        "idx_vs_busd_pct": -0.0963,
        "unrealized_idr": "-315.16",
        "unrealized_pct": -3.1516,
        "exit_pnl_idr": "-374.17",
        "checklist": [
            check(1, "candle_close_drop", "yes", drop_atr=0.8),
            check(2, "support_break", "yes", support_idr="1460000000"),
            check(3, "beyond_noise", "yes", move_atr=2.4),
            check(4, "selling_pressure", "yes", volume_ratio=1.7, taker_sell_pct=58.0),
            check(5, "higher_tf_weak", "yes"),
            check(6, "weaker_than_market", "yes", diff_pp=-2.6),
            check(7, "risk_off", "no", btc_24h_pct=-1.1),
            check(8, "verified_bad_news", "unknown"),
            check(9, "liquidity_worse", "yes"),
            check(10, "position_impact", "no", portfolio_share_pct=28.0),
        ],
        "counts": {"yes": 7, "no": 2, "unknown": 1},
        "scenarios": [
            scenario("normal", "1430000000", -1.515, "-520.4"),
            scenario("bearish", "1405000000", -3.237, "-686.2"),
            scenario("severe", "1340000000", -7.713, "-1117.3"),
            scenario("recovery", "1508452600", 3.89, None, r1_idr="1480000000"),
        ],
        "assumptions": {"fee": 0.003, "slippage": 0.001, "sell_tax": 0.0021},
        "slippage_warning": False,
        "verified_support": True,
        "insufficient": [],
    }


def risk_incomplete() -> RiskAlertData:
    """WATCH without quantity, prices, cost assumptions or verified support."""
    return {
        **risk_alert(),
        "asset": "ETH",
        "level": "WATCH",
        "previous_level": "NORMAL",
        "quantity": None,
        "cost_basis_idr": "25000",
        "avg_cost_idr": None,
        "prices": [],
        "idx_vs_busd_pct": None,
        "unrealized_idr": None,
        "unrealized_pct": None,
        "exit_pnl_idr": None,
        "checklist": [
            check(1, "candle_close_drop", "yes"),
            check(2, "support_break", "unknown"),
            check(3, "beyond_noise", "yes"),
            check(4, "selling_pressure", "no"),
            check(5, "higher_tf_weak", "yes"),
            check(6, "weaker_than_market", "no"),
            check(7, "risk_off", "no"),
            check(8, "verified_bad_news", "no"),
            check(9, "liquidity_worse", "unknown"),
            check(10, "position_impact", "unknown"),
        ],
        "counts": {},
        "scenarios": [
            scenario("normal", "50000000", -2.0, None),
            scenario("bearish", "49000000", -4.0, None),
            scenario("severe", None, None, None),
            scenario("recovery", None, None, None),
        ],
        "assumptions": {},
        "verified_support": False,
    }


def risk_gate_failed() -> RiskAlertData:
    return {
        **risk_alert(),
        "level": "INSUFFICIENT",
        "previous_level": "HIGH",
        "checklist": [],
        "counts": {},
        "scenarios": [],
        "insufficient": ["price_stale", "warmup"],
    }


def risk_unanswered() -> RiskAlertData:
    return {
        **risk_alert(),
        "asset": "ETH",
        "level": "INSUFFICIENT",
        "previous_level": None,
        "counts": {"yes": 2, "no": 3, "unknown": 5},
        "insufficient": [],
    }


def reminder() -> dict[str, Any]:
    return {**risk_alert(), "level_since": iso(NOW - timedelta(days=1))}


def opportunity() -> OpportunityData:
    """TELEGRAM_COMMAND_DESIGN §8 A, on 1h (SPEC E2-15)."""
    return {
        "opportunity_id": "0b8f6c1e-5b7a-4f43-9a51-0c6f3cbb1d2e",
        "asset": "SOL",
        "timeframe": "1h",
        "created_at": iso(datetime(2026, 12, 9, 7, 0, 20, tzinfo=UTC)),
        "expires_at": iso(datetime(2026, 12, 9, 11, 0, tzinfo=UTC)),
        "prices": [
            {"ref": "IDX", "price_idr": "2351000", "age_s": 20, "stale": False},
            {"ref": "BUSD", "price_idr": "2346900", "age_s": 5, "stale": False},
        ],
        "idx_vs_busd_pct": 0.1747,
        "setup": {"name": "pattern.bullish_engulfing", "location": "support", "detector_version": 1},
        "checks": [
            {"code": "near_sr", "passed": True, "value": "2330000", "text": "dekat support Rp2.330.000"},
            {"code": "prior_trend", "passed": True, "value": "down", "text": "tren sebelumnya turun"},
            {"code": "volume", "passed": True, "value": "1.8", "text": "volume 1,8×"},  # noqa: RUF001
            {"code": "rsi", "passed": True, "value": "38", "text": "RSI 38 naik"},
            {"code": "macd", "passed": True, "value": None, "text": "MACD histogram naik"},
            {"code": "ema", "passed": False, "value": None, "text": "close di atas EMA50 + 0,5 ATR"},
            {"code": "size", "passed": True, "value": None, "text": "body ≥ 0,5 ATR"},
            {"code": "mtf", "passed": None, "value": None, "text": "4h belum close"},
            {"code": "regime", "passed": True, "value": "62", "text": "volatilitas normal (persentil 62)"},
        ],
        "checks_passed": 7,
        "checks_known": 8,
        "watch_zone_low_idr": "2335000",
        "watch_zone_high_idr": "2351000",
        "invalidation_idr": "2318000",
        "reference_levels": [{"name": "R1", "price_idr": "2395000"}, {"name": "R2", "price_idr": "2440000"}],
        "costs": {
            "name": "ajaib_assumed_v1",
            "fee": 0.003,
            "slippage": 0.001,
            "sell_tax": 0.0021,
            "round_trip": 0.0101,
        },
        "break_even_idr": "2374887.5",
        "chase_limit_idr": "2380000",
        "stats": {
            "passes_claim_rule": True,
            "n_oos": 212,
            "hit_rate": 0.54,
            "wilson_lo": 0.47,
            "wilson_hi": 0.61,
            "mean_net": 0.0018,
        },
        "grade": "B",
    }


def opportunity_incomplete() -> dict[str, Any]:
    return {
        **opportunity(),
        "prices": [],
        "idx_vs_busd_pct": None,
        "setup": {"name": "pattern.bullish_engulfing", "detector_version": 1},
        "checks": [],
        "checks_passed": 0,
        "checks_known": 0,
        "reference_levels": [],
        "costs": {},
        "break_even_idr": None,
        "stats": None,
        "grade": "",
    }


def news_critical() -> NewsAlertData:
    """TELEGRAM_COMMAND_DESIGN §8 D: confirmed, official source, touching USDT and Indodax."""
    return {
        "item_id": 812,
        "cluster_id": 800,
        "title": "Indodax menghentikan sementara penarikan setelah gangguan dompet",
        "url": "https://indodax.com/news/penarikan?id=1&src=rss",
        "sources": [{"name": "Indodax", "tier": "official"}, {"name": "CoinDesk", "tier": "crypto_media"}],
        "published_at": iso(datetime(2026, 12, 8, 23, 12, tzinfo=UTC)),
        "first_seen_at": iso(datetime(2026, 12, 8, 23, 14, tzinfo=UTC)),
        "assets": ["USDT"],
        "exchanges": ["indodax"],
        "impact": "VERY_NEGATIVE",
        "reason": {"categories": ["exchange_operations"], "verification": "official", "confirmations": 2},
        "confirmed": True,
        "reaction": {
            "asset": "BTC",
            "change_pct": -2.1,
            "minutes": 15,
            "volume_ratio": 3.4,
            "moved_before": False,
        },
        "related_positions": [
            {"asset": "BTC", "cost_basis_idr": "10000"},
            {"asset": "ETH", "cost_basis_idr": "25000"},
        ],
        "assessed_by": "rules",
    }


def news_incomplete() -> dict[str, Any]:
    return {
        **news_critical(),
        "sources": [],
        "published_at": None,
        "assets": [],
        "exchanges": [],
        "reason": {},
        "reaction": None,
        "related_positions": [],
        "assessed_by": "rules+llm",
        "url": "javascript:alert(1)",
    }


def news_important() -> NewsAlertData:
    return {
        **news_critical(),
        "title": "Peretas dikabarkan menguras dompet panas sebuah exchange",
        "url": "https://www.coindesk.com/markets/2026/12/09/hack",
        "sources": [{"name": "CoinDesk"}],
        "assets": ["BTC"],
        "exchanges": ["indodax"],
        "impact": "UNCERTAIN",
        "reason": {"categories": ["security_exploits"], "verification": "unverified", "confirmations": 1},
        "confirmed": False,
        "reaction": None,
        "related_positions": [{"asset": "BTC", "cost_basis_idr": "10000"}],
    }


def report() -> PortfolioReportData:
    """TELEGRAM_COMMAND_DESIGN §8 C, at 07:10 (SPEC E2-5)."""
    return {
        "report_date": "2026-12-09",
        "generated_at": iso(REPORT_AT),
        "portfolio": "utama",
        "totals": {
            "open_cost_idr": "35000",
            "value_idr": "10240",
            "value_ref": "IDX",
            "value_partial": True,
            "unrealized_idr": "240",
            "unrealized_pct": 2.4,
            "realized_idr": "1000",
            "realized_24h_idr": "0",
            "incomplete": [{"asset": "ETH", "count": 1, "reason": "quantity"}],
        },
        "assets": [
            {"asset": "BTC", "value_idr": "10240", "unrealized_pct": 2.4, "risk_level": "NORMAL"},
            {"asset": "ETH", "value_idr": None, "unrealized_pct": None, "risk_level": "WATCH"},
        ],
        "market": {
            "btc_24h_pct": -1.1,
            "usdt_idr": "18414",
            "jisdor_idr": "18380",
            "fear_greed": {"value": 44, "value_7d": 51, "classification": "Fear"},
        },
        "news": {"confirmed_24h": 2, "touching_user_24h": 1},
        "setups_unvalidated_24h": 3,
        "light_signals_24h": {"volume_anomaly": 4, "community_spike": 1},
        "paper_7d": {"trades": 5, "mean_net_pct": -0.2},
        "assumptions": {"fee": 0.003, "slippage": 0.001, "sell_tax": 0.0021},
    }


def report_empty() -> PortfolioReportData:
    return {
        "report_date": "2026-12-09",
        "generated_at": iso(REPORT_AT),
        "portfolio": "utama",
        "totals": {"open_cost_idr": "0", "realized_idr": "1000", "realized_24h_idr": None, "incomplete": []},
        "assets": [],
        "market": {},
        "news": {},
        "setups_unvalidated_24h": None,
        "light_signals_24h": {},
        "paper_7d": None,
        "assumptions": {},
    }


def report_without_prices() -> PortfolioReportData:
    base = report()
    unpriced = {"value_idr": None, "unrealized_pct": None}
    return {
        **base,
        "totals": {
            **base["totals"],
            "value_idr": None,
            "value_ref": None,
            "value_partial": False,
            "unrealized_idr": None,
            "unrealized_pct": None,
        },
        "assets": [
            {"asset": "BTC", **unpriced, "risk_level": None},
            {"asset": "ETH", **unpriced, "risk_level": "WATCH"},
        ],
        "market": {"btc_24h_pct": None, "usdt_idr": None, "jisdor_idr": None, "fear_greed": None},
    }


def price_member(
    timeframe: str, severity: str, move_pct: float, z: float, opened: datetime, **extra: Any
) -> dict[str, Any]:
    return {
        "alert_id": f"{timeframe}-{severity}",
        "kind": "price_movement",
        "timeframe": timeframe,
        "severity": severity,
        "candle_open_time": iso(opened),
        "metrics": {"pair": "BTCUSDT", "exchange": "binance", "move_pct": move_pct, "z": z, **extra},
    }


def market_move() -> MarketMoveData:
    hour = price_member(
        "1h", "MODERATE", -2.6, -3.1, NOW - timedelta(hours=1, minutes=20), prev_close=97500.0, close=94965.0
    )
    hour["confirmation"] = {"cross_check": {"sources": {}, "divergent": []}}
    quarter = price_member(
        "15m", "HIGH", -2.1, -4.8, NOW - timedelta(minutes=20), prev_close=97000.0, close=94963.0
    )
    quarter["confirmation"] = {
        "cross_check": {"sources": {"okx": {"deviation_bps": 3.0, "threshold_bps": 50.0}}, "divergent": []}
    }
    volume = {
        "alert_id": "v15",
        "kind": "volume_anomaly",
        "timeframe": "15m",
        "severity": "MODERATE",
        "candle_open_time": iso(NOW - timedelta(minutes=20)),
        "metrics": {"pair": "BTCUSDT", "exchange": "binance", "volume": 812.4, "ratio": 3.2, "z": 4.2},
    }
    return {"asset": "BTC", "direction": "down", "held": True, "members": [hour, quarter, volume]}


def digest() -> DigestData:
    watch = {
        **risk_alert(),
        "asset": "ETH",
        "level": "WATCH",
        "previous_level": "NORMAL",
        "counts": {"yes": 3, "no": 6, "unknown": 1},
        "prices": [{"ref": "IDX", "price_idr": "52000000", "age_s": 20, "stale": False}],
        "scenarios": [scenario("bearish", "49900000", -4.0, "-1100")],
    }
    early = {
        **opportunity(),
        "created_at": iso(datetime(2026, 12, 8, 23, 0, 20, tzinfo=UTC)),
        "expires_at": iso(datetime(2026, 12, 9, 3, 0, tzinfo=UTC)),
    }
    move = {
        "asset": "ADA",
        "direction": "down",
        "held": False,
        "members": [price_member("1h", "HIGH", -4.2, -5.1, TICK - timedelta(hours=1))],
    }
    return {
        "since": iso(TICK - timedelta(hours=8)),
        "until": iso(TICK),
        "full": [
            {"kind": "risk_level_changed", "requested_at": iso(TICK - timedelta(minutes=50)), "data": watch},
            {"kind": "opportunity_report", "requested_at": iso(TICK - timedelta(minutes=59)), "data": early},
        ],
        "short": [
            {
                "kind": "news_important",
                "requested_at": iso(TICK - timedelta(minutes=44)),
                "data": news_important(),
            },
            {"kind": "market_move", "requested_at": iso(TICK - timedelta(minutes=5)), "data": move},
        ],
        "remaining": 3,
    }


def catchup() -> dict[str, Any]:
    move = {
        "asset": "BTC",
        "direction": "down",
        "held": True,
        "members": [price_member("15m", "HIGH", -2.1, -4.8, NOW - timedelta(minutes=30))],
    }
    return {
        "items": [
            {
                "kind": "risk_level_changed",
                "requested_at": iso(NOW - timedelta(minutes=15)),
                "data": risk_alert(),
            },
            {"kind": "market_move", "requested_at": iso(NOW - timedelta(minutes=13)), "data": move},
        ],
        "remaining": 2,
        "max_per_hour": 6,
    }


def samples() -> SamplesReplyData:
    return {
        "days": 3,
        "counts": {"market_move": 40, "risk_level_changed": 12, "opportunity_report": 0, "news_important": 2},
        "alias": None,
        "sample": {"kind": "market_move", "requested_at": iso(NOW - timedelta(minutes=20))},
    }


def watchlist() -> WatchlistReplyData:
    return {
        "action": "list",
        "entries": [
            {"asset": "SOL", "source": "user", "pinned": True},
            {"asset": "ADA", "source": "user", "pinned": True},
            {"asset": "BTC", "source": "holding"},
            {"asset": "ETH", "source": "holding"},
            {"asset": "BNB", "source": "seed"},
            {"asset": "XRP", "source": "seed"},
            {"asset": "DOGE", "source": "universe", "rank": 2},
            {"asset": "TRX", "source": "universe", "rank": 1},
        ],
        "asset": None,
        "reason": None,
    }


def detail() -> DetailContext:
    return {
        "risk": {**risk_alert(), "level_since": iso(NOW - timedelta(hours=1, minutes=20))},
        "technical": {
            "trends": {"15m": "down", "1h": "down", "4h": "flat"},
            "s1_idr": "1440000000",
            "s1_atr": 0.8,
            "r1_idr": "1480000000",
            "rsi_1h": 34.6,
            "atr_pct_1h": 1.12,
        },
        "news": [{"title": "SEC menggugat exchange besar", "first_seen_at": iso(NOW - timedelta(hours=3))}],
    }


# --- golden texts -----------------------------------------------------------------------------------------

RISK_TEXT = """\
🔴 <b>PORTFOLIO RISK ALERT</b> · BTC · HIGH RISK (naik dari ELEVATED)
09 Des 2026 14:20 WIB
Posisi: 0,00000667 BTC · modal Rp10.000 · rata-rata Rp1.499.250.375
Harga: IDX Rp1.452.000.000 (umur 15 dtk) · BUSD selisih −0,10%
P/L belum terealisasi: −Rp315 (−3,2%) · setelah biaya keluar (perkiraan): −Rp374

Cek 10 pertanyaan: 7 ya (✔) · 2 tidak (✖) · 1 tidak diketahui (?)
✔ candle 1h close turun · ✔ support Rp1.460.000.000 tembus · ✔ gerak 2,4× ATR · ✔ volume jual 1,7×
✔ 4h melemah · ✔ lebih lemah dari pasar · ✖ pasar risk-off · ? berita: layanan berita tidak aktif
✔ likuiditas menipis · ✖ dampak besar ke posisi (porsi 28% dari modal portofolio)

Skenario (harga · P/L setelah biaya keluar):
• Normal: Rp1.430.000.000 (−1,5%) · −Rp520
• Bearish: Rp1.405.000.000 (−3,2%) · −Rp686 ← level evaluasi cut-loss
• Severe: Rp1.340.000.000 (−7,7%) · −Rp1.117
• Recovery: impas di Rp1.508.452.600 (+3,9%) · R1 Rp1.480.000.000
Asumsi: fee 0,30%, pajak 0,21%, slippage 0,10%. Level bukan jaminan harga eksekusi; harga bisa melompat.

Yang perlu Anda putuskan: batas kerugian untuk posisi ini. Catat keputusan dengan /catat BTC ...
Bukan perintah jual. Sistem tidak memasang order.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

RISK_INCOMPLETE_TEXT = """\
🟡 <b>PORTFOLIO RISK ALERT</b> · ETH · WATCH (naik dari NORMAL)
09 Des 2026 14:20 WIB
Posisi: jumlah belum diketahui · modal Rp25.000 · rata-rata belum diketahui
Harga: belum tersedia
P/L belum terealisasi: belum diketahui · setelah biaya keluar (perkiraan): belum diketahui

Cek 10 pertanyaan: 3 ya (✔) · 4 tidak (✖) · 3 tidak diketahui (?)
✔ candle 1h close turun · ? support terverifikasi belum ada · ✔ gerak di luar noise · ✖ volume jual
✔ 4h melemah · ✖ lebih lemah dari pasar · ✖ pasar risk-off · ✖ berita negatif terverifikasi
? snapshot order book belum ada · ? kuantitas posisi belum diisi

Skenario (harga · P/L setelah biaya keluar; tanpa support terverifikasi):
• Normal: Rp50.000.000 (−2,0%) · P/L belum diketahui
• Bearish: Rp49.000.000 (−4,0%) · P/L belum diketahui ← level evaluasi cut-loss
• Severe: belum diketahui
• Recovery: belum diketahui
Asumsi: fee belum diketahui, pajak belum diketahui, slippage belum diketahui. Level bukan jaminan harga \
eksekusi; harga bisa melompat.

Yang perlu Anda putuskan: batas kerugian untuk posisi ini. Catat keputusan dengan /catat ETH ...
Bukan perintah jual. Sistem tidak memasang order.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

RISK_GATE_TEXT = """\
⚪ <b>PORTFOLIO RISK</b> · BTC · BELUM CUKUP BUKTI (sebelumnya HIGH RISK)
09 Des 2026 14:20 WIB
Data yang kurang:
• harga referensi utama lebih tua dari 180 detik
• indikator 1h belum stabil (kurang dari 150 candle)
Tidak ada peringatan penurunan yang bisa disimpulkan dari data ini.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""

RISK_UNANSWERED_TEXT = """\
⚪ <b>PORTFOLIO RISK</b> · ETH · BELUM CUKUP BUKTI
09 Des 2026 14:20 WIB
Data yang kurang: 5 pertanyaan tidak bisa dijawab
Cek 10 pertanyaan: 2 ya (✔) · 3 tidak (✖) · 5 tidak diketahui (?)
Tidak ada peringatan penurunan yang bisa disimpulkan dari data ini.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""

REMINDER_TEXT = """\
⏰ <b>BTC</b> masih HIGH RISK sejak 08 Des 2026 14:20 WIB (1 hari) dan belum ada catatan keputusan. Catat \
dengan /catat BTC ...
Level evaluasi cut-loss (Bearish): Rp1.405.000.000 · harga IDX Rp1.452.000.000 (umur 15 dtk)
Bukan perintah jual. Sistem tidak memasang order.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""

OPPORTUNITY_TEXT = """\
📈 <b>MARKET OPPORTUNITY REPORT</b> · SOL 1h
Waktu: 09 Des 2026 14:00 WIB · berlaku sampai 18:00 WIB
Harga: IDX Rp2.351.000 (umur 20 dtk) · BUSD Rp2.346.900 (selisih +0,17%)

Setup: Bullish Engulfing di support (detektor v1)
Bukti (7/8): ✔ dekat support Rp2.330.000 · ✔ tren sebelumnya turun · ✔ volume 1,8× · ✔ RSI 38 naik · \
✔ MACD histogram naik · ✔ body ≥ 0,5 ATR · ✔ volatilitas normal (persentil 62)
  ✖ close di atas EMA50 + 0,5 ATR
  ? 4h belum close
Zona pantau: Rp2.335.000–Rp2.351.000
Invalidasi tesis: close 1h di bawah Rp2.318.000
Level acuan: R1 Rp2.395.000 · R2 Rp2.440.000

Biaya pulang-pergi (asumsi): fee 0,30% × 2 + pajak jual 0,21% + slippage 0,10% × 2 ≈ 1,01% · impas \
Rp2.374.888
Statistik historis (out-of-sample): n=212 · untung bersih 54% (95%: 47–61%) · rata-rata bersih +0,18%
Kualitas bukti: B (menilai bukti, bukan peluang profit)
⚠️ Jangan kejar bila harga sudah di atas Rp2.380.000.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

OPPORTUNITY_INCOMPLETE_TEXT = """\
📈 <b>MARKET OPPORTUNITY REPORT</b> · SOL 1h
Waktu: 09 Des 2026 14:00 WIB · berlaku sampai 18:00 WIB
Harga: belum tersedia

Setup: Bullish Engulfing (detektor v1)
Bukti (0/0): belum tersedia
Zona pantau: Rp2.335.000–Rp2.351.000
Invalidasi tesis: close 1h di bawah Rp2.318.000
Level acuan: belum tersedia

Biaya pulang-pergi (asumsi): belum tersedia · impas belum diketahui
Statistik historis: belum cukup bukti
Kualitas bukti: belum diketahui (menilai bukti, bukan peluang profit)
⚠️ Jangan kejar bila harga sudah di atas Rp2.380.000.
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

NEWS_TEXT = """\
🚨 <b>CRITICAL NEWS ALERT</b> · TERKONFIRMASI
Indodax menghentikan sementara penarikan setelah gangguan dompet
Sumber: Indodax + CoinDesk · terbit 06:12 WIB · terlihat sistem 06:14 WIB
Terdampak: USDT, Indodax
Kelas dampak: VERY NEGATIVE · alasan: operasional exchange, sumber resmi · dinilai aturan (tanpa LLM)
Reaksi harga sejak terbit: BTC −2,1% (15 m) · volume 3,4× normal
Posisi Anda yang terkait: BTC (modal Rp10.000), ETH (modal Rp25.000)
Waktu berita dan gerak harga berdekatan; itu belum membuktikan sebab.
https://indodax.com/news/penarikan?id=1&amp;src=rss
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

NEWS_INCOMPLETE_TEXT = """\
🚨 <b>CRITICAL NEWS ALERT</b> · TERKONFIRMASI
Indodax menghentikan sementara penarikan setelah gangguan dompet
Sumber: belum diketahui · terbit belum diketahui · terlihat sistem 06:14 WIB
Terdampak: belum diketahui
Kelas dampak: VERY NEGATIVE · alasan: verifikasi belum diketahui · dinilai aturan + LLM
Reaksi harga sejak terbit: belum ada data
Posisi Anda yang terkait: tidak ada
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""

NEWS_IMPORTANT_TEXT = """\
⚠️ <b>BERITA PENTING</b> · BELUM TERKONFIRMASI
Jangan bertindak hanya berdasarkan berita ini.
Peretas dikabarkan menguras dompet panas sebuah exchange
Sumber: CoinDesk · terbit 06:12 WIB · terlihat sistem 06:14 WIB
Terdampak: BTC, Indodax
Kelas dampak: UNCERTAIN · alasan: keamanan dan exploit, belum terkonfirmasi · dinilai aturan (tanpa LLM)
Reaksi harga sejak terbit: belum ada data
Posisi Anda yang terkait: BTC (modal Rp10.000)
https://www.coindesk.com/markets/2026/12/09/hack
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""

REPORT_TEXT = """\
📊 <b>DAILY PORTFOLIO REPORT</b> · Rabu, 09 Des 2026 07:10 WIB
Modal terbuka Rp35.000 · nilai (IDX) Rp10.240 untuk aset yang lengkap · belum terealisasi +Rp240 (+2,4%)
Terealisasi: +Rp1.000 total · +Rp0 dalam 24 jam
Data: belum lengkap (ETH: 1 transaksi menunggu kuantitas)

Per aset: BTC +2,4% · NORMAL | ETH nilai belum bisa dihitung · WATCH
Pasar 24 jam: BTC −1,1% · USDT/IDR 18.414 (JISDOR 18.380) · Fear &amp; Greed 44 (turun dari 51)
Berita terkonfirmasi: 2 (1 menyangkut aset Anda)
Setup teknikal belum tervalidasi (info saja): 3
Sinyal ringan 24 jam: anomali volume 4 · lonjakan mention komunitas 1
Paper trading 7 hari: 5 trade · rata-rata bersih −0,2%

IDX = Indodax, BUSD = Binance USDT × USDT/IDR. Informasi, bukan saran."""  # noqa: RUF001

REPORT_EMPTY_TEXT = """\
📊 <b>DAILY PORTFOLIO REPORT</b> · Rabu, 09 Des 2026 07:10 WIB
Modal terbuka Rp0 · belum ada posisi terbuka
Terealisasi: +Rp1.000 total · dalam 24 jam belum diketahui
Data: lengkap

Pasar 24 jam: belum tersedia
Berita terkonfirmasi: belum tersedia
Setup teknikal belum tervalidasi (info saja): belum tersedia
Sinyal ringan 24 jam: anomali volume belum tersedia · lonjakan mention komunitas belum tersedia

IDX = Indodax, BUSD = Binance USDT × USDT/IDR. Informasi, bukan saran."""  # noqa: RUF001

REPORT_UNPRICED_TEXT = """\
📊 <b>DAILY PORTFOLIO REPORT</b> · Rabu, 09 Des 2026 07:10 WIB
Modal terbuka Rp35.000 · nilai belum bisa dihitung · belum terealisasi belum diketahui
Terealisasi: +Rp1.000 total · +Rp0 dalam 24 jam
Data: belum lengkap (ETH: 1 transaksi menunggu kuantitas)

Per aset: BTC nilai belum bisa dihitung · risiko belum dinilai | ETH nilai belum bisa dihitung · WATCH
Pasar 24 jam: BTC belum diketahui · USDT/IDR belum diketahui (JISDOR belum tersedia) · Fear &amp; Greed \
belum tersedia
Berita terkonfirmasi: 2 (1 menyangkut aset Anda)
Setup teknikal belum tervalidasi (info saja): 3
Sinyal ringan 24 jam: anomali volume 4 · lonjakan mention komunitas 1
Paper trading 7 hari: 5 trade · rata-rata bersih −0,2%

IDX = Indodax, BUSD = Binance USDT × USDT/IDR. Informasi, bukan saran."""  # noqa: RUF001

DIGEST_TEXT = """\
🗂 <b>DIGEST</b> · 07:00 WIB · 7 item (tanpa suara)
<b>Risiko</b>
• ETH WATCH (naik dari NORMAL) · 3 ya · 1 tidak diketahui · /detail ETH
  harga IDX Rp52.000.000 (umur 20 dtk) · Bearish Rp49.900.000 ← level evaluasi cut-loss
<b>Peluang</b> (bukti A/B)
• SOL 1h Bullish Engulfing · grade B · berlaku s/d 10:00 WIB
  Zona pantau Rp2.335.000–Rp2.351.000 · invalidasi: close 1h di bawah Rp2.318.000 · jangan kejar di atas \
Rp2.380.000
<b>Berita</b>
• ⚠️ BELUM TERKONFIRMASI, jangan bertindak hanya berdasarkan ini: Peretas dikabarkan menguras dompet panas \
sebuah exchange (CoinDesk, 06:12 WIB)
<b>Pergerakan aset yang tidak dipegang</b>
• ADA 1h −4,2% (5,1σ)
… dan 3 item lain (ringkasan di laporan harian)
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

CATCHUP_TEXT = """\
⏳ <b>PESAN P1 TERTUNDA</b> · 4 pesan ditahan karena batas 6/jam
• 14:05 WIB · BTC HIGH RISK (naik dari ELEVATED) · 7 ya · 1 tidak diketahui · /detail BTC
• 14:07 WIB · BTC 15m −2,1% (4,8σ) · aset dipegang
… dan 2 pesan lain
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

MARKET_TEXT = """\
🟠 <b>PERGERAKAN PASAR · BTC TURUN</b> · HIGH
📌 Aset ini ada di portofolio Anda.
Pasar: BTCUSDT (Binance)
• 15m · HIGH: −2,10% (4,8σ) · 97.000,00 → 94.963,00 · candle 14:00 WIB · cek silang ✅
• 1h · MODERATE: −2,60% (3,1σ) · 97.500,00 → 94.965,00 · candle 13:00 WIB · tanpa pembanding
• Volume 15m · MODERATE: 3,2× median (z = 4,2) · candle 14:00 WIB
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""  # noqa: RUF001

SAMPLES_TEXT = """\
🧪 <b>CONTOH PESAN SHADOW</b> · 3 hari terakhir
Jenis pesan baru disimpan sebagai contoh dan belum dikirim otomatis.
• risiko portofolio (B): 12
• peluang pasar (A): 0
• berita belum terkonfirmasi: 2
• pergerakan pasar: 40
Contoh terbaru: pergerakan pasar · 09 Des 2026 14:00 WIB
Lihat contoh: /contoh risiko · peluang · berita · laporan · digest · pasar"""

WATCHLIST_TEXT = """\
👀 <b>WATCHLIST</b> · 8 aset dipantau · 09 Des 2026 14:20 WIB
Pengguna: SOL, ADA
Dipegang: BTC, ETH
Bawaan: BNB, XRP
Universe (volume 24 jam teratas): TRX, DOGE
Ubah: /watchlist tambah ASET · /watchlist hapus ASET (hanya entri pengguna)"""

DETAIL_TEXT = """\
Risiko: HIGH RISK sejak 09 Des 2026 13:00 WIB · 7 ya · 2 tidak · 1 tidak diketahui (risk_rules v1)
Skenario: Normal Rp1.430.000.000 · Bearish Rp1.405.000.000 ← cut-loss · Severe Rp1.340.000.000 · impas \
Rp1.508.452.600
Teknikal: tren 15m turun · 1h turun · 4h datar · S1 Rp1.440.000.000 (0,8 ATR) · R1 Rp1.480.000.000 · RSI 1h \
34,6 · ATR% 1h 1,12
Berita terkonfirmasi 24 jam: 1 · SEC menggugat exchange besar
Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."""


# --- golden tests -----------------------------------------------------------------------------------------


def test_risk_alert_is_the_design_template() -> None:
    assert text(K.RISK_LEVEL_CHANGED, risk_alert()) == RISK_TEXT


def test_risk_alert_with_missing_quantity_prices_and_support() -> None:
    assert text(K.RISK_LEVEL_CHANGED, risk_incomplete()) == RISK_INCOMPLETE_TEXT


def test_failed_data_gate_gives_the_insufficient_variant() -> None:
    assert text(K.RISK_LEVEL_CHANGED, risk_gate_failed()) == RISK_GATE_TEXT


def test_too_many_unknown_answers_give_the_insufficient_variant() -> None:
    assert text(K.RISK_LEVEL_CHANGED, risk_unanswered()) == RISK_UNANSWERED_TEXT


def test_risk_level_changes_downwards_and_without_history() -> None:
    lower = text(K.RISK_LEVEL_CHANGED, {**risk_alert(), "level": "ELEVATED", "previous_level": "HIGH"})
    assert lower.startswith("🟠 <b>PORTFOLIO RISK ALERT</b> · BTC · ELEVATED RISK (turun dari HIGH)\n")
    critical = text(K.RISK_LEVEL_CHANGED, {**risk_alert(), "level": "CRITICAL", "previous_level": None})
    assert critical.startswith("🚨 <b>PORTFOLIO RISK ALERT</b> · BTC · CRITICAL RISK\n")
    same = text(K.RISK_LEVEL_CHANGED, {**risk_alert(), "previous_level": "HIGH"})
    assert "(naik dari" not in same.splitlines()[0]
    assert "(turun dari" not in same.splitlines()[0]
    after_gap = text(K.RISK_LEVEL_CHANGED, {**risk_alert(), "previous_level": "INSUFFICIENT"})
    assert after_gap.splitlines()[0].endswith("HIGH RISK (sebelumnya BELUM CUKUP BUKTI)")
    warned = text(K.RISK_LEVEL_CHANGED, {**risk_alert(), "slippage_warning": True})
    assert "⚠️ Posisi besar dibanding depth order book 1%: slippage bisa jauh lebih besar." in warned


def test_risk_checks_are_shown_in_question_order() -> None:
    shuffled = {**risk_alert(), "checklist": list(reversed(risk_alert()["checklist"]))}
    assert text(K.RISK_LEVEL_CHANGED, shuffled) == RISK_TEXT


def test_reminder_names_the_level_its_start_and_the_note_command() -> None:
    assert text(K.RISK_REMINDER, reminder()) == REMINDER_TEXT
    bare = text(K.RISK_REMINDER, {"asset": "SOL", "level": "CRITICAL"})
    assert bare == (
        "⏰ <b>SOL</b> masih CRITICAL RISK dan belum ada catatan keputusan. Catat dengan /catat SOL ...\n"
        f"Bukan perintah jual. Sistem tidak memasang order.\n{DISCLAIMER}"
    )


def test_opportunity_is_the_design_template() -> None:
    assert text(K.OPPORTUNITY_REPORT, opportunity()) == OPPORTUNITY_TEXT


def test_opportunity_with_missing_inputs() -> None:
    assert text(K.OPPORTUNITY_REPORT, opportunity_incomplete()) == OPPORTUNITY_INCOMPLETE_TEXT


def test_statistics_need_a_passing_claim_rule() -> None:
    stats = {**(opportunity()["stats"] or {}), "passes_claim_rule": False}
    failing = {**opportunity(), "stats": stats, "grade": "C"}
    out = text(K.OPPORTUNITY_REPORT, failing)
    assert "Statistik historis: belum cukup bukti" in out
    assert "n=212" not in out
    assert "Kualitas bukti: C (menilai bukti, bukan peluang profit)" in out
    unknown_rule = {**opportunity(), "stats": {"n_oos": 500, "hit_rate": 0.9}}
    assert "Statistik historis: belum cukup bukti" in text(K.OPPORTUNITY_REPORT, unknown_rule)


def test_opportunity_check_without_text_uses_the_code_label_and_value() -> None:
    checks = [
        {"code": "rsi", "passed": True, "value": "38", "text": ""},
        {"code": "mtf", "passed": None, "value": None, "text": " "},
    ]
    out = text(
        K.OPPORTUNITY_REPORT, {**opportunity(), "checks": checks, "checks_passed": 1, "checks_known": 1}
    )
    assert "Bukti (1/1): ✔ RSI 38\n  ? candle timeframe lebih tinggi\n" in out


def test_opportunity_expiring_on_another_day_shows_the_day() -> None:
    late = {**opportunity(), "expires_at": iso(datetime(2026, 12, 9, 20, 0, tzinfo=UTC))}
    assert "berlaku sampai 10 Des 03:00 WIB" in text(K.OPPORTUNITY_REPORT, late)


def test_critical_news_is_the_design_template() -> None:
    assert text(K.NEWS_CRITICAL, news_critical(), NEWS_AT) == NEWS_TEXT


def test_critical_news_with_missing_inputs() -> None:
    assert text(K.NEWS_CRITICAL, news_incomplete(), NEWS_AT) == NEWS_INCOMPLETE_TEXT


def test_important_news_is_marked_unconfirmed() -> None:
    assert text(K.NEWS_IMPORTANT, news_important(), NEWS_AT) == NEWS_IMPORTANT_TEXT


def test_news_is_never_called_confirmed_without_confirmation() -> None:
    out = text(K.NEWS_CRITICAL, {**news_critical(), "confirmed": False}, NEWS_AT)
    assert out.startswith("⚠️ <b>CRITICAL NEWS ALERT</b> · BELUM TERKONFIRMASI\n")
    assert "· TERKONFIRMASI" not in out
    assert "Jangan bertindak hanya berdasarkan berita ini." in out
    confirmed = text(K.NEWS_IMPORTANT, {**news_important(), "confirmed": True}, NEWS_AT)
    assert confirmed.startswith("📰 <b>BERITA PENTING</b> · TERKONFIRMASI\n")


def test_news_reaction_and_confirmation_wording() -> None:
    moved = {**news_critical(), "reaction": {"asset": "ETH", "change_pct": 1.26, "moved_before": True}}
    out = text(K.NEWS_CRITICAL, moved, NEWS_AT)
    assert "Reaksi harga sejak terbit: ETH +1,3% · harga bergerak sebelum berita\n" in out
    two = {**news_critical(), "reason": {"categories": [], "verification": "confirmed", "confirmations": 3}}
    assert "· alasan: 3 publisher independen ·" in text(K.NEWS_CRITICAL, two, NEWS_AT)
    yesterday = {**news_critical(), "published_at": iso(datetime(2026, 12, 7, 23, 0, tzinfo=UTC))}
    assert "terbit 08 Des 06:00 WIB" in text(K.NEWS_CRITICAL, yesterday, NEWS_AT)


def test_portfolio_report_is_the_design_template() -> None:
    assert text(K.REPORT_PORTFOLIO_DAILY, report(), REPORT_AT) == REPORT_TEXT


def test_portfolio_report_without_positions() -> None:
    assert text(K.REPORT_PORTFOLIO_DAILY, report_empty(), REPORT_AT) == REPORT_EMPTY_TEXT


def test_portfolio_report_without_prices() -> None:
    assert text(K.REPORT_PORTFOLIO_DAILY, report_without_prices(), REPORT_AT) == REPORT_UNPRICED_TEXT


def test_portfolio_report_names_the_stored_risk_level() -> None:
    data = report()
    levels = ["HIGH", "INSUFFICIENT"]
    data["assets"] = [
        {**item, "risk_level": level} for item, level in zip(data["assets"], levels, strict=True)
    ]
    out = text(K.REPORT_PORTFOLIO_DAILY, data, REPORT_AT)
    assert "BTC +2,4% · HIGH RISK | ETH nilai belum bisa dihitung · BELUM CUKUP BUKTI" in out


def test_portfolio_report_details() -> None:
    no_trades = text(
        K.REPORT_PORTFOLIO_DAILY, {**report(), "paper_7d": {"trades": 0, "mean_net_pct": None}}, REPORT_AT
    )
    assert "Paper trading" not in no_trades
    complete = {**report(), "totals": {**report()["totals"], "incomplete": [], "value_partial": False}}
    out = text(K.REPORT_PORTFOLIO_DAILY, complete, REPORT_AT)
    assert "· nilai (IDX) Rp10.240 · belum terealisasi" in out
    assert "\nData: lengkap\n" in out
    unknown = {**report(), "totals": {"open_cost_idr": "35000"}}
    assert "\nData: belum diketahui\n" in text(K.REPORT_PORTFOLIO_DAILY, unknown, REPORT_AT)
    rising = {**report(), "market": {**report()["market"], "fear_greed": {"value": 60, "value_7d": 51}}}
    assert "Fear &amp; Greed 60 (naik dari 51)" in text(K.REPORT_PORTFOLIO_DAILY, rising, REPORT_AT)
    unchanged = {**report(), "market": {**report()["market"], "fear_greed": {"value": 51, "value_7d": 51}}}
    assert "Fear &amp; Greed 51 (sama dengan 51)" in text(K.REPORT_PORTFOLIO_DAILY, unchanged, REPORT_AT)


def test_digest_groups_items_and_counts_the_rest() -> None:
    assert text(K.DIGEST, digest(), TICK + timedelta(seconds=3)) == DIGEST_TEXT


def test_empty_digest_and_held_moves() -> None:
    empty: DigestData = {"since": iso(TICK), "until": iso(TICK), "full": [], "short": [], "remaining": 0}
    assert (
        text(K.DIGEST, empty)
        == f"🗂 <b>DIGEST</b> · 07:00 WIB · 0 item (tanpa suara)\nTidak ada item.\n{DISCLAIMER}"
    )
    held = digest()
    held["short"][1]["data"]["held"] = True
    out = text(K.DIGEST, held)
    assert "<b>Pergerakan pasar</b>\n• ADA 1h −4,2% (5,1σ) · aset dipegang\n" in out  # noqa: RUF001
    unknown = {**empty, "short": [{"kind": "something_new", "data": {"asset": "BTC"}}]}
    assert "<b>Lainnya</b>\n• something_new · BTC\n" in text(K.DIGEST, unknown)


def test_p1_catchup_lists_held_messages() -> None:
    assert text(K.P1_CATCHUP, catchup()) == CATCHUP_TEXT
    assert text(K.P1_CATCHUP, {}) == (
        "⏳ <b>PESAN P1 TERTUNDA</b> · 0 pesan ditahan karena batas pesan per jam\n"
        f"Tidak ada pesan tertunda.\n{DISCLAIMER}"
    )


def test_market_move_merges_timeframes_and_volume() -> None:
    assert text(K.MARKET_MOVE, market_move()) == MARKET_TEXT


def test_market_move_escalation_and_missing_details() -> None:
    escalated = text(K.MARKET_MOVE, {**market_move(), "escalated_from": 1})
    assert escalated.splitlines()[1] == "<b>UPDATE:</b> naik dari MODERATE"
    named = text(K.MARKET_MOVE, {**market_move(), "escalated_from": "HIGH"})
    assert named.splitlines()[1] == "<b>UPDATE:</b> naik dari HIGH"
    divergent = market_move()
    divergent["members"][1]["confirmation"] = {
        "cross_check": {
            "sources": {"okx": {"deviation_bps": -61.0, "threshold_bps": 50.0}},
            "divergent": ["okx"],
        }
    }
    assert "· candle 14:00 WIB · ⚠ divergen OKX −0,61%" in text(K.MARKET_MOVE, divergent)  # noqa: RUF001
    bare = text(K.MARKET_MOVE, {"asset": "XRP", "direction": "up", "held": False, "members": []})
    assert bare == f"⚠️ <b>PERGERAKAN PASAR · XRP NAIK</b>\nRincian pergerakan: belum tersedia\n{DISCLAIMER}"


def test_samples_reply_counts_shadow_kinds() -> None:
    assert text(K.REPLY_SAMPLES, samples()) == SAMPLES_TEXT
    none: SamplesReplyData = {"days": 3, "counts": {}, "alias": None, "sample": None}
    assert "Belum ada contoh dalam 3 hari terakhir." in text(K.REPLY_SAMPLES, none)


def test_samples_reply_shows_the_stored_text_unchanged() -> None:
    sample: SamplesReplyData = {
        "days": 3,
        "counts": {},
        "alias": "risiko",
        "sample": {"kind": "risk_level_changed", "requested_at": iso(NOW), "text": RISK_TEXT},
    }
    head = "🧪 <b>CONTOH (tidak dikirim otomatis)</b> · risiko · 09 Des 2026 14:20 WIB"
    assert text(K.REPLY_SAMPLES, sample) == f"{head}\n\n{RISK_TEXT}"
    missing: SamplesReplyData = {"days": 3, "counts": {}, "alias": "pasar", "sample": None}
    assert text(K.REPLY_SAMPLES, missing) == (
        "🧪 Belum ada contoh pasar dalam 3 hari terakhir.\n"
        "Lihat contoh: /contoh risiko · peluang · berita · laporan · digest · pasar"
    )
    unknown: SamplesReplyData = {"days": 3, "counts": {}, "alias": PAYLOAD, "sample": None}
    assert text(K.REPLY_SAMPLES, unknown).startswith(f"Jenis <code>{ESCAPED}</code> belum dikenal.\n")


def test_watchlist_reply() -> None:
    assert text(K.REPLY_WATCHLIST, watchlist()) == WATCHLIST_TEXT
    empty: WatchlistReplyData = {"action": "list", "entries": [], "asset": None, "reason": None}
    assert "Belum ada aset yang dipantau." in text(K.REPLY_WATCHLIST, empty)


@pytest.mark.parametrize(
    ("action", "reason", "expected"),
    [
        (
            "added",
            None,
            "✅ SOL ditambahkan ke watchlist (entri pengguna). Pemantauan dimulai setelah watchlist "
            "dimuat ulang (≤ 1 menit).",
        ),
        (
            "confirm_remove",
            None,
            "🗑️ Hapus SOL dari watchlist pengguna?\n"
            "Tekan ✅ Ya, hapus dalam 10 menit. Sebelum itu tidak ada yang berubah.",
        ),
        ("removed", None, "🗑️ SOL dihapus dari watchlist pengguna."),
        (
            "problem",
            "unknown_asset",
            "Aset SOL belum dikenal: tidak ada pasar Binance SOLUSDT.\n"
            "Ubah: /watchlist tambah ASET · /watchlist hapus ASET (hanya entri pengguna)",
        ),
        (
            "problem",
            "not_user_entry",
            "SOL bukan entri pengguna, jadi tidak bisa dihapus lewat /watchlist.\n"
            "Ubah: /watchlist tambah ASET · /watchlist hapus ASET (hanya entri pengguna)",
        ),
        (
            "problem",
            "no_such_reason",
            "Perintah watchlist tidak bisa diproses.\n"
            "Ubah: /watchlist tambah ASET · /watchlist hapus ASET (hanya entri pengguna)",
        ),
    ],
)
def test_watchlist_changes(action: str, reason: str | None, expected: str) -> None:
    data = {"action": action, "entries": [], "asset": "SOL", "reason": reason}
    assert text(K.REPLY_WATCHLIST, data) == expected


def test_detail_sections() -> None:
    assert "\n".join(detail_sections(detail())) == DETAIL_TEXT
    empty: DetailContext = {"risk": None, "technical": None, "news": []}
    assert detail_sections(empty) == [
        "Risiko: belum dinilai",
        "Skenario: belum tersedia",
        "Teknikal: belum tersedia",
        "Berita terkonfirmasi 24 jam: 0",
        DISCLAIMER,
    ]
    gap: DetailContext = {"risk": risk_gate_failed(), "technical": {"trends": {}}, "news": []}
    lines = detail_sections(gap)
    assert lines[0] == (
        "Risiko: BELUM CUKUP BUKTI · dinilai 09 Des 2026 14:20 WIB · data kurang: harga referensi utama "
        "lebih tua dari 180 detik; indikator 1h belum stabil (kurang dari 150 candle)"
    )
    assert lines[2] == (
        "Teknikal: tren 15m belum diketahui · 1h belum diketahui · 4h belum diketahui · S1 belum diketahui · "
        "R1 belum diketahui · RSI 1h belum diketahui · ATR% 1h belum diketahui"
    )
    evaluated: DetailContext = {"risk": risk_alert(), "technical": None, "news": []}
    assert detail_sections(evaluated)[0].startswith("Risiko: HIGH RISK dinilai 09 Des 2026 14:20 WIB · 7 ya")


# --- rules for every kind ---------------------------------------------------------------------------------


def test_renderers_and_versions_cover_the_spec_kinds() -> None:
    assert set(ANALYSIS_RENDERERS) == SPEC_KINDS
    assert set(TEMPLATE_VERSIONS) == SPEC_KINDS
    assert all(version >= 1 for version in TEMPLATE_VERSIONS.values())


def test_module_does_not_import_templates_at_import_time() -> None:
    # templates.py will import ANALYSIS_RENDERERS; a module-level import back would be a cycle.
    code = (
        "import sys; import app.notifier.analysis_templates; "
        "assert 'app.notifier.templates' not in sys.modules, 'templates imported'"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=Path(__file__).resolve().parents[2])


@pytest.mark.parametrize("kind", sorted(SPEC_KINDS))
def test_every_kind_renders_without_data(kind: NotificationKind) -> None:
    out = text(kind, {})
    assert out.strip()
    assert len(out) <= MAX_MESSAGE_LENGTH


def advisory_samples() -> list[tuple[NotificationKind, Mapping[str, Any], datetime]]:
    """Templates A, B and D in every variant."""
    return [
        (K.RISK_LEVEL_CHANGED, risk_alert(), NOW),
        (K.RISK_LEVEL_CHANGED, risk_incomplete(), NOW),
        (K.RISK_LEVEL_CHANGED, risk_gate_failed(), NOW),
        (K.RISK_LEVEL_CHANGED, risk_unanswered(), NOW),
        (K.RISK_LEVEL_CHANGED, {}, NOW),
        (K.OPPORTUNITY_REPORT, opportunity(), NOW),
        (K.OPPORTUNITY_REPORT, opportunity_incomplete(), NOW),
        (K.OPPORTUNITY_REPORT, {}, NOW),
        (K.NEWS_CRITICAL, news_critical(), NEWS_AT),
        (K.NEWS_CRITICAL, news_incomplete(), NEWS_AT),
        (K.NEWS_IMPORTANT, news_important(), NEWS_AT),
        (K.NEWS_IMPORTANT, {}, NEWS_AT),
    ]


def test_templates_a_b_d_end_with_the_disclaimer() -> None:
    for kind, data, produced_at in advisory_samples():
        assert text(kind, data, produced_at).endswith(f"\n{DISCLAIMER}"), kind


def test_risk_messages_never_say_sell_now() -> None:
    risk_data: list[Mapping[str, Any]] = [
        risk_alert(),
        risk_incomplete(),
        risk_gate_failed(),
        risk_unanswered(),
        {**risk_alert(), "level": "CRITICAL", "slippage_warning": True},
        {},
    ]
    outputs = [text(kind, data) for data in risk_data for kind in (K.RISK_LEVEL_CHANGED, K.RISK_REMINDER)]
    outputs += [line for data in risk_data for line in summary_lines(K.RISK_LEVEL_CHANGED, data)]
    outputs += [line for data in risk_data for line in summary_lines(K.RISK_REMINDER, data)]
    outputs += detail_sections(detail())
    outputs.append(text(K.DIGEST, digest()))
    outputs.append(text(K.P1_CATCHUP, catchup()))
    for out in outputs:
        assert FORBIDDEN not in out.lower()


@pytest.mark.parametrize("kind", sorted(NotificationKind))
def test_summary_lines_exist_for_every_kind(kind: NotificationKind) -> None:
    lines = summary_lines(kind, {})
    assert lines
    assert all(line.strip() for line in lines)


def test_summary_lines_of_the_agents() -> None:
    assert summary_lines(K.RISK_LEVEL_CHANGED, risk_alert()) == [
        "BTC HIGH RISK (naik dari ELEVATED) · 7 ya · 1 tidak diketahui · /detail BTC",
        "harga IDX Rp1.452.000.000 (umur 15 dtk) · Bearish Rp1.405.000.000 ← level evaluasi cut-loss",
    ]
    assert summary_lines(K.RISK_LEVEL_CHANGED, risk_gate_failed()) == [
        "BTC BELUM CUKUP BUKTI · 2 data kurang · /detail BTC"
    ]
    assert summary_lines(K.RISK_REMINDER, reminder()) == [
        "⏰ BTC masih HIGH RISK sejak 08 Des 2026 14:20 WIB, belum ada catatan keputusan · /catat BTC ..."
    ]
    assert summary_lines(K.NEWS_CRITICAL, news_critical()) == [
        "🚨 TERKONFIRMASI: Indodax menghentikan sementara penarikan setelah gangguan dompet "
        "(Indodax, 06:12 WIB)",
        "Terdampak: USDT, Indodax · kelas dampak VERY NEGATIVE",
    ]
    assert summary_lines(K.MARKET_MOVE, market_move()) == [
        "BTC 15m −2,1% (4,8σ) · 1h −2,6% (3,1σ) · volume 15m 3,2× · aset dipegang"  # noqa: RUF001
    ]
    assert summary_lines(K.REPORT_PORTFOLIO_DAILY, report()) == [
        "Laporan portofolio harian · modal terbuka Rp35.000 · belum terealisasi +Rp240"
    ]
    assert summary_lines(K.DIGEST, {}) == ["digest"]


# --- escaping ---------------------------------------------------------------------------------------------


def escaping_cases() -> list[tuple[NotificationKind, Mapping[str, Any]]]:
    risk = {
        **risk_alert(),
        "asset": PAYLOAD,
        "checklist": [check(1, PAYLOAD, "yes"), check(2, PAYLOAD, "unknown")],
        "scenarios": [{**scenario("bearish", "1405000000", -3.2, "-686"), "note": PAYLOAD}],
    }
    gap = {**risk_gate_failed(), "insufficient": [PAYLOAD], "asset": PAYLOAD}
    opportunity_data = {
        **opportunity(),
        "asset": PAYLOAD,
        "timeframe": PAYLOAD,
        "setup": {"name": PAYLOAD},
        "checks": [{"code": PAYLOAD, "passed": True, "value": PAYLOAD, "text": ""}],
        "reference_levels": [{"name": PAYLOAD, "price_idr": "1"}],
        "grade": PAYLOAD,
    }
    news = {
        **news_critical(),
        "title": PAYLOAD,
        "sources": [{"name": PAYLOAD}],
        "assets": [PAYLOAD],
        "exchanges": [PAYLOAD],
        "impact": PAYLOAD,
        "reason": {"categories": [PAYLOAD], "verification": "official"},
        "reaction": {"asset": PAYLOAD, "change_pct": 1.0},
        "related_positions": [{"asset": PAYLOAD, "cost_basis_idr": "1"}],
    }
    portfolio = {
        **report(),
        "totals": {
            **report()["totals"],
            "value_ref": PAYLOAD,
            "incomplete": [{"asset": PAYLOAD, "count": 1}],
        },
        "assets": [{"asset": PAYLOAD, "value_idr": "1", "unrealized_pct": 1.0, "risk_level": PAYLOAD}],
    }
    move = {
        "asset": PAYLOAD,
        "direction": "up",
        "held": False,
        "members": [
            {
                **price_member(PAYLOAD, PAYLOAD, 1.0, 3.0, NOW),
                "metrics": {"pair": PAYLOAD, "exchange": PAYLOAD},
            },
            {"kind": "volume_anomaly", "timeframe": PAYLOAD, "severity": "HIGH", "escalated_from": PAYLOAD},
        ],
        "escalated_from": PAYLOAD,
    }
    entries = [{"kind": PAYLOAD, "data": {"asset": PAYLOAD}}, {"kind": "news_important", "data": news}]
    return [
        (K.RISK_LEVEL_CHANGED, risk),
        (K.RISK_LEVEL_CHANGED, gap),
        (K.RISK_REMINDER, {**reminder(), "asset": PAYLOAD, "level": PAYLOAD}),
        (K.OPPORTUNITY_REPORT, opportunity_data),
        (K.NEWS_CRITICAL, news),
        (K.NEWS_IMPORTANT, news),
        (K.REPORT_PORTFOLIO_DAILY, portfolio),
        (K.MARKET_MOVE, move),
        (K.DIGEST, {"until": iso(TICK), "full": entries, "short": entries, "remaining": 0}),
        (K.P1_CATCHUP, {"items": entries, "remaining": 0, "max_per_hour": 6}),
        (
            K.REPLY_SAMPLES,
            {
                "days": 3,
                "counts": {PAYLOAD: 1},
                "alias": None,
                "sample": {"kind": PAYLOAD, "requested_at": iso(NOW)},
            },
        ),
        (
            K.REPLY_WATCHLIST,
            {
                "action": "list",
                "entries": [{"asset": PAYLOAD, "source": PAYLOAD}],
                "asset": None,
                "reason": None,
            },
        ),
        (K.REPLY_WATCHLIST, {"action": "added", "entries": [], "asset": PAYLOAD, "reason": None}),
    ]


@pytest.mark.parametrize(("kind", "data"), escaping_cases())
def test_dynamic_values_are_escaped(kind: NotificationKind, data: Mapping[str, Any]) -> None:
    out = text(kind, data)
    assert PAYLOAD not in out
    assert ESCAPED in out
    assert out.count("<b>") == out.count("</b>")
    assert out.count("<code>") == out.count("</code>")


def test_detail_sections_and_summaries_escape_values() -> None:
    context: DetailContext = {
        "risk": {**risk_alert(), "asset": PAYLOAD},
        "technical": {"trends": {"1h": PAYLOAD}},
        "news": [{"title": PAYLOAD}],
    }
    joined = "\n".join(detail_sections(context))
    assert PAYLOAD not in joined
    assert ESCAPED in joined
    for kind in (K.RISK_LEVEL_CHANGED, K.OPPORTUNITY_REPORT, K.NEWS_IMPORTANT, K.MARKET_MOVE):
        lines = "\n".join(summary_lines(kind, {"asset": PAYLOAD, "title": PAYLOAD, "timeframe": PAYLOAD}))
        assert PAYLOAD not in lines


def test_long_free_text_is_clipped() -> None:
    out = text(K.NEWS_CRITICAL, {**news_critical(), "title": "a" * 5000}, NEWS_AT)
    title = out.splitlines()[1]
    assert len(title) == 300
    assert title.endswith("…")


# --- Telegram's length limit ------------------------------------------------------------------------------


def long_cases() -> list[tuple[NotificationKind, Mapping[str, Any]]]:
    news = {**news_important(), "title": "Judul berita yang panjang " * 12}
    entry = {"kind": "news_important", "requested_at": iso(TICK), "data": news}
    universe = [{"asset": f"A{i:04d}", "source": "universe", "rank": i} for i in range(3000)]
    many_checks = [check(i, "risk_off", "yes") for i in range(300)]
    member = price_member("15m", "HIGH", -2.1, -4.8, NOW, prev_close=97000.0, close=94963.0)
    counts = {f"kind_{i}": i for i in range(1000)}
    return [
        (K.DIGEST, {**digest(), "full": [entry] * 100, "short": [entry] * 400}),
        (K.P1_CATCHUP, {**catchup(), "items": [entry] * 300}),
        (
            K.REPORT_PORTFOLIO_DAILY,
            {
                **report(),
                "assets": report()["assets"] * 300,
                "totals": {
                    **report()["totals"],
                    "incomplete": [{"asset": "ETH", "count": 1, "reason": "quantity"}] * 300,
                },
            },
        ),
        (K.MARKET_MOVE, {**market_move(), "members": [member] * 300}),
        (K.REPLY_WATCHLIST, {**watchlist(), "entries": universe}),
        (
            K.NEWS_CRITICAL,
            {
                **news_critical(),
                "sources": [{"name": "Publisher " * 4}] * 300,
                "assets": ["BTC"] * 300,
                "exchanges": ["indodax"] * 300,
                "related_positions": [{"asset": "BTC", "cost_basis_idr": "10000"}] * 300,
            },
        ),
        (
            K.OPPORTUNITY_REPORT,
            {
                **opportunity(),
                "checks": opportunity()["checks"] * 60,
                "reference_levels": opportunity()["reference_levels"] * 300,
            },
        ),
        (K.RISK_LEVEL_CHANGED, {**risk_alert(), "checklist": many_checks}),
        (K.RISK_LEVEL_CHANGED, {**risk_gate_failed(), "insufficient": ["x" * 100] * 300}),
        (K.REPLY_SAMPLES, {"days": 3, "counts": counts, "alias": None, "sample": None}),
    ]


@pytest.mark.parametrize(("kind", "data"), long_cases())
def test_long_lists_are_shortened_to_fit_telegram(kind: NotificationKind, data: Mapping[str, Any]) -> None:
    out = text(kind, data)  # also asserts that fit_lines does not cut lines
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert "… dan " in out


def test_long_digest_keeps_its_count_and_disclaimer() -> None:
    entry = {"kind": "news_important", "data": {**news_important(), "title": "Judul " * 40}}
    out = text(K.DIGEST, {"until": iso(TICK), "full": [], "short": [entry] * 500, "remaining": 7})
    assert out.startswith("🗂 <b>DIGEST</b> · 07:00 WIB · 507 item (tanpa suara)\n")
    assert out.endswith(f"item lain (ringkasan di laporan harian)\n{DISCLAIMER}")


def test_long_sample_text_is_cut_by_whole_lines() -> None:
    stored = "\n".join(f"<b>baris {i}</b>" for i in range(1000))
    data = {
        "days": 3,
        "counts": {},
        "alias": "digest",
        "sample": {"kind": "digest", "requested_at": iso(NOW), "text": stored},
    }
    out = text(K.REPLY_SAMPLES, data)
    assert len(out) <= MAX_MESSAGE_LENGTH
    assert out.endswith("<i>… (contoh dipotong)</i>")
    assert out.count("<b>") == out.count("</b>")


# --- invalid data -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        (K.RISK_LEVEL_CHANGED, {**risk_alert(), "evaluated_at": "2026-12-09T07:20:00"}),
        (K.RISK_REMINDER, {**reminder(), "level_since": "2026-12-08T07:20:00"}),
        (K.OPPORTUNITY_REPORT, {**opportunity(), "created_at": "2026-12-09T07:00:00"}),
        (K.OPPORTUNITY_REPORT, {**opportunity(), "expires_at": "2026-12-09T11:00:00"}),
        (K.NEWS_CRITICAL, {**news_critical(), "first_seen_at": "2026-12-08T23:14:00"}),
        (K.NEWS_IMPORTANT, {**news_important(), "published_at": "2026-12-08T23:12:00"}),
        (K.REPORT_PORTFOLIO_DAILY, {**report(), "generated_at": "2026-12-09T00:10:00"}),
        (K.DIGEST, {**digest(), "until": "2026-12-09T00:00:00"}),
        (K.P1_CATCHUP, {"items": [{"kind": "test", "requested_at": "2026-12-09T07:05:00", "data": {}}]}),
        (
            K.MARKET_MOVE,
            {
                **market_move(),
                "members": [{"kind": "volume_anomaly", "candle_open_time": "2026-12-09T07:00:00"}],
            },
        ),
        (
            K.REPLY_SAMPLES,
            {"days": 3, "counts": {}, "alias": None, "sample": {"requested_at": "2026-12-09T07:00:00"}},
        ),
    ],
)
def test_naive_timestamps_are_rejected(kind: NotificationKind, data: Mapping[str, Any]) -> None:
    with pytest.raises(ValueError, match="time zone"):
        ANALYSIS_RENDERERS[kind](data, NOW)


def test_naive_timestamps_are_rejected_in_details() -> None:
    with pytest.raises(ValueError, match="time zone"):
        detail_sections(
            {"risk": {**risk_alert(), "evaluated_at": "2026-12-09T07:20:00"}, "technical": None, "news": []}
        )


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        (K.RISK_LEVEL_CHANGED, {**risk_alert(), "cost_basis_idr": "sepuluh ribu"}),
        (K.RISK_LEVEL_CHANGED, {**risk_alert(), "unrealized_pct": "NaN"}),
        (K.OPPORTUNITY_REPORT, {**opportunity(), "chase_limit_idr": True}),
        (K.REPORT_PORTFOLIO_DAILY, {**report(), "setups_unvalidated_24h": "tiga"}),
    ],
)
def test_malformed_numbers_are_rejected(kind: NotificationKind, data: Mapping[str, Any]) -> None:
    with pytest.raises(ValueError, match="number"):
        ANALYSIS_RENDERERS[kind](data, NOW)

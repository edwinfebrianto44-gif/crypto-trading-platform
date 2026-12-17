from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.timefmt import format_bytes, format_date_wib, format_duration, format_wib
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.telegram import MAX_MESSAGE_LENGTH
from app.notifier.templates import DISCLAIMER, MINUS, SIGMA, TIMES, esc, fit_lines, render

NOW = datetime(2026, 12, 8, 7, 20, tzinfo=UTC)  # 14:20 WIB

# Kinds added in wave 0 of M4-M11 (SPEC §D.2) whose renderers do not exist yet (M10, M11). The orchestrator
# never renders them (policy NO_RENDERER_KINDS). A kind leaves this set when its renderer is merged.
PENDING_RENDERERS = frozenset({NotificationKind.COMMUNITY_SPIKE, NotificationKind.REPLY_CHART})
# Renderers merged from app.notifier.analysis_templates (M4); every one accepts empty data.
ANALYSIS_KINDS = (
    NotificationKind.DIGEST,
    NotificationKind.P1_CATCHUP,
    NotificationKind.REPORT_PORTFOLIO_DAILY,
    NotificationKind.REPLY_SAMPLES,
    NotificationKind.MARKET_MOVE,
    NotificationKind.RISK_LEVEL_CHANGED,
    NotificationKind.RISK_REMINDER,
    NotificationKind.OPPORTUNITY_REPORT,
    NotificationKind.REPLY_WATCHLIST,
    NotificationKind.NEWS_CRITICAL,
    NotificationKind.NEWS_IMPORTANT,
)


def test_wib_formatting() -> None:
    assert format_wib(NOW) == "08 Des 2026 14:20 WIB (07:20 UTC)"
    assert format_wib(NOW, with_utc=False) == "08 Des 2026 14:20 WIB"
    assert format_date_wib(datetime(2026, 12, 31, 18, 0, tzinfo=UTC)) == "01 Jan 2027"
    with pytest.raises(ValueError, match="timezone-aware"):
        format_wib(datetime(2026, 1, 1))


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (5, "5 detik"),
        (60, "1 menit"),
        (190, "3 menit 10 detik"),
        (7500, "2 jam 5 menit"),
        (97200, "1 hari 3 jam"),
    ],
)
def test_duration_formatting(seconds: float, text: str) -> None:
    assert format_duration(seconds) == text


def test_byte_formatting() -> None:
    assert format_bytes(512) == "512 B"
    assert format_bytes(12.5 * 1024 * 1024) == "12,5 MB"


def test_escaping_blocks_markup_injection() -> None:
    request = NotificationRequest(
        kind=NotificationKind.SERVICE_DOWN,
        data={"service": "<script>alert(1)</script>", "down_since": (NOW - timedelta(minutes=3)).isoformat()},
    )
    text = render(request, produced_at=NOW)
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert esc("a & b") == "a &amp; b"


def test_service_down_and_recovered_messages() -> None:
    down = render(
        NotificationRequest(
            kind=NotificationKind.SERVICE_DOWN,
            data={
                "service": "ingestor",
                "down_since": (NOW - timedelta(minutes=2)).isoformat(),
                "last_seen": (NOW - timedelta(minutes=2)).isoformat(),
            },
        ),
        produced_at=NOW,
    )
    assert "SERVICE TIDAK AKTIF" in down
    assert "Tidak aktif selama: 2 menit" in down
    assert "Pengumpulan data pasar" in down
    assert "Data Timestamp: 08 Des 2026 14:20 WIB (07:20 UTC)" in down

    recovered = render(
        NotificationRequest(
            kind=NotificationKind.SERVICE_RECOVERED,
            data={
                "service": "ingestor",
                "down_since": (NOW - timedelta(minutes=5)).isoformat(),
                "recovered_at": NOW.isoformat(),
            },
        ),
        produced_at=NOW,
    )
    assert "Tidak aktif: 5 menit (14:15 s.d. 14:20 WIB)" in recovered


def test_every_kind_renders_with_minimal_data() -> None:
    minimal = {
        NotificationKind.SYSTEM_ONLINE: {"services": [{"name": "ingestor", "up": True}]},
        NotificationKind.SERVICE_DOWN: {"service": "x", "down_since": NOW.isoformat()},
        NotificationKind.SERVICE_RECOVERED: {
            "service": "x",
            "down_since": NOW.isoformat(),
            "recovered_at": NOW.isoformat(),
        },
        NotificationKind.DATA_SOURCE_DOWN: {"source": "binance.ws", "down_since": NOW.isoformat()},
        NotificationKind.DATA_SOURCE_RECOVERED: {
            "source": "binance.ws",
            "down_since": NOW.isoformat(),
            "recovered_at": NOW.isoformat(),
        },
        NotificationKind.SYSTEM_HEALTH_REPORT: {
            "services": [{"name": "notifier", "up": True}],
            "sources": [{"name": "binance.ws", "up": False}],
        },
        NotificationKind.PRICE_MOVEMENT: {
            "timeframe": "15m",
            "candle_open_time": NOW.isoformat(),
            "severity": "HIGH",
            "alerts": [
                {
                    "asset": "BTC",
                    "severity": "HIGH",
                    "metrics": {
                        "move_pct": 2.1,
                        "z": 4.8,
                        "sigma_pct": 0.44,
                        "prev_close": 47_000,
                        "close": 47_987,
                    },
                }
            ],
        },
        NotificationKind.VOLUME_ANOMALY: {
            "timeframe": "5m",
            "candle_open_time": NOW.isoformat(),
            "severity": "MODERATE",
            "alerts": [
                {
                    "asset": "ETH",
                    "severity": "MODERATE",
                    "metrics": {"volume": 1200.5, "z": 4.2, "samples": 200},
                }
            ],
        },
        NotificationKind.TEST: {},
        NotificationKind.DATABASE_DOWN: {"database": "database", "down_since": NOW.isoformat()},
        NotificationKind.DATABASE_RECOVERED: {
            "database": "database",
            "down_since": NOW.isoformat(),
            "recovered_at": NOW.isoformat(),
        },
        NotificationKind.BACKUP_FAILED: {"problems": [{"job": "backup_critical", "kind": "stale"}]},
        NotificationKind.BACKUP_RECOVERED: {},
        NotificationKind.NEWS_DIGEST: {"count": 1, "summary": "• BTC menguat."},
        NotificationKind.REPLY_HELP: {"reason": "help", "commands": [["status", "Kesehatan sistem"]]},
        NotificationKind.REPLY_STATUS: {},
        NotificationKind.REPLY_NOTICE: {"reason": "too_long", "limit": 1000},
        NotificationKind.BOT_POLLING_BLOCKED: {"detail": "Conflict: terminated by other getUpdates request"},
        NotificationKind.BOT_POLLING_RESUMED: {},
        NotificationKind.REPLY_PORTFOLIO_RECORDED: {
            "tx": {
                "seq": 1,
                "side": "buy",
                "asset": "BTC",
                "cash_idr": "10000",
                "executed_at": NOW.isoformat(),
            },
            "position": {"asset": "BTC", "cost_basis_idr": "10000", "status": "open"},
        },
        NotificationKind.REPLY_PORTFOLIO_CONFIRM: {
            "action": "record",
            "trade": {"side": "buy", "asset": "BTC", "cash_idr": "10000"},
        },
        NotificationKind.REPLY_PORTFOLIO_DONE: {"action": "stale"},
        NotificationKind.REPLY_PORTFOLIO_PROBLEM: {"reason": "usage", "command": "beli"},
        NotificationKind.REPLY_PORTFOLIO_HISTORY: {"rows": []},
        NotificationKind.REPLY_PORTFOLIO_POSITIONS: {"view": "modal", "positions": []},
        NotificationKind.PAPER_STARTED: {
            "code": "forward-2026-12-19",
            "t0": NOW.isoformat(),
            "t_end": (NOW + timedelta(days=30)).isoformat(),
            "capital_idr": "500000.00",
            "fills": [],
        },
        NotificationKind.PAPER_TRADE: {
            "asset": "BTC",
            "side": "buy",
            "initial": True,
            "reasons": ["initial_allocation"],
            "fill_time": NOW.isoformat(),
            "mid_price_idr": "1500000000",
            "quantity": "0.000066",
            "cash_idr": "100000.00",
            "fee_idr": "299.10",
            "tax_idr": "0.00",
            "slippage_idr": "99.70",
        },
        NotificationKind.PAPER_DAILY: {"generated_at": NOW.isoformat(), "run": {"day": 1, "days": 30}},
        NotificationKind.PAPER_WEEKLY: {"generated_at": NOW.isoformat(), "run": {"day": 7, "days": 30}},
        NotificationKind.PAPER_INCIDENT: {"reason": "markets_missing", "assets": ["SOL"], "fx": "USDTIDR"},
        NotificationKind.PAPER_CLOSED: {"final": {"utama": None}},
        NotificationKind.REPLY_PAPER: {"run": None},
        **{kind: {} for kind in ANALYSIS_KINDS},
    }
    assert set(minimal) | PENDING_RENDERERS == set(NotificationKind)
    assert not set(minimal) & PENDING_RENDERERS
    for kind, data in minimal.items():
        text = render(NotificationRequest(kind=kind, data=data), produced_at=NOW)
        assert text.strip()
        assert len(text) <= MAX_MESSAGE_LENGTH


@pytest.mark.parametrize("kind", sorted(PENDING_RENDERERS))
def test_pending_kinds_have_no_renderer_yet(kind: NotificationKind) -> None:
    # Fails once a renderer exists: then move the kind into the minimal-data test above.
    with pytest.raises(KeyError):
        render(NotificationRequest(kind=kind), produced_at=NOW)


def test_naive_timestamps_in_data_are_rejected() -> None:
    request = NotificationRequest(
        kind=NotificationKind.SERVICE_DOWN, data={"service": "x", "down_since": "2026-12-08T07:00:00"}
    )
    with pytest.raises(ValueError, match="time zone"):
        render(request, produced_at=NOW)


# --- R2: cross-check line in price messages (golden texts; the legacy ones were rendered by the pre-R2 code)

CANDLE = "2026-12-08T07:00:00+00:00"
HTF = {
    "by": "higher_timeframe",
    "timeframe": "1h",
    "same_direction": True,
    "retained": 0.9,
    "gate_version": 2,
}
CHECK_OK = {
    "sources": {
        "okx": {"ts": CANDLE, "deviation_bps": 3.2, "threshold_bps": 50.0, "divergent": False},
        "coingecko": {"ts": CANDLE, "deviation_bps": -12.5, "threshold_bps": 100.0, "divergent": False},
    },
    "divergent": [],
    "available": True,
}
CHECK_DIVERGENT = {
    "sources": {"okx": {"ts": CANDLE, "deviation_bps": 85.0, "threshold_bps": 50.0, "divergent": True}},
    "divergent": ["okx"],
    "available": True,
    "downgraded_from": "EXTREME",
}
CHECK_NONE = {"sources": {}, "divergent": [], "available": False}
HEAD = "🟠 <b>PERGERAKAN HARGA SIGNIFIKAN · HIGH</b>"
SINGLE = [
    "Aset: BTCUSDT (Binance) · Timeframe 15m",
    f"Pergerakan: +2,10% dalam 15 menit (4,8{SIGMA}; gerak tipikal per candle 0,44%)",
    "Harga: 47.000,00 → 47.987,00",
    "Konfirmasi: candle 1h ditutup searah ✅",
]
TAIL = [
    "Candle: 08 Des 2026 14:00 WIB (07:00 UTC)",
    "",
    DISCLAIMER,
    "Data Timestamp: 08 Des 2026 14:20 WIB (07:20 UTC)",
]
BTC = f"• <b>BTCUSDT</b> · HIGH: +2,10% (4,8{SIGMA}), 47.000,00 → 47.987,00 · candle 1h ditutup searah ✅"


def _alert(
    asset: str, severity: str, move: float, z: float, prev: float, close: float, confirmation: dict[str, Any]
) -> dict[str, Any]:
    metrics = {"move_pct": move, "z": z, "sigma_pct": 0.44, "prev_close": prev, "close": close}
    return {
        "asset": asset,
        "severity": severity,
        "metrics": {**metrics, "exchange": "binance", "pair": f"{asset}USDT"},
        "confirmation": confirmation,
    }


def _btc(confirmation: dict[str, Any]) -> dict[str, Any]:
    return _alert("BTC", "HIGH", 2.1, 4.8, 47_000, 47_987, confirmation)


def _price(alerts: list[dict[str, Any]]) -> str:
    data = {"timeframe": "15m", "candle_open_time": CANDLE, "severity": "HIGH", "alerts": alerts}
    return render(NotificationRequest(kind=NotificationKind.PRICE_MOVEMENT, data=data), produced_at=NOW)


def test_price_messages_without_cross_check_data_are_unchanged() -> None:
    escalated = _price([_btc({**HTF, "escalated_from": "MODERATE"})])
    assert escalated == "\n".join([HEAD, "<b>UPDATE:</b> naik dari MODERATE", *SINGLE, *TAIL])
    inline = {**_btc(HTF), "timeframe": "15m", "candle_open_time": CANDLE}  # pre-grouping payload
    request = NotificationRequest(kind=NotificationKind.PRICE_MOVEMENT, data=inline)
    assert render(request, produced_at=NOW) == "\n".join([HEAD, *SINGLE, *TAIL])
    eth = _alert("ETH", "MODERATE", -1.5, -3.9, 3_500, 3_447.5, {**HTF, "same_direction": False})
    assert _price([_btc(HTF), eth]) == "\n".join(
        [
            HEAD,
            "Timeframe 15m (Binance) · 2 aset pada candle yang sama",
            BTC,
            f"• <b>ETHUSDT</b> · MODERATE: {MINUS}1,50% (3,9{SIGMA}), 3.500,00 → 3.447,50 · candle 1h masih "
            "menahan sebagian besar gerakan ✅",
            *TAIL,
        ]
    )


@pytest.mark.parametrize(
    ("check", "line"),
    [
        (CHECK_OK, f"Cek silang: CoinGecko {MINUS}0,12%, OKX +0,03% dari Binance ✅"),
        (
            CHECK_DIVERGENT,
            "⚠ <b>PRICE DIVERGENCE</b>: OKX +0,85% dari Binance (ambang 0,50%); "
            "severity diturunkan dari EXTREME",
        ),
        (CHECK_NONE, "Cek silang: sumber pembanding tidak tersedia"),
    ],
)
def test_single_price_message_shows_the_cross_check(check: dict[str, Any], line: str) -> None:
    assert _price([_btc({**HTF, "cross_check": check})]) == "\n".join([HEAD, *SINGLE, line, *TAIL])


def test_grouped_price_message_shows_the_cross_check_per_pair() -> None:
    text = _price(
        [
            _btc({**HTF, "cross_check": CHECK_OK}),
            _alert("ETH", "MODERATE", -1.5, -3.9, 3_500, 3_447.5, {**HTF, "cross_check": CHECK_DIVERGENT}),
            _alert("SOL", "MODERATE", 1.9, 3.1, 140, 142.66, {**HTF, "cross_check": CHECK_NONE}),
            _alert("XRP", "MODERATE", 1.7, 3.0, 2.0, 2.034, HTF),  # decided before cross-checking existed
        ]
    )
    confirmed = "candle 1h ditutup searah ✅"
    assert text == "\n".join(
        [
            HEAD,
            "Timeframe 15m (Binance) · 4 aset pada candle yang sama",
            f"{BTC} · cek silang ✅",
            f"• <b>ETHUSDT</b> · MODERATE: {MINUS}1,50% (3,9{SIGMA}), 3.500,00 → 3.447,50 · {confirmed} "
            f"· ⚠ divergen OKX +0,85%",
            f"• <b>SOLUSDT</b> · MODERATE: +1,90% (3,1{SIGMA}), 140,00 → 142,66 · {confirmed} "
            "· tanpa pembanding",
            f"• <b>XRPUSDT</b> · MODERATE: +1,70% (3,0{SIGMA}), 2,0000 → 2,0340 · {confirmed}",
            *TAIL,
        ]
    )


def test_volume_messages_are_unchanged() -> None:
    eth = {
        "asset": "ETH",
        "severity": "MODERATE",
        "metrics": {
            "volume": 1200.5,
            "z": 4.2,
            "samples": 200,
            "ratio": 3.4,
            "move_pct": 0.8,
            "price_z": 2.1,
        },
        "confirmation": {"by": "price", "cross_check": CHECK_OK},
    }
    eth["metrics"] = {**eth["metrics"], "exchange": "binance", "pair": "ETHUSDT"}
    data = {"timeframe": "5m", "candle_open_time": CANDLE, "severity": "MODERATE", "alerts": [eth]}
    text = render(NotificationRequest(kind=NotificationKind.VOLUME_ANOMALY, data=data), produced_at=NOW)
    assert text == "\n".join(
        [
            "🟡 <b>ANOMALI VOLUME · MODERATE</b>",
            "Aset: ETHUSDT (Binance) · Timeframe 5m",
            f"Volume: 1.200,50 ETH = 3,4{TIMES} median pada jam yang sama 8 minggu terakhir "
            "(z = 4,2; 200 sampel)",
            f"Harga candle ini: +0,80% (2,1{SIGMA})",
            "Konfirmasi: harga ikut bergerak signifikan ✅",
            f"Cek silang: CoinGecko {MINUS}0,12%, OKX +0,03% dari Binance ✅",
            *TAIL,
        ]
    )


def test_fit_lines_drops_whole_lines_and_marks_truncation() -> None:
    lines = [f"<b>line {i}</b>" for i in range(1000)]
    text = fit_lines(lines, limit=200)
    assert len(text) <= 200
    assert text.endswith("<i>… (pesan dipotong)</i>")
    assert text.count("<b>") == text.count("</b>")

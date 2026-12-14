from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.timefmt import format_bytes, format_date_wib, format_duration, format_wib
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.telegram import MAX_MESSAGE_LENGTH
from app.notifier.templates import esc, fit_lines, render

NOW = datetime(2026, 12, 8, 7, 20, tzinfo=UTC)  # 14:20 WIB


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
    }
    assert set(minimal) == set(NotificationKind)
    for kind, data in minimal.items():
        text = render(NotificationRequest(kind=kind, data=data), produced_at=NOW)
        assert text.strip()
        assert len(text) <= MAX_MESSAGE_LENGTH


def test_naive_timestamps_in_data_are_rejected() -> None:
    request = NotificationRequest(
        kind=NotificationKind.SERVICE_DOWN, data={"service": "x", "down_since": "2026-12-08T07:00:00"}
    )
    with pytest.raises(ValueError, match="time zone"):
        render(request, produced_at=NOW)


def test_fit_lines_drops_whole_lines_and_marks_truncation() -> None:
    lines = [f"<b>line {i}</b>" for i in range(1000)]
    text = fit_lines(lines, limit=200)
    assert len(text) <= 200
    assert text.endswith("<i>… (pesan dipotong)</i>")
    assert text.count("<b>") == text.count("</b>")

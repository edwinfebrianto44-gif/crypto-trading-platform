"""Detectors (#2 price movement, #3 volume anomaly), confirmation rules, gate decisions and alert messages."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from app.analysis.detectors import (
    MIN_BASELINE,
    MIN_RETURNS,
    Bar,
    confirming_candle,
    detect_price_movement,
    detect_volume_anomaly,
    ewma_sigma,
    log_volume_z,
    return_z,
    robust_z,
    week_distance_ms,
)
from app.analysis.gate import (
    LastPush,
    confirm_price,
    confirm_volume_by_persistence,
    confirm_volume_by_price,
    decide,
)
from app.market.timeframes import HOUR_MS, MINUTE_MS, WEEK_MS, Timeframe
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import format_number, format_price, render

NOW = datetime(2026, 12, 8, 7, 20, tzinfo=UTC)
T0 = 1_796_000_000_000 // HOUR_MS * HOUR_MS


def walk(n: int, *, sigma: float = 0.001, start: float = 100.0, seed: int = 7) -> list[Bar]:
    """A random walk of 5m candles with per-candle volatility ``sigma``."""
    rng = random.Random(seed)
    bars, price = [], start
    for i in range(n):
        nxt = price * math.exp(rng.gauss(0, sigma))
        bars.append(Bar(open_time=T0 + i * 5 * MINUTE_MS, open=price, close=nxt, volume=10 + rng.random()))
        price = nxt
    return bars


def with_last_move(bars: list[Bar], pct: float) -> list[Bar]:
    last = bars[-1]
    close = bars[-2].close * (1 + pct / 100)
    return [*bars[:-1], Bar(last.open_time, bars[-2].close, close, last.volume)]


# --- price movement ------------------------------------------------------------------------------------


def test_ewma_sigma_matches_a_constant_series() -> None:
    assert ewma_sigma([0.01, -0.01] * 100) == pytest.approx(0.01)


def test_large_move_relative_to_volatility_and_above_the_floor_is_detected() -> None:
    bars = with_last_move(walk(MIN_RETURNS + 50, sigma=0.001), 1.2)  # about 12 sigma, above the 0.75% floor
    hit = detect_price_movement(bars, Timeframe.M5)
    assert hit is not None
    assert (hit.kind, hit.direction, hit.severity) == ("price_movement", "up", "EXTREME")
    assert hit.metrics["move_pct"] == pytest.approx(1.2)
    assert hit.metrics["detector_version"] == 2
    assert hit.metrics["z"] > 6
    down = detect_price_movement(with_last_move(walk(MIN_RETURNS + 50, sigma=0.001), -1.2), Timeframe.M5)
    assert down is not None
    assert down.direction == "down"


def test_small_absolute_move_never_alerts_even_in_a_very_quiet_market() -> None:
    bars = with_last_move(walk(MIN_RETURNS + 50, sigma=0.0001), 0.5)  # 50 sigma but only 0.5%
    assert detect_price_movement(bars, Timeframe.M5) is None


def test_normal_move_in_a_volatile_market_does_not_alert() -> None:
    bars = with_last_move(walk(MIN_RETURNS + 50, sigma=0.01), 1.2)  # 1.2% is about 1 sigma here
    assert detect_price_movement(bars, Timeframe.M5) is None


def test_insufficient_or_broken_history_gives_no_result() -> None:
    assert return_z(walk(MIN_RETURNS), Timeframe.M5) is None
    bars = walk(MIN_RETURNS + 50)
    assert return_z(bars[:100] + bars[101:], Timeframe.M5) is None


def test_confirming_candle() -> None:
    assert confirming_candle(Timeframe.M5, T0 + 5 * MINUTE_MS) == (Timeframe.M15, T0)
    assert confirming_candle(Timeframe.M15, T0 + 30 * MINUTE_MS) == (Timeframe.H1, T0)
    assert confirming_candle(Timeframe.H1, T0) == (Timeframe.H1, T0 + HOUR_MS)


@pytest.mark.parametrize(
    ("higher_open", "higher_close", "confirmed"),
    [
        (100.0, 101.5, True),  # higher candle closed up
        (102.0, 101.6, True),  # closed down, but 80% of the move remains
        (102.0, 100.4, False),  # closed down and only 20% remains
    ],
)
def test_price_confirmation(higher_open: float, higher_close: float, confirmed: bool) -> None:
    higher = Bar(open_time=T0, open=higher_open, close=higher_close, volume=1)
    result = confirm_price("up", 100.0, 102.0, higher, "15m")
    assert result.confirmed is confirmed
    assert result.details["timeframe"] == "15m"


# --- volume anomaly ------------------------------------------------------------------------------------


def test_robust_z() -> None:
    baseline = [10.0 + (i % 5) for i in range(40)]  # median 12, MAD 1
    stats = robust_z(30.0, baseline)
    assert stats is not None
    assert stats["z"] == pytest.approx((30 - 12) / 1.4826)
    assert stats["ratio"] == pytest.approx(2.5)


def lognormal_baseline(n: int = 200, median: float = 100.0, spread: float = 0.5) -> list[float]:
    """Volumes whose logs are spread evenly around ln(median): the log MAD is about ``spread / 2``."""
    return [median * math.exp(spread * (2 * i / (n - 1) - 1)) for i in range(n)]


def test_log_volume_z_measures_multiples_of_the_typical_volume() -> None:
    baseline = lognormal_baseline()
    stats = log_volume_z(300.0, baseline)
    assert stats is not None
    assert stats["median"] == pytest.approx(100.0, rel=0.01)
    assert stats["ratio"] == pytest.approx(3.0, rel=0.01)
    mad = float(stats["mad_log"] or 0)
    assert stats["z"] == pytest.approx(math.log(3.0) / (1.4826 * mad), rel=0.01)
    assert log_volume_z(0.0, baseline) is None
    assert log_volume_z(300.0, [0.0] * 50) is None  # zero volumes are left out: no baseline


def test_volume_detection_levels_and_ratio_floor() -> None:
    baseline = lognormal_baseline(spread=0.5)  # log MAD 0.25: z 4 is about x4.4, z 7 about x13

    def hit(volume: float, price_z: float | None = None) -> str | None:
        found = detect_volume_anomaly(Bar(T0, 100, 101, volume), baseline, price_z=price_z, move_pct=0.4)
        return found.severity if found else None

    assert hit(300.0) is None  # x3: below MODERATE
    assert hit(500.0) == "MODERATE"
    assert hit(1500.0) == "HIGH"
    assert hit(10.0) is None  # unusually quiet is not an anomaly
    # A very tight baseline would make x2 look extreme in z terms; the ratio floor keeps it quiet.
    tight = lognormal_baseline(spread=0.05)
    assert detect_volume_anomaly(Bar(T0, 100, 101, 200.0), tight, price_z=None, move_pct=None) is None
    assert detect_volume_anomaly(Bar(T0, 100, 101, 400.0), tight, price_z=None, move_pct=None) is not None


def test_raw_volume_spikes_that_are_normal_for_crypto_do_not_alert() -> None:
    """Regression: on raw volume, x5 candles scored "HIGH" several times per hour (2026-12-08)."""
    baseline = lognormal_baseline(spread=1.2)  # heavy-tailed, as 5m crypto volume is
    raw = robust_z(1000.0, baseline)  # ten times the median
    assert raw is not None
    assert float(raw["z"] or 0) >= 7  # HIGH under the old raw-volume rule
    assert detect_volume_anomaly(Bar(T0, 100, 101, 1000.0), baseline, price_z=None, move_pct=None) is None


def test_volume_needs_a_baseline_with_spread() -> None:
    assert robust_z(30.0, [10.0 + i for i in range(MIN_BASELINE - 1)]) is None
    assert robust_z(30.0, [10.0] * 50) is None  # MAD of zero: no scale, no z-score


def test_week_distance() -> None:
    assert week_distance_ms(WEEK_MS + HOUR_MS, 0) == HOUR_MS
    assert week_distance_ms(0, WEEK_MS - HOUR_MS) == HOUR_MS


def test_volume_confirmation() -> None:
    assert confirm_volume_by_price(-3.4) is not None
    assert confirm_volume_by_price(2.5) is None
    assert confirm_volume_by_price(None) is None
    assert confirm_volume_by_persistence(3.5).confirmed
    assert not confirm_volume_by_persistence(1.0).confirmed
    assert not confirm_volume_by_persistence(None).confirmed


# --- gate ----------------------------------------------------------------------------------------------


def gate(
    severity: str, *, last: LastPush | None = None, sent: int = 0, shadow: bool = True
) -> tuple[str, bool]:
    result = decide(
        severity, now=NOW, last=last, sent_last_hour=sent, max_push_per_hour=6, shadow_mode=shadow
    )
    return result.status, result.escalation


def test_shadow_mode_pushes_only_high_and_extreme() -> None:
    assert gate("MODERATE") == ("SHADOW", False)
    assert gate("HIGH") == ("SENT", False)
    assert gate("EXTREME") == ("SENT", False)
    assert gate("MODERATE", shadow=False) == ("SENT", False)


def test_cooldown_suppresses_repeats_but_lets_escalations_through() -> None:
    recent_high = LastPush("HIGH", NOW - timedelta(minutes=10))
    assert gate("HIGH", last=recent_high)[0] == "SUPPRESSED"
    assert gate("MODERATE", last=recent_high)[0] == "SUPPRESSED"
    assert gate("EXTREME", last=recent_high) == ("SENT", True)
    assert gate("HIGH", last=LastPush("HIGH", NOW - timedelta(minutes=31))) == ("SENT", False)
    # A MODERATE held back only by shadow mode still starts the cooldown, as it would without shadow mode.
    shadow_moderate = LastPush("MODERATE", NOW - timedelta(hours=1))
    assert gate("MODERATE", last=shadow_moderate)[0] == "SUPPRESSED"
    assert gate("HIGH", last=shadow_moderate) == ("SENT", True)


def test_hourly_budget() -> None:
    result = decide("HIGH", now=NOW, last=None, sent_last_hour=6, max_push_per_hour=6, shadow_mode=True)
    assert result.status == "SUPPRESSED"
    assert "budget" in (result.reason or "")


# --- messages ------------------------------------------------------------------------------------------


def test_number_formatting_is_indonesian() -> None:
    assert format_number(47842.6851, 2) == "47.842,69"
    assert format_price(0.80271) == "0,802710"
    assert format_price(1455.5) == "1.455,50"


def alert_data(*alerts: dict[str, object]) -> dict[str, object]:
    return {
        "timeframe": "15m",
        "candle_open_time": (NOW - timedelta(minutes=15)).isoformat(),
        "severity": "HIGH",
        "alerts": list(alerts),
    }


def one(asset: str, confirmation: dict[str, object] | None = None, **metrics: object) -> dict[str, object]:
    return {
        "asset": asset,
        "direction": "down",
        "severity": "HIGH",
        "metrics": {"pair": f"{asset}/USDT", "exchange": "binance", **metrics},
        "confirmation": confirmation or {},
    }


PRICE = {"move_pct": -2.35, "z": -4.8, "sigma_pct": 0.49, "prev_close": 47_842.68, "close": 46_718.38}


def test_price_movement_message() -> None:
    confirmation = {
        "by": "higher_timeframe",
        "timeframe": "1h",
        "same_direction": True,
        "escalated_from": "MODERATE",
    }
    data = alert_data(one("BTC", confirmation, **PRICE))
    text = render(NotificationRequest(kind=NotificationKind.PRICE_MOVEMENT, data=data), produced_at=NOW)
    assert "PERGERAKAN HARGA SIGNIFIKAN · HIGH" in text
    assert "UPDATE:</b> naik dari MODERATE" in text
    assert "Aset: BTC/USDT (Binance) · Timeframe 15m" in text
    assert "dalam 15 menit (4,8σ; gerak tipikal per candle 0,49%)" in text  # noqa: RUF001
    assert "Harga: 47.842,68 → 46.718,38" in text
    assert "Konfirmasi: candle 1h ditutup searah ✅" in text
    assert "Candle: 08 Des 2026 14:05 WIB (07:05 UTC)" in text
    assert "bukan instruksi transaksi" in text


def test_pairs_moving_on_the_same_candle_share_one_message() -> None:
    confirmation = {"by": "higher_timeframe", "timeframe": "1h", "same_direction": True}
    data = alert_data(
        one("BTC", confirmation, **PRICE),
        one("ETH", None, **{**PRICE, "prev_close": 1455.5, "close": 1420.0}),
    )
    text = render(NotificationRequest(kind=NotificationKind.PRICE_MOVEMENT, data=data), produced_at=NOW)
    assert "Timeframe 15m (Binance) · 2 aset pada candle yang sama" in text
    btc = "• <b>BTC/USDT</b> · HIGH: −2,35% (4,8σ), 47.842,68 → 46.718,38 · candle 1h ditutup searah ✅"  # noqa: RUF001
    assert btc in text
    assert "• <b>ETH/USDT</b> · HIGH: −2,35% (4,8σ), 1.455,50 → 1.420,00" in text  # noqa: RUF001


def test_volume_anomaly_message() -> None:
    metrics = {"volume": 1234.5, "z": 5.1, "ratio": 4.2, "samples": 200, "move_pct": 0.85, "price_z": 3.3}
    data = alert_data(one("BTC", {"by": "price", "price_z": 3.3}, **metrics))
    text = render(NotificationRequest(kind=NotificationKind.VOLUME_ANOMALY, data=data), produced_at=NOW)
    assert "ANOMALI VOLUME · HIGH" in text
    assert "Volume: 1.234,50 BTC = 4,2× median pada jam yang sama 8 minggu terakhir" in text  # noqa: RUF001
    assert "(z = 5,1; 200 sampel)" in text
    assert "Harga candle ini: +0,85% (3,3σ)" in text  # noqa: RUF001
    assert "harga ikut bergerak signifikan" in text
    grouped = alert_data(one("BTC", None, **metrics), one("SOL", None, **{**metrics, "ratio": 6.0}))
    text = render(NotificationRequest(kind=NotificationKind.VOLUME_ANOMALY, data=grouped), produced_at=NOW)
    assert "• <b>SOL/USDT</b> · HIGH: volume 6,0× median (z = 5,1), harga +0,85%" in text  # noqa: RUF001


def test_messages_from_before_grouping_still_render() -> None:
    legacy = {
        "asset": "BTC",
        "timeframe": "5m",
        "candle_open_time": NOW.isoformat(),
        "direction": "up",
        "severity": "HIGH",
        "metrics": {
            "pair": "BTC/USDT",
            "exchange": "binance",
            "volume": 362.8,
            "z": 7.0,
            "ratio": 4.8,
            "samples": 200,
        },
        "confirmation": {"by": "price"},
    }
    text = render(NotificationRequest(kind=NotificationKind.VOLUME_ANOMALY, data=legacy), produced_at=NOW)
    assert "Aset: BTC/USDT (Binance) · Timeframe 5m" in text

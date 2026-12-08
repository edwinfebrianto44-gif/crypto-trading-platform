"""Cross-source price check: OKX and CoinGecko clients, divergence rules, downgrade, messages, windows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.analysis.gate import apply_cross_check
from app.connectors.coingecko.rest import CoinGeckoClient, CoinGeckoRequestError
from app.connectors.okx.rest import OkxRequestError, OkxRestClient
from app.core.clock import FakeClock
from app.core.config import ConfigError, NotifierSettings, load_settings
from app.core.resilience.backoff import TransientError
from app.core.resilience.circuit_breaker import CircuitBreaker, InMemoryCircuitStore
from app.core.resilience.rate_limiter import InMemoryBucketStore, TokenBucket, TokenBucketConfig
from app.market.crosscheck import make_check, split_pair, threshold_bps
from app.notifier.health import source_spec
from app.notifier.messages import NotificationKind, NotificationRequest
from app.notifier.templates import render
from app.repositories.market import MarketRef
from tests.unit.test_health_monitor import World

NOW = datetime(2026, 12, 9, 2, 0, tzinfo=UTC)
# GET /api/v5/market/ticker?instId=BTC-USDT (captured 2026-12-09), fields used here only.
OKX_TICKER = {"code": "0", "msg": "", "data": [
    {"instId": "BTC-USDT", "bidPx": "47779.3", "askPx": "47779.4", "ts": "1796760367672"}
]}  # fmt: skip
# GET /api/v3/simple/price?ids=tether,bitcoin&vs_currencies=usd&include_last_updated_at=true (2026-12-09)
GECKO = {"tether": {"usd": 0.9995103424930857, "last_updated_at": 1796760335},
         "bitcoin": {"usd": 47614.560658753144, "last_updated_at": 1796760359}}  # fmt: skip


def parts(clock: FakeClock) -> dict[str, Any]:
    return {
        "bucket": TokenBucket("x", InMemoryBucketStore(), TokenBucketConfig(100, 10), clock=clock),
        "breaker": CircuitBreaker("x", InMemoryCircuitStore(), clock=clock),
    }


# --- OKX -----------------------------------------------------------------------------------------------


async def test_okx_ticker_returns_the_mid(clock: FakeClock) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OKX_TICKER)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        quote = await OkxRestClient(http, base_url="https://okx.test", **parts(clock)).ticker("BTC-USDT")
    assert quote.mid == pytest.approx(47779.35)
    assert dict(seen[0].url.params) == {"instId": "BTC-USDT"}


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (
            httpx.Response(200, json={"code": "51001", "data": [], "msg": "Instrument ID doesn't exist."}),
            OkxRequestError,
        ),
        (httpx.Response(200, json={"code": "50011", "data": [], "msg": "Too Many Requests"}), TransientError),
        (httpx.Response(429), TransientError),
        (httpx.Response(503), TransientError),
        (httpx.Response(403, text="<html>blocked</html>"), TransientError),
        (
            httpx.Response(200, json={"code": "0", "data": [{"bidPx": "2", "askPx": "1", "ts": "1"}]}),
            TransientError,
        ),
        (httpx.Response(200, json={"code": "0", "data": []}), TransientError),
    ],
)
async def test_okx_failures_are_classified(
    clock: FakeClock, response: httpx.Response, error: type[Exception]
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: response)) as http:
        with pytest.raises(error):
            await OkxRestClient(http, base_url="https://okx.test", **parts(clock)).ticker("BTC-USDT")


# --- CoinGecko -----------------------------------------------------------------------------------------


async def test_coingecko_batches_ids_and_skips_unusable_entries(clock: FakeClock) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={**GECKO, "solana": {"usd": "n/a"}, "ripple": {}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        prices = await CoinGeckoClient(http, base_url="https://cg.test", **parts(clock)).simple_price(
            ["bitcoin", "tether", "solana", "ripple", "bitcoin"]
        )
    assert set(prices) == {"bitcoin", "tether"}
    assert prices["bitcoin"].updated_at_s == 1796760359
    assert dict(seen[0].url.params)["ids"] == "bitcoin,ripple,solana,tether"


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(429, headers={"retry-after": "60"}), TransientError),
        (httpx.Response(502), TransientError),
        (httpx.Response(200, text="<html>"), TransientError),
        (httpx.Response(200, json=[]), TransientError),
        (httpx.Response(401, json={"error": "invalid key"}), CoinGeckoRequestError),
    ],
)
async def test_coingecko_failures_are_classified(
    clock: FakeClock, response: httpx.Response, error: type[Exception]
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: response)) as http:
        with pytest.raises(error) as excinfo:
            await CoinGeckoClient(http, base_url="https://cg.test", **parts(clock)).simple_price(["bitcoin"])
    if response.status_code == 429:
        assert excinfo.value.retry_after_s == 60  # type: ignore[attr-defined]


# --- divergence rules ----------------------------------------------------------------------------------


def test_deviation_threshold_and_pair_split() -> None:
    check = make_check(1, source="okx", ts=NOW, price=100.6, reference_price=100.0, typical_spread_bps=0.5)
    assert check.deviation_bps == pytest.approx(60.0)
    assert check.threshold_bps == 50.0  # the minimum wins over 3 x 0.5 bps
    assert check.divergent
    assert threshold_bps("okx", 30.0) == pytest.approx(90.0)  # a wide market widens the threshold
    assert threshold_bps("coingecko", None) == 100.0
    assert not make_check(
        1, source="coingecko", ts=NOW, price=99.2, reference_price=100.0, typical_spread_bps=None
    ).divergent
    assert split_pair(MarketRef(1, "BTC", "BTCUSDT")) == ("BTC", "USDT")
    assert split_pair(MarketRef(1, "BTC", "XBTUSD")) is None


def okx(deviation_bps: float, *, divergent: bool) -> dict[str, Any]:
    return {
        "ts": NOW.isoformat(),
        "deviation_bps": deviation_bps,
        "threshold_bps": 50.0,
        "divergent": divergent,
    }


def test_divergence_lowers_severity_one_level() -> None:
    assert apply_cross_check("HIGH", {})[0] == "HIGH"
    assert apply_cross_check("HIGH", {})[1]["available"] is False
    severity, details = apply_cross_check(
        "HIGH", {"okx": okx(80, divergent=True), "coingecko": okx(5, divergent=False)}
    )
    assert severity == "MODERATE"
    assert details["divergent"] == ["okx"]
    assert details["downgraded_from"] == "HIGH"
    assert apply_cross_check("EXTREME", {"okx": okx(80, divergent=True)})[0] == "HIGH"
    moderate, noted = apply_cross_check("MODERATE", {"okx": okx(80, divergent=True)})
    assert moderate == "MODERATE"
    assert "downgraded_from" not in noted
    assert apply_cross_check("HIGH", {"okx": okx(2, divergent=False)}) == (
        "HIGH",
        {"sources": {"okx": okx(2, divergent=False)}, "divergent": [], "available": True},
    )


# --- messages ------------------------------------------------------------------------------------------


def volume_message(*cross: dict[str, Any] | None) -> str:
    alerts = [
        {
            "asset": asset,
            "severity": "HIGH",
            "metrics": {
                "pair": f"{asset}/USDT",
                "exchange": "binance",
                "volume": 500.0,
                "z": 7.5,
                "ratio": 9.0,
                "samples": 200,
            },
            "confirmation": {"by": "price", **({"cross_check": c} if c is not None else {})},
        }
        for asset, c in zip(("BTC", "ETH"), cross, strict=False)
    ]
    data = {"timeframe": "5m", "candle_open_time": NOW.isoformat(), "severity": "HIGH", "alerts": alerts}
    return render(NotificationRequest(kind=NotificationKind.VOLUME_ANOMALY, data=data), produced_at=NOW)


def test_cross_check_lines() -> None:
    ok = {
        "sources": {"okx": okx(1.2, divergent=False), "coingecko": okx(-4.0, divergent=False)},
        "divergent": [],
        "available": True,
    }
    assert "Cek silang: CoinGecko −0,04%, OKX +0,01% dari Binance ✅" in volume_message(ok)  # noqa: RUF001
    bad = {
        "sources": {"okx": okx(82.0, divergent=True)},
        "divergent": ["okx"],
        "available": True,
        "downgraded_from": "HIGH",
    }
    assert (
        "⚠ <b>PRICE DIVERGENCE</b>: OKX +0,82% dari Binance (ambang 0,50%); severity diturunkan dari HIGH"
        in volume_message(bad)
    )
    none = {"sources": {}, "divergent": [], "available": False}
    assert "Cek silang: sumber pembanding tidak tersedia" in volume_message(none)
    assert "Cek silang" not in volume_message(None)  # decided before cross-checking existed
    grouped = volume_message(ok, bad)
    assert "• <b>BTC/USDT</b> · HIGH: volume 9,0× median (z = 7,5) · cek silang ✅" in grouped  # noqa: RUF001
    assert "• <b>ETH/USDT</b> · HIGH: volume 9,0× median (z = 7,5) · ⚠ divergen OKX +0,82%" in grouped  # noqa: RUF001


# --- data source windows -------------------------------------------------------------------------------


async def test_slow_sources_get_their_own_window(clock: FakeClock) -> None:
    spec = source_spec(150, 150, {"coingecko": 900})
    assert spec.windows("coingecko") == (900, 900)
    assert spec.windows("okx.rest") == (150, 150)
    world = World(clock, spec, subject="coingecko")
    monitor = world.monitor()
    world.beat()
    await monitor.check_once()
    await world.run(monitor, 600, beating=False)  # one missed 5-minute poll: quiet
    assert world.kinds == []
    await world.run(monitor, 600, beating=False)
    assert world.kinds == [NotificationKind.DATA_SOURCE_DOWN]


def test_source_window_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings(NotifierSettings).source_window_overrides == {"coingecko": 900.0}
    monkeypatch.setenv("NOTIFY_SOURCE_WINDOWS", "coingecko=1200, other=300")
    assert load_settings(NotifierSettings).source_window_overrides == {"coingecko": 1200.0, "other": 300.0}
    monkeypatch.setenv("NOTIFY_SOURCE_WINDOWS", "coingecko=soon")
    with pytest.raises(ConfigError, match="NOTIFY_SOURCE_WINDOWS"):
        _ = load_settings(NotifierSettings).source_window_overrides


def test_new_sources_are_described_in_failure_alerts() -> None:
    for source in ("okx.rest", "coingecko", "indodax.rest"):
        text = render(
            NotificationRequest(
                kind=NotificationKind.DATA_SOURCE_DOWN,
                data={"source": source, "down_since": (NOW - timedelta(minutes=5)).isoformat()},
            ),
            produced_at=NOW,
        )
        assert "(sumber data)" not in text

"""Indodax order module against a fake exchange: signing, limits, uncertain outcomes, settlement."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr

from app import cli
from app.connectors.indodax.trade import IndodaxTradeClient, sign
from app.core.clock import FakeClock
from app.core.config import TradingSettings
from app.trading.executor import Executor, Halt, Mode, TradeRefused
from app.trading.journal import DONE, OPEN, REJECTED, SENDING, Journal

NOW = datetime(2027, 1, 14, 3, 0, tzinfo=UTC)
KEY, SECRET = "test-key", "test-secret"


class FakeExchange:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.requests: list[tuple[str, str]] = []
        self.placed: dict[str, dict[str, str]] = {}
        self.status = "FILLED"
        self.fill_ratio = Decimal(1)
        self.place_mode = "ok"  # ok | timeout_accepted | timeout_lost | reject
        self.hide_trades = False
        self.bid, self.ask = "948565000", "948566000"
        self.account: dict[str, Any] = {
            "canTrade": True,
            "canWithdraw": False,
            "canWithdrawFiat": False,
            "balances": [{"asset": "IDR", "free": "500000"}, {"asset": "BTC", "free": "1"}],
        }
        self.pair: dict[str, Any] = {
            "symbol": "BTCIDR",
            "ticker_id": "btc_idr",
            "price_precision": 1000,
            "quantity_increment": 1e-08,
            "trade_min_base_currency": 10000,
            "trade_min_traded_currency": 1.054e-05,
            "trade_fee_percent_taker": 0.2,
            "is_market_suspended": 0,
            "is_maintenance": 0,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        if request.url.host == "indodax.com":
            if path == "/api/pairs":
                return httpx.Response(200, json=[self.pair])
            if path == "/api/price_increments":
                return httpx.Response(200, json={"increments": {"btc_idr": "1000"}})
            ticker = {"buy": self.bid, "sell": self.ask, "server_time": int(self.clock.time())}
            return httpx.Response(200, json={"ticker": ticker})
        payload = request.content.decode() or request.url.query.decode()
        assert request.headers["X-APIKEY"] == KEY
        assert request.headers["Sign"] == sign(SECRET, payload)
        params = {k: v[0] for k, v in parse_qs(payload).items()}
        assert int(params["timestamp"]) == int(self.clock.time() * 1000)
        if path == "/api/v2/account":
            return httpx.Response(200, json=self.account)
        if path == "/api/v2/order" and request.method == "POST":
            return self._place(params)
        if path == "/api/v2/order":
            order = self.placed.get(params["origClientOrderId"])
            if order is None:
                return httpx.Response(404, json={"code": -2013, "msg": "Order not found"})
            if request.method == "DELETE":
                self.status = "CANCELLED"
            return httpx.Response(200, json=self._order(order))
        assert path == "/api/v2/myTrades"
        order = self.placed.get(params["clientOrderId"])
        if order is None or self.hide_trades or self.fill_ratio == 0:
            return httpx.Response(200, json={"data": []})
        qty = Decimal(order["quantity"]) * self.fill_ratio
        quote = qty * Decimal(self.ask if order["side"] == "BUY" else self.bid)
        row = {
            "clientOrderId": params["clientOrderId"],
            "qty": str(qty),
            "quoteQty": str(quote),
            "commission": str(quote * Decimal("0.002")),
            "commissionAsset": "idr",
        }
        return httpx.Response(200, json={"data": [row, {**row, "clientOrderId": "someone-else"}]})

    def _place(self, params: dict[str, str]) -> httpx.Response:
        if self.place_mode == "reject":
            return httpx.Response(400, json={"code": -2010, "msg": "Insufficient balance"})
        if self.place_mode != "timeout_lost":
            self.placed[params["newClientOrderId"]] = params
        if self.place_mode.startswith("timeout"):
            raise httpx.ReadTimeout("timeout with https://secret-url")
        return httpx.Response(200, json=self._order(params) | {"status": "NEW"})

    def _order(self, order: dict[str, str]) -> dict[str, Any]:
        executed = str(Decimal(order["quantity"]) * self.fill_ratio)
        return {"orderId": 1, "fullOrderId": "x", "status": self.status, "executedQty": executed}

    def count(self, method: str) -> int:
        return self.requests.count((method, "/api/v2/order"))


class Rig:
    def __init__(self, tmp_path: Path, **settings: Any) -> None:
        self.clock = FakeClock(NOW)
        self.exchange = FakeExchange(self.clock)
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.exchange))
        self.journal = Journal(tmp_path / "orders.sqlite3")
        self.halt = Halt(tmp_path)
        self.settings = TradingSettings(**{"mode": "live", "state_dir": tmp_path, **settings})

    def executor(self, mode: Mode = "live") -> Executor:
        client = IndodaxTradeClient(
            self.http, clock=self.clock, api_key=SecretStr(KEY), api_secret=SecretStr(SECRET)
        )
        return Executor(client, self.journal, self.halt, self.settings, self.clock, mode)


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    made = Rig(tmp_path)
    yield made
    await made.http.aclose()
    made.journal.close()


def test_signature_matches_the_official_example() -> None:
    secret = "f60617a68fcce028f0a90bc9eb765d17379eb548cc935c01a7ee3186eecf870e9b68f27a31bcfe8d"
    payload = "symbol=btcidr&limit=100&timestamp=1578304294000&recvWindow=5000"
    assert sign(secret, payload) == "58b503019a8f2754af7097b4d981913a8dca9e5cb2b408061cbd48736a940558"


def test_off_and_locked_until_the_paper_run_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TRADING_MODE", "TRADING_LIVE_NOT_BEFORE"):
        monkeypatch.delenv(name, raising=False)
    settings = TradingSettings()
    assert settings.mode == "off"
    assert settings.live_not_before == datetime(2027, 1, 13, 12, 0, tzinfo=UTC)


async def test_buy_then_sell_is_settled_from_the_trade_history(rig: Rig) -> None:
    bought = await rig.executor().buy("btc", Decimal(20000))
    assert bought.state == DONE
    assert bought.filled == bought.quantity
    assert bought.price % 1000 == 0
    assert bought.price * bought.quantity * Decimal("1.002") <= 20000
    sold = await rig.executor().sell("BTC")
    assert sold.filled == bought.filled
    book = rig.journal.book("live", rig.clock.now())
    assert book.positions == {}
    expected = sold.quote_idr - sold.fee_idr - bought.quote_idr - bought.fee_idr
    assert book.realized_today_idr == expected < 0


async def test_dry_run_never_signs_or_sends(rig: Rig) -> None:
    row = await rig.executor("dry_run").buy("BTC", Decimal(20000))
    assert (row.state, row.mode, row.note) == (DONE, "dry_run", "simulated")
    assert not [r for r in rig.exchange.requests if r[1].startswith("/api/v2")]
    assert rig.journal.rows("live") == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"mode": "off"}, "not live"),
        ({"mode": "dry_run"}, "not live"),
        ({"live_not_before": datetime(2027, 2, 1, tzinfo=UTC)}, "locked until"),
        ({"max_order_idr": 15000}, "MAX_ORDER_IDR"),
        ({"max_exposure_idr": 15000}, "MAX_EXPOSURE_IDR"),
        ({"assets": "ETH"}, "TRADING_ASSETS"),
    ],
)
async def test_settings_refuse_an_order(tmp_path: Path, change: dict[str, Any], reason: str) -> None:
    rig = Rig(tmp_path, **change)
    with pytest.raises(TradeRefused, match=reason):
        await rig.executor().buy("BTC", Decimal(20000))
    assert rig.exchange.count("POST") == 0
    assert rig.journal.rows("live") == []
    await rig.http.aclose()
    rig.journal.close()


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("canWithdraw", True, "can withdraw"),
        ("canWithdrawFiat", None, "can withdraw"),
        ("canTrade", False, "no trading permission"),
        ("balances", [], "not enough IDR"),
    ],
)
async def test_account_refuses_an_order(rig: Rig, field: str, value: Any, reason: str) -> None:
    rig.exchange.account[field] = value
    with pytest.raises(TradeRefused, match=reason):
        await rig.executor().buy("BTC", Decimal(20000))
    assert rig.exchange.count("POST") == 0


async def test_market_conditions_refuse_an_order(rig: Rig) -> None:
    rig.exchange.pair["is_market_suspended"] = 1
    rig.exchange.bid = "900000000"
    with pytest.raises(TradeRefused) as refused:
        await rig.executor().buy("BTC", Decimal(5000))
    text = str(refused.value)
    assert "suspended" in text
    assert "spread" in text
    assert "minimum" in text


async def test_halt_blocks_until_resumed(rig: Rig) -> None:
    rig.halt.set()
    with pytest.raises(TradeRefused, match="halted"):
        await rig.executor().buy("BTC", Decimal(20000))
    rig.halt.clear()
    assert (await rig.executor().buy("BTC", Decimal(20000))).state == DONE


async def test_daily_count_and_loss_stop_buys_but_not_the_exit(rig: Rig) -> None:
    await rig.executor().buy("BTC", Decimal(24000))
    rig.exchange.bid, rig.exchange.ask = "500000000", "500001000"  # position loses about IDR 11,000
    with pytest.raises(TradeRefused, match="DAILY_LOSS"):
        await rig.executor().buy("BTC", Decimal(20000))
    assert (await rig.executor().sell("BTC")).state == DONE
    with pytest.raises(TradeRefused, match="DAILY_LOSS"):
        await rig.executor().buy("BTC", Decimal(20000))
    rig.clock.advance(86400)
    for _ in range(3):
        await rig.executor().buy("BTC", Decimal(20000))
    with pytest.raises(TradeRefused, match="BUYS_PER_DAY"):
        await rig.executor().buy("BTC", Decimal(20000))


async def test_coins_not_bought_here_cannot_be_sold(rig: Rig) -> None:
    with pytest.raises(TradeRefused, match="only positions bought"):
        await rig.executor().sell("BTC", Decimal("0.5"))


async def test_refused_order_leaves_no_position(rig: Rig) -> None:
    rig.exchange.place_mode = "reject"
    row = await rig.executor().buy("BTC", Decimal(20000))
    assert row.state == REJECTED
    assert rig.journal.book("live", rig.clock.now()).unresolved == ()


async def test_timeout_after_acceptance_finds_the_order_and_never_resends(rig: Rig) -> None:
    rig.exchange.place_mode = "timeout_accepted"
    assert (await rig.executor().buy("BTC", Decimal(20000))).state == DONE
    assert rig.exchange.count("POST") == 1


async def test_lost_order_blocks_new_ones_until_reconciled(rig: Rig) -> None:
    rig.exchange.place_mode = "timeout_lost"
    row = await rig.executor().buy("BTC", Decimal(20000))
    assert row.state == SENDING
    assert "secret-url" not in row.note
    assert rig.exchange.count("POST") == 1
    rig.exchange.place_mode = "ok"
    with pytest.raises(TradeRefused, match="unresolved"):
        await rig.executor().buy("BTC", Decimal(20000))
    assert (await rig.executor().reconcile())[0].state == SENDING  # too early to call it lost
    rig.clock.advance(900)
    assert (await rig.executor().reconcile())[0].state == REJECTED
    assert (await rig.executor().buy("BTC", Decimal(20000))).state == DONE


async def test_unfilled_rest_is_cancelled_and_the_part_is_kept(rig: Rig) -> None:
    rig.exchange.status = "PARTIALLY_FILLED"
    rig.exchange.fill_ratio = Decimal("0.5")
    row = await rig.executor().buy("BTC", Decimal(20000))
    assert rig.exchange.count("DELETE") == 1
    assert (row.state, row.note) == (DONE, "CANCELLED")
    assert row.filled == row.quantity / 2


async def test_missing_trade_history_keeps_the_order_unresolved(rig: Rig) -> None:
    rig.exchange.hide_trades = True
    assert (await rig.executor().buy("BTC", Decimal(20000))).state == OPEN
    rig.exchange.hide_trades = False
    assert (await rig.executor().reconcile())[0].state == DONE


def test_cli_refuses_when_off_and_can_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path))
    for name in ("TRADING_MODE", "INDODAX_API_KEY", "INDODAX_API_SECRET"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["trade-order", "buy", "BTC", "--idr", "20000"]) == 1
    assert "TRADING_MODE is off" in capsys.readouterr().err
    assert cli.main(["trade-order", "buy", "BTC", "--idr", "20000", "--live"]) == 2
    assert cli.main(["trade-halt"]) == 0
    assert cli.main(["trade-status"]) == 0
    assert "halted yes" in capsys.readouterr().out
    assert cli.main(["trade-resume"]) == 0
    assert not (tmp_path / "HALT").exists()
    with pytest.raises(SystemExit):
        cli.main(["trade-order", "buy", "BTC"])

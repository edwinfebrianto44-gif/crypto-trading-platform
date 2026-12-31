"""Indodax Trade API V2: signed spot-trading client, plus the public market rules an order needs.

Official docs: https://github.com/btcid/indodax-official-api-docs (INDODAX-TradeAPI-2-Private.md).
- Signed requests carry ``X-APIKEY`` and ``Sign`` = HMAC-SHA256(secret, query string or form body).
- Placing an order is never retried. When the outcome is not certain the client raises
  ``OrderUnknownError``; the caller must look the order up by its client order ID before doing anything else.
- There is deliberately no withdrawal or deposit method here.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlencode

import httpx

from app.core.resilience.backoff import TransientError

if TYPE_CHECKING:
    from pydantic import SecretStr

    from app.core.clock import Clock

Side = Literal["BUY", "SELL"]
ORDER_NOT_FOUND = -2013
# "Internal error" and "unknown error / duplicate request": the order may exist.
_UNCERTAIN_CODES = frozenset({-1000, -1001})


class TradeApiError(Exception):
    """The exchange answered and refused the request."""

    def __init__(self, status: int, code: int, message: str) -> None:
        super().__init__(f"indodax refused the request (HTTP {status}, code {code}): {message}")
        self.status = status
        self.code = code


class OrderUnknownError(Exception):
    """An order request got no conclusive answer: it may or may not have been accepted."""


@dataclass(frozen=True, slots=True)
class PairRules:
    symbol: str  # BTCIDR
    tick: Decimal
    quantity_step: Decimal
    min_idr: Decimal
    min_quantity: Decimal
    taker_fee: Decimal  # fraction, 0.002 = 0.2 %
    suspended: bool
    maintenance: bool


@dataclass(frozen=True, slots=True)
class Quote:
    bid: Decimal
    ask: Decimal
    server_time_s: int


@dataclass(frozen=True, slots=True)
class Account:
    can_trade: bool
    can_withdraw: bool
    free: dict[str, Decimal]


@dataclass(frozen=True, slots=True)
class OrderState:
    order_id: str
    full_order_id: str
    status: str
    executed: Decimal


@dataclass(frozen=True, slots=True)
class Fills:
    quantity: Decimal
    quote_idr: Decimal
    fee_idr: Decimal


def sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def plain(value: Decimal) -> str:
    """Decimal without exponent, as the API expects."""
    return format(value.normalize(), "f")


def _dec(data: Mapping[str, Any], key: str) -> Decimal:
    try:
        value = Decimal(str(data[key]))
    except (KeyError, InvalidOperation):
        raise TransientError(f"indodax: field {key!r} is missing or not a number") from None
    if not value.is_finite() or value < 0:
        raise TransientError(f"indodax: field {key!r} is out of range")
    return value


def _positive(data: Mapping[str, Any], key: str) -> Decimal:
    value = _dec(data, key)
    if value == 0:
        raise TransientError(f"indodax: field {key!r} is zero")
    return value


def _decode(response: httpx.Response) -> Any:
    try:
        return json.loads(response.text, parse_float=Decimal)
    except ValueError:
        return None


def _error_code(body: Any) -> int | None:
    if isinstance(body, dict) and "code" in body:
        try:
            return int(body["code"])
        except (TypeError, ValueError):
            return None
    return None


class IndodaxTradeClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        clock: Clock,
        api_key: SecretStr | None = None,
        api_secret: SecretStr | None = None,
        trade_base: str = "https://api.indodax.com",
        public_base: str = "https://indodax.com",
        recv_window_ms: int = 5000,
    ) -> None:
        self._http = http
        self._clock = clock
        self._key = api_key
        self._secret = api_secret
        self._trade = trade_base.rstrip("/")
        self._public = public_base.rstrip("/")
        self._window = recv_window_ms

    # Public market data

    async def pair_rules(self, symbol: str) -> PairRules:
        pairs = await self._get_public("/api/pairs")
        increments = await self._get_public("/api/price_increments")
        pair = next(
            (p for p in pairs if isinstance(p, dict) and p.get("symbol") == symbol)
            if isinstance(pairs, list)
            else iter(()),
            None,
        )
        if pair is None:
            raise TransientError(f"indodax: no trading rules for {symbol}")
        table = increments.get("increments") if isinstance(increments, dict) else None
        ticker_id = str(pair.get("ticker_id"))
        tick_source = table if isinstance(table, dict) and ticker_id in table else None
        return PairRules(
            symbol=symbol,
            tick=_positive(tick_source, ticker_id) if tick_source else _positive(pair, "price_precision"),
            quantity_step=_positive(pair, "quantity_increment"),
            min_idr=_dec(pair, "trade_min_base_currency"),
            min_quantity=_dec(pair, "trade_min_traded_currency"),
            taker_fee=_dec(pair, "trade_fee_percent_taker") / 100,
            # A missing flag counts as suspended.
            suspended=str(pair.get("is_market_suspended", 1)) != "0",
            maintenance=str(pair.get("is_maintenance", 1)) != "0",
        )

    async def quote(self, symbol: str) -> Quote:
        body = await self._get_public(f"/api/ticker/{symbol.lower()}")
        ticker = body.get("ticker") if isinstance(body, dict) else None
        if not isinstance(ticker, dict):
            raise TransientError(f"indodax: no ticker for {symbol}")
        return Quote(
            bid=_positive(ticker, "buy"),
            ask=_positive(ticker, "sell"),
            server_time_s=int(_positive(ticker, "server_time")),
        )

    # Signed endpoints

    async def account(self) -> Account:
        body = await self._signed("GET", "/api/v2/account", {"omitZeroBalances": "true"})
        if not isinstance(body, dict) or not isinstance(body.get("balances"), list):
            raise TransientError("indodax: unexpected account response")
        return Account(
            can_trade=body.get("canTrade") is True,
            # Anything but an explicit false counts as a withdrawal permission.
            can_withdraw=body.get("canWithdraw") is not False or body.get("canWithdrawFiat") is not False,
            free={str(b["asset"]).upper(): _dec(b, "free") for b in body["balances"]},
        )

    async def place_limit(
        self, *, symbol: str, side: Side, price: Decimal, quantity: Decimal, client_id: str
    ) -> OrderState:
        """Place one limit order; ``TradeApiError`` = refused, ``OrderUnknownError`` = not certain."""
        params = {
            "symbol": symbol,
            "side": side,
            "type": "LIMIT",
            "price": plain(price),
            "quantity": plain(quantity),
            "newClientOrderId": client_id,
            "timeInForce": "GTC",
        }
        try:
            return _order_state(await self._signed("POST", "/api/v2/order", params))
        except TransientError as exc:
            raise OrderUnknownError(str(exc)) from None

    async def order(self, symbol: str, client_id: str) -> OrderState | None:
        """State of an order, or ``None`` when the exchange does not (yet) know it."""
        try:
            body = await self._signed(
                "GET", "/api/v2/order", {"symbol": symbol, "origClientOrderId": client_id}
            )
        except TradeApiError as exc:
            if exc.code == ORDER_NOT_FOUND:
                return None
            raise
        return _order_state(body)

    async def cancel(self, symbol: str, client_id: str) -> None:
        """Request cancellation. An order that is already gone is not an error."""
        try:
            await self._signed("DELETE", "/api/v2/order", {"symbol": symbol, "origClientOrderId": client_id})
        except TradeApiError as exc:
            if exc.code != ORDER_NOT_FOUND:
                raise

    async def fills(self, symbol: str, client_id: str) -> Fills:
        body = await self._signed(
            "GET", "/api/v2/myTrades", {"symbol": symbol.lower(), "clientOrderId": client_id, "limit": "1000"}
        )
        rows = body.get("data") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise TransientError("indodax: unexpected trade history response")
        quantity = quote = fee = Decimal(0)
        for row in rows:
            # Do not rely on the server-side filter for accounting.
            if row.get("clientOrderId") != client_id:
                continue
            if str(row.get("commissionAsset")).upper() != "IDR":
                raise TransientError("indodax: commission is not in IDR")
            quantity += _dec(row, "qty")
            quote += _dec(row, "quoteQty")
            fee += _dec(row, "commission")
        return Fills(quantity, quote, fee)

    async def _get_public(self, path: str) -> Any:
        response = await self._send("GET", f"{self._public}{path}", {}, None)
        body = _decode(response)
        if response.status_code != 200 or body is None:
            raise TransientError(f"indodax {path}: HTTP {response.status_code}")
        return body

    async def _signed(self, method: str, path: str, params: Mapping[str, str]) -> Any:
        if self._key is None or self._secret is None:
            raise TradeApiError(0, 0, "INDODAX_API_KEY and INDODAX_API_SECRET are not set")
        payload = urlencode(
            {**params, "timestamp": int(self._clock.time() * 1000), "recvWindow": self._window}
        )
        headers = {
            "Accept": "application/json",
            "X-APIKEY": self._key.get_secret_value(),
            "Sign": sign(self._secret.get_secret_value(), payload),
        }
        url = f"{self._trade}{path}"
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            response = await self._send(method, url, headers, payload)
        else:
            response = await self._send(method, f"{url}?{payload}", headers, None)
        body = _decode(response)
        code = _error_code(body)
        if response.status_code == 200 and body is not None and code is None:
            return body
        if (
            code is not None
            and 400 <= response.status_code < 500
            and response.status_code not in (408, 429)
            and code not in _UNCERTAIN_CODES
        ):
            raise TradeApiError(response.status_code, code, str(body.get("msg", ""))[:200])
        raise TransientError(f"indodax {method} {path}: HTTP {response.status_code}, code {code}")

    async def _send(
        self, method: str, url: str, headers: Mapping[str, str], content: str | None
    ) -> httpx.Response:
        try:
            # Never follow a redirect with a signed request.
            return await self._http.request(
                method, url, headers=dict(headers), content=content, follow_redirects=False
            )
        except httpx.HTTPError as exc:
            # The exception text can hold the signed URL, so only its type is reported.
            raise TransientError(f"indodax {method}: {type(exc).__name__}") from None


def _order_state(body: Any) -> OrderState:
    if not isinstance(body, dict) or "orderId" not in body:
        raise TransientError("indodax: unexpected order response")
    return OrderState(
        order_id=str(body["orderId"]),
        full_order_id=str(body.get("fullOrderId", "")),
        status=str(body.get("status", "NEW")).upper(),
        executed=_dec(body, "executedQty"),
    )

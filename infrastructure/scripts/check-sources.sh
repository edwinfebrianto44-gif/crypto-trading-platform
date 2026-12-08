#!/usr/bin/env bash
# Check that this host can reach the external data sources (blueprint §4.2). Run on every new host:
#   bash infrastructure/scripts/check-sources.sh
# A source can be blocked by region, ISP or a corporate firewall even when the rest of the internet works.
# For failed TLS connections the certificate issuer is shown: an issuer such as a firewall vendor means
# the network intercepts that domain. Do not work around such controls; use another network or source.
set -uo pipefail

issuer() {
  timeout 10 openssl s_client -connect "$1:443" -servername "$1" </dev/null 2>/dev/null \
    | openssl x509 -noout -issuer 2>/dev/null | sed -E 's/.*O ?= ?([^,]+).*/\1/'
}

http_check() {
  local name=$1 url=$2 code host note=""
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$url")
  if [[ "$code" == "000" ]]; then
    host=$(sed -E 's#https://([^/:]+).*#\1#' <<<"$url")
    note="  (TLS/connection failed; certificate issuer: $(issuer "$host" || true))"
  fi
  printf '%-36s HTTP %s%s\n' "$name" "$code" "$note"
}

ws_check() {
  local name=$1 url=$2 status
  # A WebSocket handshake answers "101 Switching Protocols". The connection is then cut by --max-time.
  status=$(curl -s -i -N --http1.1 --max-time 5 \
    -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
    -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' "$url" 2>/dev/null | head -n 1 | tr -d '\r')
  printf '%-36s %s\n' "$name" "${status:-no response}"
}

echo "== Binance market data (primary)"
http_check "data-api.binance.vision ping" "https://data-api.binance.vision/api/v3/ping"
ws_check "data-stream.binance.vision (WS)" "https://data-stream.binance.vision/ws/btcusdt@kline_1m"
http_check "data.binance.vision (dumps)" "https://data.binance.vision/?prefix=data/spot/daily/klines/BTCUSDT/1m/"
http_check "api.binance.com ping" "https://api.binance.com/api/v3/ping"
ws_check "stream.binance.com:9443 (WS)" "https://stream.binance.com:9443/ws/btcusdt@kline_1m"

echo "== Comparison exchanges (price cross-check)"
http_check "api.kraken.com" "https://api.kraken.com/0/public/Time"
http_check "api.exchange.coinbase.com" "https://api.exchange.coinbase.com/products/BTC-USD/ticker"
http_check "www.okx.com" "https://www.okx.com/api/v5/public/time"
http_check "api.bybit.com" "https://api.bybit.com/v5/market/time"
http_check "api.kucoin.com" "https://api.kucoin.com/api/v1/timestamp"

echo "== IDR market and FX"
http_check "indodax.com ticker BTC/IDR" "https://indodax.com/api/ticker/btcidr"
http_check "api.tokocrypto.com" "https://www.tokocrypto.com/open/v1/common/time"
http_check "api.frankfurter.app USD/IDR" "https://api.frankfurter.app/latest?from=USD&to=IDR"

echo "== Aggregators and sentiment"
http_check "api.coingecko.com ping" "https://api.coingecko.com/api/v3/ping"
http_check "api.alternative.me fng" "https://api.alternative.me/fng/?limit=1"
ws_check "jetstream (Bluesky, WS)" "https://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"

echo "== Notification"
http_check "api.telegram.org" "https://api.telegram.org"

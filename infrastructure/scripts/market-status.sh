#!/usr/bin/env bash
# Candle coverage per market and timeframe, plus freshness of the live stream.
#   bash infrastructure/scripts/market-status.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

query() { docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "$1"; }

query "
SELECT m.exchange_symbol AS market, c.timeframe,
       count(*) AS candles,
       to_char(min(c.open_time), 'YYYY-MM-DD') AS first_day,
       to_char(max(c.open_time) AT TIME ZONE 'Asia/Jakarta', 'MM-DD HH24:MI') AS last_open_wib,
       count(*) FILTER (WHERE c.source = 'ws') AS from_ws
FROM candles c JOIN markets m ON m.id = c.market_id
GROUP BY m.exchange_symbol, c.timeframe
ORDER BY m.exchange_symbol,
         array_position(ARRAY['1m','5m','15m','1h','4h','1d','1w'], c.timeframe)"

echo "missing candles between the first and last stored candle (0 = no holes):"
query "
WITH d(timeframe, seconds) AS (VALUES ('1m', 60), ('5m', 300), ('15m', 900), ('1h', 3600),
                                      ('4h', 14400), ('1d', 86400), ('1w', 604800))
SELECT c.timeframe,
       sum(s.expected - s.actual) AS missing_total,
       max(s.expected - s.actual) AS worst_market
FROM (SELECT market_id, timeframe, count(*) AS actual, min(open_time) AS first, max(open_time) AS last
      FROM candles GROUP BY market_id, timeframe) c
JOIN d USING (timeframe)
CROSS JOIN LATERAL (SELECT c.actual,
                           (extract(epoch FROM c.last - c.first) / d.seconds)::bigint + 1 AS expected) s
GROUP BY c.timeframe
ORDER BY array_position(ARRAY['1m','5m','15m','1h','4h','1d','1w'], c.timeframe)"

query "
SELECT m.exchange_symbol AS market,
       round(extract(epoch FROM now() - max(c.close_time))::numeric) AS seconds_since_last_1m_close
FROM candles c JOIN markets m ON m.id = c.market_id
WHERE c.timeframe = '1m'
GROUP BY m.exchange_symbol ORDER BY 1"

echo "live stream heartbeat:"
docker compose exec -T redis sh -c 'redis-cli --no-auth-warning -a "$REDIS_PASSWORD" HGETALL src:binance.ws'

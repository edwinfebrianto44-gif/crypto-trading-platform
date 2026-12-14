#!/usr/bin/env bash
# Candle coverage per market and timeframe, freshness of each data source, latest order book per market,
# and market alerts of the last 24 hours.
#   bash infrastructure/scripts/market-status.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

query() { docker compose exec -T timescaledb psql -U postgres -d crypto_intel -c "$1"; }

query "
SELECT m.exchange AS exchange, m.exchange_symbol AS market, c.timeframe,
       count(*) AS candles,
       to_char(min(c.open_time), 'YYYY-MM-DD') AS first_day,
       to_char(max(c.open_time) AT TIME ZONE 'Asia/Jakarta', 'MM-DD HH24:MI') AS last_open_wib,
       count(*) FILTER (WHERE c.source = 'ws') AS from_ws
FROM candles c JOIN markets m ON m.id = c.market_id
GROUP BY m.exchange, m.exchange_symbol, c.timeframe
ORDER BY m.exchange, m.exchange_symbol,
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

echo "latest order book per market (spread in basis points, depth in millions of quote currency):"
query "
SELECT DISTINCT ON (m.exchange_symbol, o.source) m.exchange_symbol AS market, o.source,
       to_char(o.ts AT TIME ZONE 'Asia/Jakarta', 'MM-DD HH24:MI:SS') AS wib,
       round(o.spread_bps::numeric, 3) AS spread_bps, o.bid_levels AS levels,
       round((o.bid_depth_1pct / 1e6)::numeric, 2) AS bid_1pct, round((o.ask_depth_1pct / 1e6)::numeric, 2) AS ask_1pct,
       round((o.bid_depth_2pct / 1e6)::numeric, 2) AS bid_2pct, round((o.ask_depth_2pct / 1e6)::numeric, 2) AS ask_2pct
FROM orderbook_snapshots o JOIN markets m ON m.id = o.market_id
ORDER BY m.exchange_symbol, o.source, o.ts DESC"

echo "cross-source price check, last hour (deviation from the Binance mid in basis points):"
query "
SELECT m.exchange_symbol AS market, p.source, count(*) AS checks,
       round(avg(p.deviation_bps)::numeric, 1) AS avg_bps, round(max(abs(p.deviation_bps))::numeric, 1) AS max_abs_bps,
       round(max(p.threshold_bps)::numeric, 0) AS threshold_bps, count(*) FILTER (WHERE p.divergent) AS divergent,
       to_char(max(p.ts) AT TIME ZONE 'Asia/Jakarta', 'HH24:MI:SS') AS last_wib
FROM price_checks p JOIN markets m ON m.id = p.market_id
WHERE p.ts > now() - interval '1 hour'
GROUP BY 1, 2 ORDER BY 1, 2"

echo "market alerts, last 24 hours (SHADOW = passed the gate, not sent because of shadow mode):"
query "
SELECT kind, severity, status, count(*), coalesce(max(suppression_reason), '') AS last_reason
FROM alerts WHERE created_at > now() - interval '24 hours'
GROUP BY kind, severity, status ORDER BY kind, severity, status"

for source in binance.ws binance.book binance.fx indodax.rest okx.rest coingecko; do
  echo "data source heartbeat src:$source:"
  docker compose exec -T redis sh -c "redis-cli --no-auth-warning -a \"\$REDIS_PASSWORD\" HGETALL src:$source"
done

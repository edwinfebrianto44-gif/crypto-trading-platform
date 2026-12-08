#!/usr/bin/env bash
# End-to-end test of alert #8 (Data Source Failure) and gap repair. Sends two real Telegram messages and
# takes about 7 minutes.
#   bash infrastructure/scripts/source-failure-smoke.sh
# 1. Recreate the ingestor with an unreachable WebSocket address (the service itself keeps running).
# 2. Wait for the "DATA SOURCE FAILURE" notification.
# 3. Restore the address, wait for "DATA SOURCE PULIH", and check that the missed candles were repaired.
set -euo pipefail
cd "$(dirname "$0")/../.."

restore() { docker compose up -d ingestor >/dev/null 2>&1 || true; }
trap restore EXIT
fail() { echo "FAIL: $*"; exit 1; }
query() { docker compose exec -T timescaledb psql -U postgres -d crypto_intel -At -c "$1"; }
wait_for_sent() {
  local kind=$1 since=$2 timeout=$3
  local deadline=$((SECONDS + timeout))
  until (( $(query "SELECT count(*) FROM notifications WHERE kind = '$kind' AND status = 'sent'
                    AND requested_at >= '$since'") > 0 )); do
    (( SECONDS < deadline )) || fail "$kind not sent within ${timeout}s"
    sleep 10
  done
}
holes_1m() {
  query "SELECT count(*) FROM generate_series(date_trunc('minute', now()) - interval '60 minutes',
                                              date_trunc('minute', now()) - interval '2 minutes',
                                              interval '1 minute') t(ts)
         WHERE NOT EXISTS (SELECT 1 FROM candles c JOIN markets m ON m.id = c.market_id
                           WHERE m.exchange_symbol = 'BTCUSDT' AND c.timeframe = '1m' AND c.open_time = t.ts)"
}

started=$(query "SELECT now()")
echo "== breaking the stream address at $(date -u +%H:%M:%S) UTC"
INGEST_BINANCE_WS_BASE=wss://unreachable.invalid docker compose up -d ingestor >/dev/null 2>&1
begin=$SECONDS
wait_for_sent data_source_down "$started" 600
echo "   ok: data_source_down sent after $((SECONDS - begin))s"
echo "   1m holes for BTCUSDT in the last hour: $(holes_1m)"

recovered_since=$(query "SELECT now()")
docker compose up -d ingestor >/dev/null 2>&1
begin=$SECONDS
wait_for_sent data_source_recovered "$recovered_since" 300
echo "   ok: data_source_recovered sent after $((SECONDS - begin))s"

deadline=$((SECONDS + 120))
until [[ "$(holes_1m)" == "0" ]]; do
  (( SECONDS < deadline )) || fail "missed candles were not repaired"
  sleep 10
done
echo "   ok: missed 1m candles repaired (0 holes in the last hour)"

query "SELECT kind, status, telegram_message_id FROM notifications
       WHERE requested_at >= '$started' ORDER BY requested_at"
echo "SOURCE FAILURE SMOKE TEST PASSED"

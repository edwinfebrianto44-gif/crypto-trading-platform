#!/usr/bin/env bash
# End-to-end test of the service-down and service-recovered Telegram alerts (sends two real messages).
#   bash infrastructure/scripts/alert-smoke.sh [service]
# Stops the service, waits for the "SERVICE TIDAK AKTIF" notification to be sent, starts the service again
# and waits for "SERVICE PULIH".
set -euo pipefail
cd "$(dirname "$0")/../.."

SERVICE=${1:-ingestor}
# Always leave the service running, also when the script fails half-way.
trap 'docker compose start "$SERVICE" >/dev/null 2>&1 || true' EXIT
fail() { echo "FAIL: $*"; exit 1; }
query() { docker compose exec -T timescaledb psql -U postgres -d crypto_intel -At -c "$1"; }
sent_count() {
  query "SELECT count(*) FROM notifications WHERE kind = '$1' AND status = 'sent' AND requested_at >= '$2'"
}
wait_for_sent() {
  local kind=$1 since=$2 timeout=$3
  local deadline=$((SECONDS + timeout))
  until (( $(sent_count "$kind" "$since") > 0 )); do
    (( SECONDS < deadline )) || fail "$kind not sent within ${timeout}s"
    sleep 5
  done
}

started=$(query "SELECT now()")
echo "== stopping $SERVICE at $(date -u +%H:%M:%S) UTC"
docker compose stop "$SERVICE" >/dev/null
begin=$SECONDS
wait_for_sent service_down "$started" 240
echo "   ok: service_down sent after $((SECONDS - begin))s"

recovered_since=$(query "SELECT now()")
docker compose start "$SERVICE" >/dev/null
begin=$SECONDS
wait_for_sent service_recovered "$recovered_since" 120
echo "   ok: service_recovered sent after $((SECONDS - begin))s"

query "SELECT kind, status, telegram_message_id FROM notifications
       WHERE requested_at >= '$started' ORDER BY requested_at"
echo "ALERT SMOKE TEST PASSED"

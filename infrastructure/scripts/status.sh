#!/usr/bin/env bash
# Show stack status: containers, migration version, seeded watchlist, recent system events, recent jobs.
# Usage (repository root):  bash infrastructure/scripts/status.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

query() {
  docker compose exec -T timescaledb psql -U postgres -d crypto_intel -At -F ' | ' -c "$1"
}

echo "=== containers ==="
docker compose ps -a --format 'table {{.Service}}\t{{.Status}}'

echo
echo "=== telegram delivery ==="
docker compose exec -T redis sh -c 'redis-cli --no-auth-warning -a "$REDIS_PASSWORD" GET notify:delivery_state'

echo
echo "=== last 5 notifications ==="
query "SELECT to_char(requested_at, 'YYYY-MM-DD HH24:MI:SS'), kind, severity, status, attempts, coalesce(error, '')
       FROM notifications ORDER BY requested_at DESC LIMIT 5"

echo
echo "=== migration version ==="
query "SELECT version_num FROM alembic_version"

echo
echo "=== watchlist ==="
query "SELECT a.symbol, m.exchange, m.exchange_symbol, m.is_primary, w.is_active
       FROM watchlist w
       JOIN assets a ON a.id = w.asset_id
       JOIN markets m ON m.asset_id = a.id
       ORDER BY a.id, m.id"

echo
echo "=== last 10 system events (UTC) ==="
query "SELECT to_char(ts, 'YYYY-MM-DD HH24:MI:SS'), service, level, event, details->>'exit_code'
       FROM system_events ORDER BY ts DESC LIMIT 10"

echo
echo "=== last 5 job runs ==="
query "SELECT to_char(started_at, 'YYYY-MM-DD HH24:MI:SS'), job, status, details::text
       FROM job_runs ORDER BY started_at DESC LIMIT 5"

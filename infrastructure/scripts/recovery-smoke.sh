#!/usr/bin/env bash
# Recovery smoke test against the running stack (repository root):
#   bash infrastructure/scripts/recovery-smoke.sh
# 1. Graceful stop: SIGTERM -> exit code 0 and a service_stopped event with exit_code 0.
# 2. Crash: SIGKILL the service process -> Docker restarts the container and it becomes healthy again.
# 3. Redis restart: services keep running, heartbeats and event persistence resume.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ "$(id -u)" -eq 0 ]] || { echo "run as root (needs to signal container processes)" >&2; exit 1; }

SERVICE=ingestor
fail() { echo "FAIL: $*" >&2; exit 1; }
container() { docker compose ps -a -q "$1"; }
health() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$(container "$1")"; }
query() { docker compose exec -T timescaledb psql -U postgres -d crypto_intel -At -c "$1"; }

wait_healthy() {
  local service=$1 deadline=$((SECONDS + ${2:-120}))
  until [[ "$(health "$service")" == "healthy" ]]; do
    (( SECONDS < deadline )) || fail "$service not healthy within timeout"
    sleep 3
  done
}

echo "== 1. graceful stop of $SERVICE"
wait_healthy "$SERVICE"
before=$(query "SELECT count(*) FROM system_events WHERE service='$SERVICE' AND event='system.service_stopped' AND details->>'exit_code'='0'")
docker compose stop "$SERVICE" >/dev/null
code=$(docker inspect -f '{{.State.ExitCode}}' "$(container "$SERVICE")")
[[ "$code" == "0" ]] || fail "exit code after SIGTERM was $code"
docker compose start "$SERVICE" >/dev/null
wait_healthy "$SERVICE"
deadline=$((SECONDS + 60))
until (( $(query "SELECT count(*) FROM system_events WHERE service='$SERVICE' AND event='system.service_stopped' AND details->>'exit_code'='0'") > before )); do
  (( SECONDS < deadline )) || fail "service_stopped event with exit_code 0 not persisted"
  sleep 2
done
echo "   ok: exit code 0, service_stopped persisted"

echo "== 2. crash (SIGKILL) of $SERVICE"
restarts_before=$(docker inspect -f '{{.RestartCount}}' "$(container "$SERVICE")")
# Kill the Python process from the host. PID 1 in the container is docker-init; its child is the service.
# `docker kill` is not used because Docker treats it as a manual stop and would not restart the container.
init_pid=$(docker inspect -f '{{.State.Pid}}' "$(container "$SERVICE")")
pkill -KILL -P "$init_pid" || fail "no service process found under docker-init (pid $init_pid)"
deadline=$((SECONDS + 60))
until (( $(docker inspect -f '{{.RestartCount}}' "$(container "$SERVICE")") > restarts_before )); do
  (( SECONDS < deadline )) || fail "container was not restarted after the crash"
  sleep 2
done
wait_healthy "$SERVICE"
echo "   ok: restarted by Docker and healthy again"

echo "== 3. redis restart"
events_before=$(query "SELECT count(*) FROM system_events")
docker compose restart redis >/dev/null
wait_healthy redis
for service in ingestor analysis notifier; do
  [[ "$(docker inspect -f '{{.State.Running}}' "$(container "$service")")" == "true" ]] || fail "$service stopped during redis restart"
done
# A new lifecycle event must flow publisher -> redis -> notifier -> database after the restart.
docker compose restart analysis >/dev/null
wait_healthy analysis
deadline=$((SECONDS + 90))
until (( $(query "SELECT count(*) FROM system_events") > events_before )); do
  (( SECONDS < deadline )) || fail "no events persisted after redis restart"
  sleep 3
done
for service in ingestor analysis notifier; do wait_healthy "$service" 90; done
echo "   ok: services survived the redis restart and event persistence resumed"

echo "ALL RECOVERY CHECKS PASSED"

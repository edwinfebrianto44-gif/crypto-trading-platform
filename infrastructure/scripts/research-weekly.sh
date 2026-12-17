#!/usr/bin/env bash
# Weekly research run on the laptop (SPEC §B.5, docs/SIGNALS.md): incremental backfill of the
# data.binance.vision file cache, event study, walk-forward and the live outcome check, at the lowest CPU
# priority in a one-off analysis container. Started by cron (schedule-research.sh) or by hand:
#
#   bash infrastructure/scripts/research-weekly.sh
#
# The cache lives in ./research-cache when the lead's compose volume for RESEARCH_CACHE_DIR is set up;
# otherwise the container's /tmp/research is used and files are downloaded again each week.
set -euo pipefail
cd "$(dirname "$0")/../.." || exit 1

fail() {
  echo "research-weekly: $*" >&2
  exit 1
}

command -v docker >/dev/null 2>&1 || fail "docker is not installed"
docker info >/dev/null 2>&1 || fail "no access to Docker for $(id -un)"

mkdir -p logs
log="logs/research-weekly-$(date -u +%Y%m%dT%H%M%SZ).log"
lock="logs/research-weekly.lock"

exec 9>"$lock"
flock -n 9 || fail "another research run is still going (lock $lock)"

echo "research weekly started $(date -u '+%Y-%m-%d %H:%M:%S UTC'); log $log"
status=0
docker compose run --rm --no-deps analysis nice -n 19 python -m app.cli research weekly >"$log" 2>&1 || status=$?
echo "research weekly finished with status $status $(date -u '+%Y-%m-%d %H:%M:%S UTC')" | tee -a "$log"

# Keep the last 12 logs.
ls -1t logs/research-weekly-*.log 2>/dev/null | tail -n +13 | xargs -r rm -f --
exit "$status"

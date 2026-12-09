#!/usr/bin/env bash
# Run one backup job now, outside the schedule (docs/BACKUP.md).
#
#   bash infrastructure/scripts/backup-now.sh [critical|full|restore-test|offsite|list]   (default: critical)
#
# Uses the same container definition as the scheduler, so the result is recorded in job_runs and the
# notifier treats it like a scheduled run.
set -euo pipefail
cd "$(dirname "$0")/../.."

mode="${1:-critical}"
case "$mode" in
  critical | full | restore-test | offsite | list) ;;
  *)
    echo "usage: $0 [critical|full|restore-test|offsite|list]" >&2
    exit 2
    ;;
esac
exec docker compose run --rm -T backup "$mode" </dev/null

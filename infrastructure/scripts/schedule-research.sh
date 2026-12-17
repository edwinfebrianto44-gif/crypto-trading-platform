#!/usr/bin/env bash
# Installs the weekly research run (SPEC §B.5) in this user's crontab: every Sunday 02:00 WIB, converted to
# the machine's time zone. Nothing is installed unless this script is run by hand (the user's approval).
#
#   bash infrastructure/scripts/schedule-research.sh            # install or replace the entry
#   bash infrastructure/scripts/schedule-research.sh --dry-run  # print the entry, change nothing
#   bash infrastructure/scripts/schedule-research.sh --cancel   # remove the entry
set -euo pipefail
cd "$(dirname "$0")/../.." || exit 1
REPO=$(pwd)
MARKER="# crypto-intel weekly research"

fail() {
  echo "schedule-research: $*" >&2
  exit 1
}

dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --cancel)
      command -v crontab >/dev/null 2>&1 || fail "cron is not installed (sudo apt install cron)"
      { crontab -l 2>/dev/null | grep -vF "$MARKER" || true; } | crontab -
      echo "weekly research run removed from the crontab"
      exit 0
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    *) fail "unknown option: $1" ;;
  esac
done

if [ "$(id -u)" = 0 ] && [ "$(stat -c %u .)" != 0 ]; then
  fail "run this as $(stat -c %U .), the owner of $REPO, without sudo (the run uses that user's cron)"
fi

# Sunday 02:00 WIB (UTC+7) is Saturday 19:00 UTC; cron reads its fields in the system time zone.
next_sunday=$(TZ=Asia/Jakarta date -d "next sunday 02:00" +%s 2>/dev/null) \
  || fail "cannot compute the next Sunday 02:00 WIB (GNU date needed)"
fields=$(env -u TZ date -d "@$next_sunday" '+%M %H * * %w')
line="$fields cd $(printf '%q' "$REPO") && /bin/bash infrastructure/scripts/research-weekly.sh >/dev/null 2>&1 $MARKER"

if [ "$dry_run" = 1 ]; then
  echo "$line"
  exit 0
fi

command -v crontab >/dev/null 2>&1 || fail "cron is not installed (sudo apt install cron)"
docker info >/dev/null 2>&1 || fail "no access to Docker for $(id -un)"
pgrep -x cron >/dev/null 2>&1 || pgrep -x crond >/dev/null 2>&1 \
  || fail "the cron service is not running (sudo systemctl enable --now cron)"

{
  crontab -l 2>/dev/null | grep -vF "$MARKER" || true
  echo "$line"
} | crontab -

echo "weekly research run scheduled: Sundays 02:00 WIB ($(env -u TZ date -d "@$next_sunday" '+%a %H:%M %Z') here)"
echo "  next run: $(env -u TZ date -d "@$next_sunday" '+%Y-%m-%d %H:%M %Z')"
echo "The machine must be on and awake then; logs in logs/research-weekly-*.log"
echo "check: crontab -l | grep crypto-intel    cancel: bash infrastructure/scripts/schedule-research.sh --cancel"

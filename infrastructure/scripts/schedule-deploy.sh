#!/usr/bin/env bash
# One-time setup on the production machine (docs/DEPLOYMENT.md, "Deploy terjadwal"), run right after
# `git pull --ff-only`. It records the commit the running stack was built from, adds new secret keys to
# .env, checks that a deploy can run, and lets cron run deploy.sh once at the given WIB time. Running
# containers are not touched now.
#
#   bash infrastructure/scripts/schedule-deploy.sh                      # 2026-12-12 03:30 WIB
#   bash infrastructure/scripts/schedule-deploy.sh "2026-12-12 07:30"   # another time (WIB)
#   bash infrastructure/scripts/schedule-deploy.sh --rollback 67df851   # name the running commit yourself
#   bash infrastructure/scripts/schedule-deploy.sh --cancel
set -euo pipefail
cd "$(dirname "$0")/../.." || exit 1
REPO=$(pwd)
MARKER="# crypto-intel one-time deploy"
STATE=logs/running-commit
DEFAULT_WHEN="2026-12-12 03:30"

fail() {
  echo "schedule-deploy: $*" >&2
  exit 1
}

if [ "$(id -u)" = 0 ] && [ "$(stat -c %u .)" != 0 ]; then
  fail "run this as $(stat -c %U .), the owner of $REPO, without sudo (the deploy runs from that user's cron)"
fi
command -v crontab >/dev/null 2>&1 || fail "cron is not installed (sudo apt install cron)"

when=""
rollback=""
while [ $# -gt 0 ]; do
  case "$1" in
    --cancel)
      { crontab -l 2>/dev/null | grep -vF "$MARKER" || true; } | crontab -
      echo "scheduled deploy cancelled; the checked-out code stays as it is"
      exit 0
      ;;
    --rollback)
      [ $# -ge 2 ] || fail "--rollback needs a commit"
      rollback=$2
      shift 2
      ;;
    -*) fail "unknown option: $1" ;;
    *)
      when=$1
      shift
      ;;
  esac
done
when=${when:-$DEFAULT_WHEN}

target=$(date -d "$when +0700" +%s 2>/dev/null) || fail "invalid time: $when (format: YYYY-MM-DD HH:MM, WIB)"
[ "$target" -gt $(($(date +%s) + 120)) ] || fail "$when WIB is not at least 2 minutes in the future"
docker info >/dev/null 2>&1 || fail "no access to Docker for $(id -un)"
pgrep -x cron >/dev/null 2>&1 || pgrep -x crond >/dev/null 2>&1 \
  || fail "the cron service is not running (sudo systemctl enable --now cron)"

# The commit the running stack was built from (the rollback target): --rollback, an earlier record, or the
# commit that `git pull` just moved away from (ORIG_HEAD).
mkdir -p logs
head=$(git rev-parse HEAD)
if [ -n "$rollback" ]; then
  running=$(git rev-parse --verify -q "$rollback^{commit}") || fail "unknown commit: $rollback"
elif [ -s "$STATE" ]; then
  running=$(cat "$STATE")
elif orig=$(git rev-parse --verify -q ORIG_HEAD) && [ "$orig" != "$head" ]; then
  running=$orig
else
  running=$head
fi
git merge-base --is-ancestor "$running" HEAD 2>/dev/null \
  || fail "$running is not an earlier commit of this branch; name the running commit with --rollback <commit>"
printf '%s\n' "$running" >"$STATE"

python3 infrastructure/scripts/init_env.py --add-missing
bash infrastructure/scripts/deploy.sh --check

# cron reads the fields in the system time zone; deploy.sh removes the entry as soon as it starts.
fields=$(env -u TZ date -d "@$target" '+%M %H %d %m')
line="$fields * cd $(printf '%q' "$REPO") && /bin/bash infrastructure/scripts/deploy.sh --no-pull --once=$target >/dev/null 2>&1 $MARKER"
{
  crontab -l 2>/dev/null | grep -vF "$MARKER" || true
  echo "$line"
} | crontab -

echo
echo "deploy scheduled: $when WIB ($(env -u TZ date -d "@$target" '+%Y-%m-%d %H:%M %Z') on this machine)"
echo "  code to deploy:  $(git log -1 --format='%h %s' HEAD)"
echo "  running now:     $(git log -1 --format='%h %s' "$running")  (rollback target)"
[ "$running" != "$head" ] || echo "  note: both are the same commit; if the stack runs older code, rerun with --rollback <commit>"
echo "The machine must be on and awake then; a run that starts more than 6 hours late does not deploy."
echo "check: crontab -l | grep crypto-intel    cancel: bash infrastructure/scripts/schedule-deploy.sh --cancel"
echo "result: a Telegram message from the bot; log in logs/deploy-*.log"
echo
echo "Store BACKUP_ENCRYPTION_PASSPHRASE in your password manager now:"
echo "  grep '^BACKUP_ENCRYPTION_PASSPHRASE=' .env"

#!/usr/bin/env bash
# Deploy this repository's code to the Docker stack on this machine (docs/DEPLOYMENT.md, "Memperbarui ke
# versi baru").
#
#   bash infrastructure/scripts/deploy.sh            # fetch origin/master, then deploy
#   bash infrastructure/scripts/deploy.sh --no-pull  # deploy the code that is checked out now
#   bash infrastructure/scripts/deploy.sh --check    # only check that a deploy could run
#
# schedule-deploy.sh runs it once from cron with --no-pull --once=<scheduled time, epoch seconds>.
#
# Steps: checks; full dump of the running database into backups/predeploy (newest 3 kept); code update;
# new .env secrets; image build (the previous images stay tagged crypto-intel/*:rollback); compose up;
# wait until every service runs; backup smoke test; Telegram notice. When a step fails, the previous
# commit and images come back, unless the database schema changed already: old code must not run on a
# migrated schema, so the script then stops and reports (docs/DEPLOYMENT.md, "Bila deploy gagal").
#
# logs/running-commit holds the commit the running stack was built from.
set -uo pipefail
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"

MARKER="# crypto-intel one-time deploy"
IMAGES="crypto-intel/backend crypto-intel/backup"
STATE=logs/running-commit
KEEP_PREDEPLOY=3
HEALTHY_WITHIN_S=300
LATE_LIMIT_S=21600   # a scheduled run that starts more than 6 hours late (laptop asleep) does not deploy

pull=1
check_only=0
once_at=""
tagged=0
stack_changed=0
migrations=0
schema_before=""
old_sha=""
new_sha=""
REPO=""
LOG=""

log() { printf '%s deploy: %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }

short() { git rev-parse --short "$1" 2>/dev/null || printf '%s\n' "${1:0:7}"; }

notify() {  # best effort: queue a Telegram message through the stack's own CLI (old and new code have it)
  [ "$check_only" = 0 ] || return 0
  if ! docker image inspect crypto-intel/backend:local >/dev/null 2>&1; then
    log "no backend image yet: no Telegram notice"
    return 0
  fi
  docker compose run --rm --no-deps -T notifier python -m app.cli send-test-message --note "$1" \
    </dev/null >/dev/null 2>&1 || log "the Telegram notice could not be queued"
}

stop() {  # $1 reason; nothing has changed yet
  log "STOPPED: $1"
  notify "❌ Deploy dibatalkan: $1. Stack yang berjalan tidak diubah. Log: $REPO/$LOG"
  exit 1
}

db() {  # $1 SQL -> one value from the running database
  docker compose exec -T timescaledb psql -U postgres -d crypto_intel -X -q -t -A -c "$1" </dev/null
}

running_commit() {  # the commit the running stack was built from: logs/running-commit, else HEAD
  local sha
  sha=$(cat "$STATE" 2>/dev/null || true)
  if [ -n "$sha" ] && git merge-base --is-ancestor "$sha" HEAD 2>/dev/null; then
    git rev-parse "$sha"
  else
    git rev-parse HEAD
  fi
}

long_running() {  # services of the checked-out compose file that have a restart policy
  docker compose config --format json </dev/null | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
print(" ".join(sorted(name for name, spec in services.items() if spec.get("restart", "no") != "no")))'
}

wait_healthy() {  # every long-running service running, and healthy where it has a healthcheck
  local deadline services state svc pending
  services=$(long_running) || return 1
  deadline=$(($(date +%s) + HEALTHY_WITHIN_S))
  while :; do
    pending=""
    for svc in $services; do
      state=$(docker compose ps --format '{{.State}}/{{.Health}}' "$svc" 2>/dev/null </dev/null | head -n 1)
      case "$state" in
        running/healthy | running/) ;;
        *) pending="$pending $svc(${state:-missing})" ;;
      esac
    done
    [ -z "$pending" ] && return 0
    if [ "$(date +%s)" -ge "$deadline" ]; then
      log "not healthy after $HEALTHY_WITHIN_S seconds:$pending"
      return 1
    fi
    sleep 10
  done
}

schema_changed() {  # true when the deploy may have migrated the database
  [ "$migrations" -gt 0 ] || return 1
  [ -n "$schema_before" ] || return 0
  [ "$(db 'SELECT version_num FROM alembic_version' 2>/dev/null)" != "$schema_before" ]
}

rollback() {  # $1 reason; restores the previous commit and images, and the stack if it was changed
  log "FAILED: $1"
  if [ "$stack_changed" = 1 ] && schema_changed; then
    log "no automatic rollback: the database schema changed (before: ${schema_before:-unknown})"
    notify "❌ Deploy $(short "$new_sha") gagal: $1. Tidak di-rollback otomatis karena skema database sudah berubah; ikuti docs/DEPLOYMENT.md bagian \"Bila deploy gagal\". Log: $REPO/$LOG"
    exit 1
  fi
  log "rolling back to $(short "$old_sha")"
  if ! git reset -q --keep "$old_sha"; then
    log "git could not return to $old_sha; the stack is left as it is"
    notify "❌ Deploy $(short "$new_sha") gagal: $1; rollback otomatis tidak bisa (git). Periksa docker compose ps. Log: $REPO/$LOG"
    exit 1
  fi
  local image result
  if [ "$tagged" = 1 ]; then
    for image in $IMAGES; do
      if docker image inspect "$image:rollback" >/dev/null 2>&1; then
        docker tag "$image:rollback" "$image:local"
      fi
    done
  fi
  result="kembali ke versi $(short "$old_sha")"
  if [ "$stack_changed" = 1 ]; then
    if ! docker compose up -d --remove-orphans </dev/null || ! wait_healthy; then
      result="rollback ke $(short "$old_sha") juga belum sehat, periksa docker compose ps"
    fi
  else
    result="$result; stack yang berjalan tidak diubah"
  fi
  log "rollback finished: $result"
  notify "❌ Deploy $(short "$new_sha") gagal: $1; $result. Log: $REPO/$LOG"
  exit 1
}

main() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      --no-pull) pull=0 ;;
      --check) check_only=1 ;;
      --once=*) once_at=${arg#--once=} ;;
      *)
        echo "usage: $0 [--no-pull] [--check] [--once=EPOCH]" >&2
        return 2
        ;;
    esac
  done
  cd "$(dirname "$0")/../.." || return 1
  REPO=$(pwd)
  if [ "$(id -u)" = 0 ] && [ "$(stat -c %u .)" != 0 ]; then
    echo "run this as $(stat -c %U .), the owner of $REPO, not as root (git refuses, files would become root's)" >&2
    return 1
  fi
  mkdir -p logs || return 1

  if [ -n "$once_at" ]; then
    # One-time cron entry: remove it first so it never runs again (cron has no year field).
    { crontab -l 2>/dev/null | grep -vF "$MARKER" || true; } | crontab - 2>/dev/null || true
  fi
  if [ "$check_only" = 0 ]; then
    LOG="logs/deploy-$(date +%Y%m%dT%H%M%S).log"
    exec > >(tee -a "$LOG") 2>&1
  fi
  exec 9>logs/.deploy.lock
  flock -n 9 || { log "another deploy is running"; return 1; }

  if [ -n "$once_at" ]; then
    case "$once_at" in
      '' | *[!0-9]*) stop "invalid --once value: $once_at" ;;
    esac
    if [ $(($(date +%s) - once_at)) -gt "$LATE_LIMIT_S" ]; then
      stop "jadwal $(date -d "@$once_at" '+%Y-%m-%d %H:%M') terlewat lebih dari 6 jam (laptop mati atau tidur?); jalankan manual: bash infrastructure/scripts/deploy.sh --no-pull"
    fi
  fi

  log "checks"
  command -v git >/dev/null 2>&1 || stop "git not found"
  command -v docker >/dev/null 2>&1 || stop "docker not found"
  docker info >/dev/null 2>&1 || stop "no access to Docker for user $(id -un)"
  docker compose version >/dev/null 2>&1 || stop "Docker Compose v2 not found"
  command -v python3 >/dev/null 2>&1 || stop "python3 not found"
  [ -f .env ] || stop ".env not found in $REPO"
  local changed
  changed=$(git status --porcelain --untracked-files=no) || stop "git status failed"
  [ -z "$changed" ] || stop "tracked files have local changes ($(printf '%s' "$changed" | head -n 3 | tr '\n' ' ')); commit or stash them first"
  # Created by this user before Docker could create it as root (the backup service may write here too).
  (umask 077 && mkdir -p backups/predeploy) 2>/dev/null && [ -w backups/predeploy ] \
    || stop "backups/predeploy is not writable for $(id -un) (sudo chown $(id -un) backups backups/predeploy)"

  local db_running=0 db_bytes free_bytes running_services
  running_services=$(docker compose ps --status running --services 2>/dev/null </dev/null || true)
  if grep -qx timescaledb <<<"$running_services"; then
    db_running=1
    db_bytes=$(db "SELECT pg_database_size('crypto_intel')") || stop "the database size could not be read"
    free_bytes=$(($(df -Pk backups/predeploy | awk 'NR == 2 { print $4 }') * 1024))
    # A dump is smaller than the database; the margin is for the image build.
    [ "$free_bytes" -gt $((db_bytes + 2 * 1024 * 1024 * 1024)) ] \
      || stop "not enough free disk space: $(numfmt --to=iec "$free_bytes") free, database $(numfmt --to=iec "$db_bytes") + 2 GiB needed"
  fi
  if [ "$check_only" = 1 ]; then
    docker compose config -q </dev/null || stop "the compose configuration is invalid (keys missing in .env?)"
    log "check passed: $(git log -1 --format='%h %s') can be deployed"
    return 0
  fi

  log "1/6 full dump of the running database"
  if [ "$db_running" = 1 ]; then
    schema_before=$(db 'SELECT version_num FROM alembic_version' 2>/dev/null || true)
    local dump old
    dump="backups/predeploy/crypto_intel-predeploy-$(date +%Y%m%dT%H%M%S).dump"
    if (umask 077 && docker compose exec -T timescaledb pg_dump -U postgres -d crypto_intel --format=custom \
      </dev/null >"$dump.part") && [ -s "$dump.part" ]; then
      mv "$dump.part" "$dump"
      log "dump written: $dump ($(du -h "$dump" | cut -f 1)); schema version ${schema_before:-none}"
    else
      rm -f "$dump.part"
      stop "the pre-deploy dump failed"
    fi
    ls -1t backups/predeploy/*.dump 2>/dev/null | tail -n +$((KEEP_PREDEPLOY + 1)) | while read -r old; do
      rm -f "$old"
      log "removed old pre-deploy dump $old"
    done
  else
    log "the database is not running: no pre-deploy dump (first start)"
  fi

  old_sha=$(running_commit)
  if [ "$pull" = 1 ]; then
    log "2/6 update the code from origin/master"
    git fetch -q origin master || stop "git fetch failed"
    git merge -q --ff-only origin/master || stop "this branch has diverged from origin/master"
  else
    log "2/6 deploy the checked-out code"
  fi
  new_sha=$(git rev-parse HEAD)
  migrations=$(git diff --name-only "$old_sha" "$new_sha" -- backend/alembic/versions | wc -l)
  log "deploying $(git log -1 --format='%h %s' "$new_sha")"
  log "running stack: $(git log -1 --format='%h %s' "$old_sha"); changed migration files: $migrations"

  log "3/6 add new secret keys to .env"
  python3 infrastructure/scripts/init_env.py --add-missing || rollback "could not update .env"
  docker compose config -q </dev/null || rollback "the compose configuration is invalid"

  log "4/6 build images"
  local image
  for image in $IMAGES; do
    if docker image inspect "$image:local" >/dev/null 2>&1; then
      docker tag "$image:local" "$image:rollback"
    else
      docker image rm "$image:rollback" >/dev/null 2>&1 || true # never fall back to an older image
    fi
  done
  tagged=1
  docker compose build --quiet </dev/null || rollback "image build failed"

  log "5/6 start the stack"
  stack_changed=1
  docker compose up -d --remove-orphans </dev/null || rollback "docker compose up failed"
  wait_healthy || rollback "services did not become healthy within $HEALTHY_WITHIN_S seconds"
  [ "$(docker compose ps -a --format '{{.ExitCode}}' migrate </dev/null | head -n 1)" = 0 ] \
    || rollback "migrate failed"
  printf '%s\n' "$new_sha" >"$STATE"
  log "every service is running"

  log "6/6 backup smoke test"
  local smoke="lulus"
  bash infrastructure/scripts/backup-smoke.sh </dev/null || smoke="GAGAL, lihat log"
  docker compose run --rm --no-deps -T notifier python -m app.cli backup-status </dev/null || true
  log "deploy of $(short "$new_sha") finished; backup smoke test: $smoke"
  notify "✅ Deploy $(short "$new_sha") selesai: semua service jalan, uji backup $smoke. File salinan backup terenkripsi dari uji itu juga dikirim ke chat ini. Simpan BACKUP_ENCRYPTION_PASSPHRASE dari .env laptop di password manager bila belum."
  return 0
}

# Everything runs inside main, which bash reads completely before it starts: the deploy may replace this
# file on disk (git merge or a rollback) while it runs.
main "$@"; exit "$?"

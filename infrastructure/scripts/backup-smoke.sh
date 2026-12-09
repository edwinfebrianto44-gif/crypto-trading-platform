#!/usr/bin/env bash
# Smoke test of the backup chain against the running stack (docs/BACKUP.md): critical dump, restore test,
# encrypted copy, and a decryption check of that copy with the key from .env. Creates backup files and a
# scratch database that is dropped again; does not touch application data.
#
#   bash infrastructure/scripts/backup-smoke.sh
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1

failures=0
step() {
  local name="$1"
  shift
  echo "== $name"
  if "$@" </dev/null; then
    echo "   ok"
  else
    echo "   FAILED"
    failures=$((failures + 1))
  fi
}

step "critical dump" docker compose run --rm -T backup critical
step "restore test" docker compose run --rm -T backup restore-test
step "encrypted copy" docker compose run --rm -T backup offsite

decrypt_check() {
  local key
  key=$(grep -E '^BACKUP_ENCRYPTION_PASSPHRASE=' .env | head -n 1 | cut -d '=' -f 2-)
  [ -n "$key" ] || { echo "   BACKUP_ENCRYPTION_PASSPHRASE is empty in .env"; return 1; }
  # The key travels as an environment variable, never as a command-line argument.
  BACKUP_ENCRYPTION_PASSPHRASE="$key" docker run --rm -e BACKUP_ENCRYPTION_PASSPHRASE \
    -v "$PWD/backups/offsite:/offsite:ro" --entrypoint sh crypto-intel/backup:local -c '
      f=$(ls -1t /offsite/*.enc 2>/dev/null | head -n 1)
      [ -n "$f" ] || { echo "   no encrypted copy found"; exit 1; }
      openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
        -pass env:BACKUP_ENCRYPTION_PASSPHRASE -in "$f" -out /tmp/check.dump || exit 1
      echo "   $(basename "$f"): $(pg_restore --list /tmp/check.dump | grep -c " TABLE DATA ") tables"'
}
step "decrypt the newest copy" decrypt_check

echo "== recorded runs"
docker compose exec -T timescaledb psql -U postgres -d crypto_intel -X -q -c \
  "SELECT job, status, to_char(finished_at AT TIME ZONE 'Asia/Jakarta', 'DD Mon HH24:MI') AS finished_wib,
          left(details::text, 120) AS details
     FROM job_runs WHERE job LIKE 'backup%' OR job = 'restore_test'
    ORDER BY started_at DESC LIMIT 8" </dev/null

if [ "$failures" -gt 0 ]; then
  echo "backup smoke test: $failures step(s) FAILED"
  exit 1
fi
echo "backup smoke test: all steps passed"

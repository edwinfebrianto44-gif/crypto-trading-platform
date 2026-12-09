#!/bin/sh
# Database backups for crypto-intel (docs/BACKUP.md). Runs in the crypto-intel/backup image: the
# TimescaleDB image plus openssl, so pg_dump always matches the server version.
#
#   backup.sh loop          scheduler: critical dump daily, full dump + encrypted off-host copy on
#                           Sundays, restore test on the 1st of each month (times in WIB)
#   backup.sh critical      schema + data of every table that is not a hypertable (portfolio, Telegram,
#                           notifications, reference data, ...); small, taken daily
#   backup.sh full          the whole database, hypertables (candles, order books, ...) included
#   backup.sh premigrate    critical dump taken before every `alembic upgrade` (see compose.yaml)
#   backup.sh restore-test  restore the newest daily dump into a scratch database and compare it
#   backup.sh offsite       encrypt the newest daily dump; the notifier sends it to the private chat
#   backup.sh list          show the backup files
#
# Every run is recorded in job_runs (service 'backup'); the notifier alerts on failed runs and when no
# daily backup succeeded for too long. Dumps are written under a temporary name, checked with
# `pg_restore --list`, and only then renamed, so a half-written file never looks like a backup.
set -eu
umask 077

BACKUP_DIR="${BACKUP_DIR:-/backups}"
HOUR_WIB="${BACKUP_HOUR_WIB:-3}"
KEEP_DAILY="${BACKUP_KEEP_DAILY:-14}"
KEEP_WEEKLY="${BACKUP_KEEP_WEEKLY:-8}"
KEEP_OFFSITE="${BACKUP_KEEP_OFFSITE:-4}"
KEEP_PREMIGRATE_DAYS="${BACKUP_KEEP_PREMIGRATE_DAYS:-30}"
PBKDF2_ITER=600000
RETRY_AFTER_S=1800
MAX_TRIES=3
export PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-10}"
: "${PGHOST:?PGHOST must be set}" "${PGDATABASE:?PGDATABASE must be set}"
: "${PGUSER:?PGUSER must be set}" "${PGPASSWORD:?PGPASSWORD must be set}"

ERR_FILE=/tmp/backup-error.log
STATE_DIR="$BACKUP_DIR/.state"
RESULT_JSON=""

log() { printf '%s backup: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

now_wib() { echo $(( $(date -u +%s) + 25200 )); }   # WIB = UTC+7, no daylight saving
fmt_wib() { date -u -d "@$1" "+$2"; }               # format a WIB epoch from now_wib

q() {  # one SQL statement against $PGDATABASE; prints unaligned tuples only
  psql -X -q -t -A -v ON_ERROR_STOP=1 -c "$1"
}

json_text() {  # flatten and escape text for a JSON string value
  printf '%s' "$1" | tr '\n\r\t' '   ' | sed 's/\\/\\\\/g; s/"/\\"/g' | cut -c 1-500
}

# --------------------------------------------------------------------------- job_runs bookkeeping
has_job_runs() { [ "$(q "SELECT to_regclass('public.job_runs') IS NOT NULL" 2>/dev/null || true)" = "t" ]; }

job_start() {  # $1 job -> prints the job id (nothing before the first migration created job_runs)
  has_job_runs || return 0
  psql -X -q -t -A -v ON_ERROR_STOP=1 -v job="$1" <<'SQL' | head -n 1
INSERT INTO job_runs (service, job, status, details)
VALUES ('backup', :'job', 'running', '{}'::jsonb) RETURNING id;
SQL
}

job_finish() {  # $1 id, $2 succeeded|failed, $3 details JSON object
  [ -n "$1" ] || return 0
  psql -X -q -t -A -v ON_ERROR_STOP=1 -v id="$1" -v status="$2" -v details="$3" >/dev/null <<'SQL'
UPDATE job_runs SET status = :'status', finished_at = now(), details = :'details'::jsonb WHERE id = :'id';
SQL
}

run_job() {  # $1 job name, $2... command; records the run in job_runs and logs the outcome
  rj_job="$1"
  shift
  : > "$ERR_FILE"
  RESULT_JSON=""
  rj_started=$(date -u +%s)
  rj_id=$(job_start "$rj_job" 2>>"$ERR_FILE" || true)
  if "$@"; then
    rj_secs=$(( $(date -u +%s) - rj_started ))
    job_finish "$rj_id" succeeded "{\"seconds\": $rj_secs${RESULT_JSON:+, $RESULT_JSON}}" || true
    log "$rj_job succeeded in ${rj_secs}s${RESULT_JSON:+: $RESULT_JSON}"
    return 0
  fi
  rj_err=$(json_text "$(tail -n 5 "$ERR_FILE")")
  job_finish "$rj_id" failed "{\"error\": \"${rj_err:-unknown error}\"}" || true
  log "$rj_job FAILED: ${rj_err:-unknown error}"
  return 1
}

# --------------------------------------------------------------------------- dumps
newest() {  # $1 directory, $2 extension -> newest file or nothing
  ls -1t "$1"/*."$2" 2>/dev/null | head -n 1 || true
}

describe() {  # $1 finished dump file -> sets RESULT_JSON
  bytes=$(wc -c < "$1" | tr -d ' ')
  tables=$(pg_restore --list "$1" 2>/dev/null | grep -c ' TABLE DATA ' || true)
  RESULT_JSON="\"file\": \"$(basename "$1")\", \"bytes\": $bytes, \"sha256\": \"$(cut -d ' ' -f 1 "$1.sha256")\", \"tables\": ${tables:-0}"
}

publish() {  # $1 partial file, $2 final path: verify the archive, checksum it, rename it
  pg_restore --list "$1" > /dev/null 2>>"$ERR_FILE" || { rm -f "$1"; return 1; }
  mv "$1" "$2" || return 1
  # File name only, so `sha256sum -c` also works on the host from inside the backup folder.
  (cd "$(dirname "$2")" && sha256sum "$(basename "$2")") > "$2.sha256" || return 1
  describe "$2"
}

dump_critical() {  # $1 subdirectory (daily | premigrate)
  dir="$BACKUP_DIR/$1"
  mkdir -p "$dir" || return 1
  file="$dir/${PGDATABASE}-critical-$(fmt_wib "$(now_wib)" %Y%m%dT%H%M%S)WIB.dump"
  excludes=$(q "SELECT format('--exclude-table=%I.%I', hypertable_schema, hypertable_name)
                FROM timescaledb_information.hypertables ORDER BY 1" 2>>"$ERR_FILE") || return 1
  # One --exclude-table option per word: the unquoted expansion is intended.
  # shellcheck disable=SC2086
  pg_dump --format=custom --compress=6 --schema=public $excludes --file="$file.part" 2>>"$ERR_FILE" \
    || { rm -f "$file.part"; return 1; }
  publish "$file.part" "$file"
}

dump_full() {
  dir="$BACKUP_DIR/weekly"
  mkdir -p "$dir" || return 1
  file="$dir/${PGDATABASE}-full-$(fmt_wib "$(now_wib)" %Y%m%dT%H%M%S)WIB.dump"
  pg_dump --format=custom --compress=6 --file="$file.part" 2>>"$ERR_FILE" || { rm -f "$file.part"; return 1; }
  publish "$file.part" "$file"
}

prune_count() {  # $1 directory, $2 number to keep, $3 extension
  ls -1t "$1"/*."$3" 2>/dev/null | tail -n +"$(( $2 + 1 ))" | while read -r old; do
    rm -f "$old" "$old.sha256"
    log "removed old backup $(basename "$old")"
  done
}

prune_age() {  # $1 directory, $2 days
  find "$1" -name '*.dump' -mtime +"$2" 2>/dev/null | while read -r old; do
    rm -f "$old" "$old.sha256"
    log "removed old backup $(basename "$old")"
  done
}

# --------------------------------------------------------------------------- restore test
# Restores the newest daily dump into a scratch database, then compares it with the live database.
# Reference tables (changed only by migrations or rare watchlist edits) must match exactly: row count
# and content checksum. Other tables keep receiving rows after the dump, so a restored table may hold
# fewer rows than the live one, never more.
EXACT_TABLES=" assets markets watchlist alembic_version "

as_superuser() {  # run psql as the superuser against the maintenance database
  PGUSER="${BACKUP_SUPERUSER:?BACKUP_SUPERUSER must be set}" \
  PGPASSWORD="${BACKUP_SUPERUSER_PASSWORD:?BACKUP_SUPERUSER_PASSWORD must be set}" \
  PGOPTIONS="-c client_min_messages=warning" \
  PGDATABASE=postgres psql -X -q -t -A -v ON_ERROR_STOP=1 "$@"
}

do_restore_test() {
  src=$(newest "$BACKUP_DIR/daily" dump)
  [ -n "$src" ] || { echo "no daily backup to test" >> "$ERR_FILE"; return 1; }
  scratch="${PGDATABASE}_restore_test"
  as_superuser -c "DROP DATABASE IF EXISTS $scratch" 2>>"$ERR_FILE" || return 1
  as_superuser -c "CREATE DATABASE $scratch OWNER $PGUSER" 2>>"$ERR_FILE" || return 1
  # A new database already has the public schema; skip the dump's CREATE/COMMENT for it.
  toc=/tmp/restore-test.toc
  pg_restore --list "$src" \
    | awk '!(($4 == "SCHEMA" && $6 == "public") || ($4 == "COMMENT" && $6 == "SCHEMA" && $7 == "public"))' \
    > "$toc" || return 1
  if ! pg_restore --no-owner --no-privileges --exit-on-error --use-list="$toc" --dbname="$scratch" "$src" \
       2>>"$ERR_FILE"; then
    as_superuser -c "DROP DATABASE IF EXISTS $scratch" 2>/dev/null || true
    return 1
  fi
  checked=0
  mismatches=""
  for table in $(pg_restore --list "$src" | awk '$4 == "TABLE" && $5 == "DATA" { print $6 "." $7 }'); do
    live=$(q "SELECT count(*) FROM $table" 2>>"$ERR_FILE") || return 1
    restored=$(PGDATABASE="$scratch" q "SELECT count(*) FROM $table" 2>>"$ERR_FILE") || return 1
    name=${table#public.}
    case "$EXACT_TABLES" in
      *" $name "*)
        digest="SELECT md5(coalesce(string_agg(r::text, '|' ORDER BY r::text), '')) FROM $table r"
        if [ "$live" != "$restored" ] || [ "$(q "$digest")" != "$(PGDATABASE="$scratch" q "$digest")" ]; then
          mismatches="$mismatches $name(live=$live,restored=$restored)"
        fi
        ;;
      *)
        [ "$restored" -le "$live" ] || mismatches="$mismatches $name(live=$live,restored=$restored)"
        ;;
    esac
    checked=$(( checked + 1 ))
  done
  as_superuser -c "DROP DATABASE IF EXISTS $scratch" 2>>"$ERR_FILE" || true
  if [ -n "$mismatches" ]; then
    echo "restored data does not match:$mismatches" >> "$ERR_FILE"
    return 1
  fi
  RESULT_JSON="\"file\": \"$(basename "$src")\", \"tables_checked\": $checked"
}

# --------------------------------------------------------------------------- encrypted off-host copy
# AES-256-CBC with a PBKDF2-derived key (openssl enc). Decrypt with:
#   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -in FILE.enc -out FILE
offsite_copy() {
  [ -n "${BACKUP_ENCRYPTION_PASSPHRASE:-}" ] || {
    echo "BACKUP_ENCRYPTION_PASSPHRASE is not set in .env" >> "$ERR_FILE"; return 1; }
  src=$(newest "$BACKUP_DIR/daily" dump)
  [ -n "$src" ] || { echo "no daily backup to copy" >> "$ERR_FILE"; return 1; }
  dir="$BACKUP_DIR/offsite"
  mkdir -p "$dir" 2>>"$ERR_FILE" || return 1
  # Readable by the notifier container. Some host filesystems (WSL drives) do not allow chmod; their
  # files are readable anyway, so a refused chmod is not an error.
  chmod 0755 "$dir" 2>/dev/null || true
  out="$dir/$(basename "$src").enc"
  openssl enc -aes-256-cbc -pbkdf2 -iter "$PBKDF2_ITER" -md sha256 -salt \
    -pass env:BACKUP_ENCRYPTION_PASSPHRASE -in "$src" -out "$out.part" 2>>"$ERR_FILE" || return 1
  # Publish the copy only after it decrypts back to a readable archive.
  check=/tmp/offsite-check.dump
  if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter "$PBKDF2_ITER" -md sha256 \
        -pass env:BACKUP_ENCRYPTION_PASSPHRASE -in "$out.part" -out "$check" 2>>"$ERR_FILE" \
     || ! pg_restore --list "$check" > /dev/null 2>>"$ERR_FILE"; then
    rm -f "$check" "$out.part"
    return 1
  fi
  rm -f "$check"
  # Encrypted, so it may be readable by the notifier container that sends it.
  chmod 0644 "$out.part" 2>/dev/null || true
  mv "$out.part" "$out" 2>>"$ERR_FILE" || return 1
  prune_count "$dir" "$KEEP_OFFSITE" enc
  RESULT_JSON="\"file\": \"$(basename "$out")\", \"bytes\": $(wc -c < "$out" | tr -d ' ')"
}

# --------------------------------------------------------------------------- scheduler
# State per job in $STATE_DIR/<job>: "<period> <tries|done> <epoch of last try>". A failed run is retried
# after RETRY_AFTER_S, at most MAX_TRIES times per period; the notifier alerts on every failure.
read_state() {  # $1 job -> st_period, st_tries, st_last (empty state when the file does not exist yet)
  st_period=""
  st_tries=0
  st_last=0
  if [ -f "$STATE_DIR/$1" ]; then
    read -r st_period st_tries st_last < "$STATE_DIR/$1" || true
  fi
}

should_run() {  # $1 job, $2 period
  read_state "$1"
  [ "$st_period" = "$2" ] || return 0
  [ "$st_tries" != "done" ] || return 1
  [ "${st_tries:-0}" -lt "$MAX_TRIES" ] || return 1
  [ $(( $(date -u +%s) - ${st_last:-0} )) -ge "$RETRY_AFTER_S" ]
}

record_try() {  # $1 job, $2 period, $3 0 (success) or 1 (failure)
  read_state "$1"
  if [ "$3" = 0 ]; then
    st_tries="done"
  elif [ "$st_period" = "$2" ] && [ "$st_tries" != "done" ]; then
    st_tries=$(( ${st_tries:-0} + 1 ))
  else
    st_tries=1
  fi
  printf '%s %s %s\n' "$2" "$st_tries" "$(date -u +%s)" > "$STATE_DIR/$1"
}

scheduled() {  # $1 job, $2 period, $3... command
  sc_job="$1"
  sc_period="$2"
  shift 2
  should_run "$sc_job" "$sc_period" || return 0
  if run_job "$sc_job" "$@"; then
    record_try "$sc_job" "$sc_period" 0
  else
    record_try "$sc_job" "$sc_period" 1
  fi
}

daily_critical() { dump_critical daily && prune_count "$BACKUP_DIR/daily" "$KEEP_DAILY" dump; }
weekly_full() { dump_full && prune_count "$BACKUP_DIR/weekly" "$KEEP_WEEKLY" dump; }

loop() {
  mkdir -p "$STATE_DIR"
  trap 'log "stopping"; exit 0' INT TERM
  log "scheduler started (WIB): critical daily from ${HOUR_WIB}:00, full dump and off-host copy on" \
      "Sundays from ${HOUR_WIB}:30, restore test on day 1 from $(( (HOUR_WIB + 1) % 24 )):00"
  while :; do
    now=$(now_wib)
    minute=$(( (now % 86400) / 60 ))
    weekday=$(( (now / 86400 + 4) % 7 ))   # 1970-01-01 was a Thursday; 0 = Sunday
    day=$(fmt_wib "$now" %Y%m%d)
    if [ "$minute" -ge $(( HOUR_WIB * 60 )) ]; then
      scheduled backup_critical "$day" daily_critical
    fi
    if [ "$weekday" -eq 0 ] && [ "$minute" -ge $(( HOUR_WIB * 60 + 30 )) ]; then
      scheduled backup_full "$day" weekly_full
      scheduled backup_offsite "$day" offsite_copy
    fi
    if [ "$(fmt_wib "$now" %d)" = "01" ] && [ "$minute" -ge $(( ((HOUR_WIB + 1) % 24) * 60 )) ]; then
      scheduled restore_test "$(fmt_wib "$now" %Y%m)" do_restore_test
    fi
    sleep 60 &
    wait $! || true
  done
}

list_backups() {
  for sub in daily weekly premigrate offsite; do
    echo "== $sub"
    ls -lh "$BACKUP_DIR/$sub" 2>/dev/null || echo "(empty)"
  done
}

mkdir -p "$BACKUP_DIR"
case "${1:-loop}" in
  loop) loop ;;
  critical) run_job backup_critical daily_critical ;;
  full) run_job backup_full weekly_full ;;
  premigrate)
    if [ "${BACKUP_PREMIGRATE_SKIP:-0}" = 1 ]; then
      log "pre-migration backup skipped (BACKUP_PREMIGRATE_SKIP=1)"
      exit 0
    fi
    run_job backup_premigrate dump_critical premigrate && prune_age "$BACKUP_DIR/premigrate" "$KEEP_PREMIGRATE_DAYS"
    ;;
  restore-test) run_job restore_test do_restore_test ;;
  offsite) run_job backup_offsite offsite_copy ;;
  list) list_backups ;;
  *)
    echo "usage: backup.sh loop|critical|full|premigrate|restore-test|offsite|list" >&2
    exit 2
    ;;
esac

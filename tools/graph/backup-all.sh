#!/usr/bin/env bash
# Backup every persistent store to the backup root: hourly (10) and daily (7).
#
# Data-root contract (auto-iwct5 — the 2026-09-06 silent-no-op incident):
# every path resolves through tools/data_paths.py's STORE_MANIFEST via the
# backup_stores.py helper, honoring the store's own env var, then
# AUTONOMY_DATA_ROOT, then (legacy fallback only) this checkout's data/.
# This script must never re-derive a store path from its own location.
#
# The backup root (AUTONOMY_BACKUP_ROOT, default <data root>/backups) must
# ALREADY EXIST — on the host it is a symlink onto the NAS mount, and a
# missing mount must fail loudly, never silently write to local disk.
#
# Crontab (host: /opt/autonomy/data/backups -> /mnt/datapool/autonomy/backups):
#   AUTONOMY_DATA_ROOT=/opt/autonomy/data
#   0 * * * * "$AUTONOMY_ROOT/tools/graph/backup-all.sh" hourly
#   0 3 * * * "$AUTONOMY_ROOT/tools/graph/backup-all.sh" daily
#
# Beads (dolt) connections resolve like the DAO: DOLT_SQL_HOST/PORT/USER/
# PASSWORD env, else each beads dir's config.yaml/credentials.env, else
# 127.0.0.1:3306 root. Every provisioned database is dumped.
#
# Exit: 0 = complete incl. offsite; 1 = capture failed (NO offsite push,
# no prune, dir renamed *-FAILED); 2 = capture complete but offsite failed;
# 3 = capture complete, offsite done but without some files it couldn't read.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${AUTONOMY_ROOT:-$(cd "${SCRIPT_DIR}/../.." && pwd)}"
SQLITE3="$(command -v sqlite3)" || { echo "FATAL: sqlite3 not found" >&2; exit 1; }
PYTHON="${ROOT}/.venv/bin/python3"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)" || { echo "FATAL: python3 not found" >&2; exit 1; }
STORES_HELPER="${SCRIPT_DIR}/backup_stores.py"

DATA_ROOT="${AUTONOMY_DATA_ROOT:-${ROOT}/data}"
BACKUP_ROOT="${AUTONOMY_BACKUP_ROOT:-${DATA_ROOT}/backups}"

TIER="${1:-hourly}"
case "$TIER" in
    hourly) KEEP=10 ;;
    daily)  KEEP=7 ;;
    *)      echo "Usage: $0 {hourly|daily}" >&2; exit 1 ;;
esac

# ── Destination guard: never create the backup root ───────────────────
if [[ ! -d "$BACKUP_ROOT" ]]; then
    echo "FATAL: backup root ${BACKUP_ROOT} does not exist (NAS mount down or" \
         "symlink dangling?) — refusing to create it or write elsewhere" >&2
    exit 1
fi

# ── Whole-run serialization ───────────────────────────────────────────
# The hourly and daily crons fire in the SAME minute at the daily hour,
# racing two restic pushes on one locking repo (surfaced 2026-09-06:
# offsite verdicts stuck at "unknown" from a wedged push). One run at a
# time, machine-wide: the second waits its turn rather than fighting.
LOCK_FILE="${DATA_ROOT}/backup-reports/.backup-all.lock"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -w 3300 9; then
    echo "FATAL: another backup run held the lock for 55 minutes —" \
         "refusing to stack a third; investigate the wedged run" >&2
    exit 1
fi

STAMP=$(date +%Y%m%d-%H%M%S)
DEST="${BACKUP_ROOT}/${TIER}/${STAMP}"
umask 077   # key material lands in here; nothing needs to be group-readable
mkdir -p "$DEST"

FAILURES=0
STORE_COUNT=0
BEADS_COUNT=0
STARTED_AT="$(date -Iseconds)"
START_EPOCH="$(date +%s)"
ROWS_TSV="$(mktemp)"
FAILS_TXT="$(mktemp)"
trap 'rm -f "$ROWS_TSV" "$FAILS_TXT"' EXIT

# One row per store outcome — the run-report.json (auto-yj2wa) is
# assembled from the SAME accounting the log lines come from, never
# re-derived.
row() {  # $1 name  $2 action  $3 status  $4 bytes  $5 reason
    printf 'store\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5" >> "$ROWS_TSV"
}

fail() {
    echo "  $*" >&2
    echo "$*" | sed 's/^ *//' >> "$FAILS_TXT"
    FAILURES=$((FAILURES + 1))
}

# The tier-level report copy lives on the DATA VOLUME, not the backup
# root: the /app/data volume is the one filesystem host and node share.
REPORT_DIR="${DATA_ROOT}/backup-reports"

# The run records its own result: the tier report becomes its backup.run
# Setting the moment it is written. A failure to record never fails the
# backup itself.
record_run() {
    ( cd "$ROOT" && AUTONOMY_DATA_ROOT="$DATA_ROOT" \
        "$PYTHON" -m tools.dashboard.plugins.backup.record "$TIER" >/dev/null ) \
        || echo "$(date -Iseconds) WARN: ${TIER} run not recorded in backup.run" >&2
}

write_report() {  # $1 verdict  $2 exit_code  $3 offsite  $4 dir
    mkdir -p "$REPORT_DIR"
    REPORT_TIER="$TIER" REPORT_STAMP="$STAMP" REPORT_VERDICT="$1" \
    REPORT_STARTED_AT="$STARTED_AT" REPORT_FINISHED_AT="$(date -Iseconds)" \
    REPORT_DURATION="$(( $(date +%s) - START_EPOCH ))" \
    REPORT_ORIGIN="${AUTONOMY_BACKUP_ORIGIN:-host}" \
    REPORT_DATA_ROOT="$DATA_ROOT" REPORT_BACKUP_ROOT="$BACKUP_ROOT" \
    REPORT_STORES="$STORE_COUNT" REPORT_BEADS="$BEADS_COUNT" \
    REPORT_OFFSITE="$3" REPORT_EXIT_CODE="$2" \
    REPORT_FAILURES_FILE="$FAILS_TXT" \
        "$PYTHON" "$STORES_HELPER" report < "$ROWS_TSV" \
        > "$4/run-report.json" \
        && cp "$4/run-report.json" "${REPORT_DIR}/${TIER}-latest.json" \
        && record_run
}

backup_sqlite() {
    # $1 = destination path relative to $DEST, $2 = source db path
    local rel="$1" dbpath="$2" size
    mkdir -p "$(dirname "${DEST}/${rel}")"
    if "$SQLITE3" "$dbpath" ".backup '${DEST}/${rel}'"; then
        # stat, not du: on the NFS backup root du reports allocated
        # blocks before the NAS flushes (everything looked like "512").
        size="$(stat -c %s "${DEST}/${rel}")"
        echo "  ${rel}: ${size} bytes"
        row "$rel" sqlite ok "$size" ""
        STORE_COUNT=$((STORE_COUNT + 1))
    else
        fail "${rel}: FAILED (sqlite .backup error from ${dbpath})"
        row "$rel" sqlite error 0 "sqlite .backup error from ${dbpath}"
    fi
}

backup_copy() {
    local rel="$1" src="$2" size
    mkdir -p "$(dirname "${DEST}/${rel}")"
    if cp -a "$src" "${DEST}/${rel}"; then
        # Sized at the SOURCE (local disk): accurate, and no NFS stat.
        size="$(du -sb "$src" 2>/dev/null | cut -f1 || echo 0)"
        echo "  ${rel}: copied (${size} bytes)"
        row "$rel" copy ok "$size" ""
        STORE_COUNT=$((STORE_COUNT + 1))
    else
        fail "${rel}: FAILED (copy error from ${src})"
        row "$rel" copy error 0 "copy error from ${src}"
    fi
}

# ── Manifest stores ───────────────────────────────────────────────────
MANIFEST="$("$PYTHON" "$STORES_HELPER" stores)" || {
    echo "FATAL: could not enumerate the store manifest — refusing to guess" >&2
    exit 1
}
[[ -n "$MANIFEST" ]] || { echo "FATAL: empty store manifest" >&2; exit 1; }

echo "$(date -Iseconds) ${TIER} backup starting: data root ${DATA_ROOT} -> ${DEST}"

while IFS=$'\t' read -r key kind action required rel resolved; do
    if [[ "$action" == "exclude" ]]; then
        echo "  ${key}: excluded from backup by policy"
        row "$key" exclude excluded 0 ""
        continue
    fi
    if [[ ! -e "$resolved" ]]; then
        if [[ "$required" == "required" ]]; then
            fail "${key}: MISSING required store (${resolved})"
            row "$key" "$action" missing 0 "not found at ${resolved}"
        else
            echo "  ${key}: absent (optional)"
            row "$key" "$action" absent-optional 0 ""
        fi
        continue
    fi
    case "$action" in
        sqlite)
            backup_sqlite "$rel" "$resolved" ;;
        copy)
            backup_copy "$rel" "$resolved" ;;
        orgs-sqlite)
            shopt -s nullglob
            org_dbs=("$resolved"/*.db)
            shopt -u nullglob
            if [[ ${#org_dbs[@]} -eq 0 ]]; then
                fail "${key}: MISSING — ${resolved} contains no *.db"
                row "$key" "$action" missing 0 "${resolved} contains no *.db"
                continue
            fi
            for org_db in "${org_dbs[@]}"; do
                backup_sqlite "${rel}/$(basename "$org_db")" "$org_db"
            done ;;
        beads-config)
            # Tracker config files only — never Dolt data (dumped as SQL below).
            for cfg in "$resolved"/{credentials.env,config.yaml,metadata.json} \
                       "$resolved"/orgs/*/{credentials.env,config.yaml,metadata.json}; do
                [[ -f "$cfg" ]] || continue
                backup_copy "${rel}/${cfg#"$resolved"/}" "$cfg"
            done ;;
        verify)
            echo "  ${key}: present (content captured by offsite kind=data)"
            row "$key" verify ok 0 ""
            STORE_COUNT=$((STORE_COUNT + 1)) ;;
        *)
            fail "${key}: unknown backup action '${action}'"
            row "$key" "$action" error 0 "unknown backup action" ;;
    esac
done <<< "$MANIFEST"

# ── What people attached and uploaded: whole, but only once a day ─────
# The databases name these files and nothing else holds them locally. A file
# that can't be read, or is gone meanwhile, is counted and left out; anything
# else, such as a full disk, fails the run as for every other store.
backup_folder() {
    local name="$1" src="$2" said code=0 unread fault size
    said="$(mktemp)"
    LC_ALL=C cp -a "$src" "${DEST}/${name}" 2>"$said" || code=$?
    IFS=$'\t' read -r unread fault < <("$PYTHON" "$STORES_HELPER" copied "$code" < "$said")
    rm -f "$said"
    if [[ -z "$unread" || -n "$fault" || ! -d "${DEST}/${name}" ]]; then
        fail "${name}: FAILED (copy error from ${src}: ${fault:-nothing was copied})"
        row "$name" copy error 0 "copy error from ${src}: ${fault:-nothing was copied}"
        return
    fi
    size="$(du -sb "$src" 2>/dev/null | cut -f1 || echo 0)"
    if [[ "$unread" -gt 0 ]]; then
        echo "  ${name}: copied without ${unread} file(s) that could not be read"
        row "$name" copy incomplete "$size" "${unread} file(s) could not be read"
    else
        echo "  ${name}: copied (${size} bytes)"
        row "$name" copy ok "$size" ""
        STORE_COUNT=$((STORE_COUNT + 1))
    fi
}
if [[ "$TIER" == "daily" ]]; then
    while IFS=$'\t' read -r folder folder_path; do
        [[ -n "$folder" ]] || continue
        backup_folder "$folder" "$folder_path"
    done < <("$PYTHON" "$STORES_HELPER" daily-folders)
fi

# ── Off-manifest databases (drift defense — see backup_stores.py) ─────
while IFS= read -r extra_db; do
    [[ -n "$extra_db" ]] || continue
    echo "  note: ${extra_db} is not in STORE_MANIFEST — backing it up anyway"
    backup_sqlite "$(basename "$extra_db")" "$extra_db"
done < <("$PYTHON" "$STORES_HELPER" extra-dbs)

# ── Beads (dolt) — every provisioned database ─────────────────────────
BEADS_ROOT="${BEADS_DIR:-${DATA_ROOT}/.beads}"
if [[ -d "$BEADS_ROOT" ]]; then
    if command -v mysqldump >/dev/null 2>&1; then
        MYSQLDUMP=(mysqldump)
    elif command -v docker >/dev/null 2>&1; then
        MYSQLDUMP=(docker run --rm --network host -e MYSQL_PWD mysql:8 mysqldump)
    else
        MYSQLDUMP=()
        fail "beads: FAILED (no mysqldump and no docker available)"
    fi
    BEADS_ROWS="$(BEADS_DIR="$BEADS_ROOT" "$PYTHON" "$STORES_HELPER" beads --with-passwords)" || {
        BEADS_ROWS=""
        fail "beads: FAILED (could not enumerate dolt databases)"
    }
    if [[ ${#MYSQLDUMP[@]} -gt 0 && -n "$BEADS_ROWS" ]]; then
        mkdir -p "${DEST}/beads"
        while IFS=$'\t' read -r db host port user password; do
            [[ -n "$db" ]] || continue
            # blocked_issues/ready_issues are views mysqldump cannot stat on
            # dolt (verified: exit 0 with them ignored, auto-iwct5).
            if MYSQL_PWD="$password" "${MYSQLDUMP[@]}" \
                --host="$host" --port="$port" --user="$user" \
                --no-tablespaces \
                --ignore-table="${db}.blocked_issues" \
                --ignore-table="${db}.ready_issues" \
                --databases "$db" \
                > "${DEST}/beads/${db}.sql" 2>"${DEST}/beads/${db}.err"; then
                rm -f "${DEST}/beads/${db}.err"
                DUMP_SIZE="$(stat -c %s "${DEST}/beads/${db}.sql")"
                echo "  beads/${db}.sql: ${DUMP_SIZE} bytes"
                row "beads/${db}.sql" dump ok "$DUMP_SIZE" ""
                BEADS_COUNT=$((BEADS_COUNT + 1))
            else
                DUMP_ERR="$(head -1 "${DEST}/beads/${db}.err" 2>/dev/null || echo mysqldump error)"
                fail "beads/${db}: FAILED (${DUMP_ERR})"
                row "beads/${db}.sql" dump error 0 "$DUMP_ERR"
                rm -f "${DEST}/beads/${db}.sql"
            fi
        done <<< "$BEADS_ROWS"
    fi
else
    echo "  beads: no ${BEADS_ROOT} — deployment has no beads tracker (skipped)"
fi

# ── Verdict ───────────────────────────────────────────────────────────
if [[ $FAILURES -gt 0 ]]; then
    echo "$(date -Iseconds) ${TIER} backup FAILED: ${FAILURES} store(s) missing or errored — NO offsite push" >&2
    # Failed runs report too (the reconciler must see the failure, not
    # infer it from silence); the report travels with the -FAILED dir
    # and the data-volume tier report points at it.
    write_report failed 1 unknown "$DEST" || true
    mv "$DEST" "${DEST}-FAILED" 2>/dev/null || true
    exit 1
fi

{
    echo "completed_at=$(date -Iseconds)"
    echo "tier=${TIER}"
    echo "data_root=${DATA_ROOT}"
    echo "stores=${STORE_COUNT}"
    echo "beads_databases=${BEADS_COUNT}"
} > "${DEST}/.backup-complete"

write_report complete 0 unknown "$DEST" || {
    echo "$(date -Iseconds) WARN: run-report.json emission failed" >&2
}

# ── Prune old backups (successful runs only) ──────────────────────────
TIER_DIR="${BACKUP_ROOT}/${TIER}"
ls -1dt "${TIER_DIR}"/*/ 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -rf

echo "$(date -Iseconds) ${TIER} backup complete: ${DEST} (${STORE_COUNT} stores, ${BEADS_COUNT} beads dbs)"

# ── Offsite push (architecture note graph://34507c98-af7) ─────────────
# Refuses any tier dir without the .backup-complete marker, so a failed
# capture can never be pushed even when invoked standalone. The report's
# offsite verdict is stamped from the outcome: complete, incomplete (some
# files could not be read), skipped (not configured), or failed.
OFFSITE_LOG="$(mktemp)"
"${SCRIPT_DIR}/backup-offsite.sh" "$TIER" 2>&1 | tee "$OFFSITE_LOG"
OFFSITE_CODE="${PIPESTATUS[0]}"
if [[ "$OFFSITE_CODE" -eq 0 || "$OFFSITE_CODE" -eq 3 ]]; then
    SKIP_REASON=""
    UNREAD=""
    if [[ "$OFFSITE_CODE" -eq 3 ]]; then
        OFFSITE_VERDICT=incomplete
        UNREAD="$(sed -n 's/^offsite: not copied: //p' "$OFFSITE_LOG" | tail -1)"
    elif grep -q "^offsite: skipping" "$OFFSITE_LOG"; then
        OFFSITE_VERDICT=skipped
        SKIP_REASON="$(sed -n 's/.*skipping (reason=\([a-z-]*\)).*/\1/p' "$OFFSITE_LOG" | head -1)"
    else OFFSITE_VERDICT=complete; fi
    REPO_BYTES="$(sed -n 's/^offsite: repository raw size \([0-9]*\) bytes$/\1/p' "$OFFSITE_LOG" | tail -1)"
    rm -f "$OFFSITE_LOG"
    "$PYTHON" "$STORES_HELPER" report-offsite "$OFFSITE_VERDICT" "$OFFSITE_CODE" \
        ${REPO_BYTES:+--repo-bytes=$REPO_BYTES} \
        ${UNREAD:+"--unread=$UNREAD"} \
        ${SKIP_REASON:+--skip-reason=$SKIP_REASON} \
        "${DEST}/run-report.json" \
        "${REPORT_DIR}/${TIER}-latest.json" && record_run
    if [[ "$OFFSITE_CODE" -eq 3 ]]; then
        echo "$(date -Iseconds) WARN: ${TIER} offsite copy incomplete: some files could not be read" >&2
        exit 3
    fi
else
    rm -f "$OFFSITE_LOG"
    "$PYTHON" "$STORES_HELPER" report-offsite failed 2 \
        "${DEST}/run-report.json" \
        "${REPORT_DIR}/${TIER}-latest.json" && record_run
    echo "$(date -Iseconds) WARN: ${TIER} offsite push failed (local backup is intact)" >&2
    exit 2
fi

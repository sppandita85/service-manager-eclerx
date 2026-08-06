#!/usr/bin/env bash
#
# Database backup and restore for the CD pipeline.
#
# Both run INSIDE the Postgres container. The host's pg_dump is 14.x while the
# server is 16.x, and pg_dump refuses to dump a server newer than itself:
#
#   pg_dump: error: server version: 16.14; pg_dump version: 14.19
#   pg_dump: error: aborting because of server version mismatch
#
# The container carries matching PG16 binaries, so `docker exec` is the only way
# this works on this machine. Do not "simplify" it to a host-side pg_dump.
#
# Usage:
#   scripts/backup.sh create              -> prints the path of the new dump
#   scripts/backup.sh restore <dumpfile>
#   scripts/backup.sh latest              -> prints the newest dump path
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$REPO_ROOT/backups}"

# shellcheck disable=SC1090
[[ -f "$REPO_ROOT/.env" ]] && set -a && source "$REPO_ROOT/.env" && set +a

DATABASE_URL="${DATABASE_URL:-postgresql://postgres:postgres@localhost:5432/service_manager_eclerx}"
POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-postgres}"

DB_NAME="${DATABASE_URL##*/}"
DB_NAME="${DB_NAME%%\?*}"
# postgresql://user:pass@host:port/db  ->  user
DB_USER="$(printf '%s' "$DATABASE_URL" | sed -E 's|^[a-z+]+://([^:]+):.*|\1|')"

log() { printf '[backup] %s\n' "$*" >&2; }

create() {
    mkdir -p "$BACKUP_DIR"
    local stamp dump
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    dump="$BACKUP_DIR/${DB_NAME}_${stamp}.dump"

    log "dumping $DB_NAME from container $POSTGRES_CONTAINER"
    # -Fc is the custom format, which pg_restore can apply selectively and which
    # compresses; plain SQL would need psql and could not use --clean cleanly.
    docker exec "$POSTGRES_CONTAINER" pg_dump -U "$DB_USER" -Fc "$DB_NAME" > "$dump"

    if [[ ! -s "$dump" ]]; then
        log "FATAL: dump is empty, refusing to continue"
        rm -f "$dump"
        exit 1
    fi

    log "wrote $dump ($(du -h "$dump" | cut -f1))"
    printf '%s\n' "$dump"
}

restore() {
    local dump="${1:?usage: backup.sh restore <dumpfile>}"
    [[ -s "$dump" ]] || { log "FATAL: $dump is missing or empty"; exit 1; }

    log "restoring $DB_NAME from $dump"
    # --clean --if-exists drops the existing objects first, so the restore is a
    # replacement rather than a merge onto a half-migrated schema.
    docker exec -i "$POSTGRES_CONTAINER" pg_restore \
        -U "$DB_USER" -d "$DB_NAME" --clean --if-exists --no-owner < "$dump"
    log "restore complete"
}

latest() {
    local newest
    newest="$(ls -1t "$BACKUP_DIR"/*.dump 2>/dev/null | head -n1 || true)"
    [[ -n "$newest" ]] || { log "no dumps found in $BACKUP_DIR"; exit 1; }
    printf '%s\n' "$newest"
}

case "${1:-}" in
    create)  create ;;
    restore) shift; restore "$@" ;;
    latest)  latest ;;
    *) echo "usage: $0 {create|restore <dumpfile>|latest}" >&2; exit 2 ;;
esac

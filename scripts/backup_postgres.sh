#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/micu_market}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"

cd "$ROOT_DIR"
source scripts/lib_security.sh

# systemd injects /etc/micu-market/backup.env before dropping privileges. Keep
# the local .env fallback only for explicit development use.
if [[ -z "${DB_NAME:-}" || -z "${DB_USER:-}" || -z "${DB_PASS:-}" ]]; then
  if [[ ! -r "$ENV_FILE" ]]; then
    echo "Database configuration is missing and $ENV_FILE is not readable." >&2
    exit 1
  fi
  check_env_file_permissions "$ENV_FILE"
  set -a
  source "$ENV_FILE"
  set +a
fi

: "${DB_NAME:?DB_NAME is required}"
: "${DB_USER:?DB_USER is required}"
: "${DB_PASS:?DB_PASS is required}"
: "${DB_HOST:?DB_HOST is required}"
: "${DB_PORT:=5432}"

mkdir -p "$BACKUP_DIR"
chmod 750 "$BACKUP_DIR"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$BACKUP_DIR/micu_market_${timestamp}.dump"

PGPASSWORD="$DB_PASS" pg_dump \
  --host "$DB_HOST" \
  --port "$DB_PORT" \
  --username "$DB_USER" \
  --format custom \
  --compress 9 \
  --no-owner \
  --no-privileges \
  --file "$out" \
  "$DB_NAME"

chmod 600 "$out"
find "$BACKUP_DIR" -type f -name 'micu_market_*.dump' -mtime +"$RETENTION_DAYS" -delete

# Backup offsite la Cloudflare R2 (obligatoriu când R2_ENABLED=1: dacă upload-ul
# eșuează, jobul iese cu eroare ca să fie vizibil/alertat).
if [[ "${R2_ENABLED:-0}" == "1" ]]; then
  "$ROOT_DIR/venv/bin/python" "$ROOT_DIR/scripts/r2_upload.py" "$out"
fi

echo "$out"

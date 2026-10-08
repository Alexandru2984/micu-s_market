#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 /path/to/micu_market_YYYYmmddTHHMMSSZ.dump" >&2
  exit 2
fi

DUMP_FILE="$1"

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this restore drill as root: sudo $0 $DUMP_FILE" >&2
  exit 1
fi

if [[ ! -f "$DUMP_FILE" || -L "$DUMP_FILE" ]]; then
  echo "Backup dump not found: $DUMP_FILE" >&2
  exit 1
fi

restore_db="micu_market_restore_$(date -u +%Y%m%d%H%M%S)"
case "$restore_db" in
  micu_market_restore_[0-9]*) ;;
  *) echo "Invalid restore database name." >&2; exit 1 ;;
esac

cleanup() {
  runuser -u postgres -- dropdb --if-exists "$restore_db" >/dev/null 2>&1 || true
}
trap cleanup EXIT

runuser -u postgres -- createdb --template=template0 "$restore_db"
cat "$DUMP_FILE" | runuser -u postgres -- pg_restore \
  --exit-on-error \
  --no-owner \
  --no-privileges \
  --dbname "$restore_db"

runuser -u postgres -- psql \
  --dbname "$restore_db" \
  --tuples-only \
  --command "SELECT COUNT(*) FROM django_migrations;" >/dev/null

echo "Backup restore verified in temporary database: $restore_db"

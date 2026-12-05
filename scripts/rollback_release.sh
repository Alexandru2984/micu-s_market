#!/usr/bin/env bash
set -Eeuo pipefail

SOURCE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$SOURCE_ROOT/scripts/lib_mfa_storage.sh"

TARGET_RELEASE="${1:-}"
DEPLOY_ROOT="${DEPLOY_ROOT:-/opt/micu-market}"
RELEASES="$DEPLOY_ROOT/releases"
CURRENT="$DEPLOY_ROOT/current"
SERVICE_NAME="${SERVICE_NAME:-micu-market.service}"
APP_HOST_NAME="${APP_HOST_NAME:-market.micutu.com}"
STAGED_LINK=""

cleanup() {
  if [[ -n "$STAGED_LINK" ]] && sudo test -L "$STAGED_LINK"; then
    sudo unlink "$STAGED_LINK"
  fi
}
trap cleanup EXIT

if [[ -z "$TARGET_RELEASE" ]]; then
  echo "Usage: ROLLBACK_CONFIRM=1 $0 <release-id>" >&2
  exit 2
fi
if [[ "${ROLLBACK_CONFIRM:-0}" != "1" ]]; then
  echo "Refusing rollback without ROLLBACK_CONFIRM=1." >&2
  exit 2
fi

target="$(sudo readlink -f "$RELEASES/$TARGET_RELEASE")"
case "$target" in
  "$RELEASES"/*) ;;
  *) echo "Target must be a release under $RELEASES." >&2; exit 2 ;;
esac
if ! sudo test -d "$target/venv" || ! sudo test -f "$target/manage.py"; then
  echo "Invalid release: $target" >&2
  exit 2
fi

previous="$(sudo readlink -f "$CURRENT")"
if ! mfa_storage_compatible "$previous" "$target"; then
  echo "Refusing rollback to an incompatible MFA storage version. Use an encryption-aware release and verify its keys." >&2
  exit 2
fi
STAGED_LINK="$DEPLOY_ROOT/.rollback-$(basename "$target")"
sudo ln -s "$target" "$STAGED_LINK"
sudo mv -Tf "$STAGED_LINK" "$CURRENT"
STAGED_LINK=""

if ! sudo systemctl restart "$SERVICE_NAME" || \
   ! curl -fsS -H "Host: $APP_HOST_NAME" -H 'X-Forwarded-Proto: https' \
      http://127.0.0.1:18082/healthz >/dev/null; then
  echo "Rollback target is unhealthy; restoring $previous." >&2
  STAGED_LINK="$DEPLOY_ROOT/.rollback-failed"
  sudo ln -s "$previous" "$STAGED_LINK"
  sudo mv -Tf "$STAGED_LINK" "$CURRENT"
  STAGED_LINK=""
  sudo systemctl restart "$SERVICE_NAME"
  exit 1
fi

SMOKE_HOST_HEADER="$APP_HOST_NAME" SMOKE_FORWARDED_PROTO=https \
  "$CURRENT/scripts/smoke_check.sh" http://127.0.0.1:18082
echo "Rolled back to $(basename "$target"). Database migrations were not reversed."

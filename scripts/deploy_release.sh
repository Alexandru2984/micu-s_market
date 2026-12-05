#!/usr/bin/env bash
# Build and atomically publish the committed tree as a root-owned release.
set -Eeuo pipefail

SOURCE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$SOURCE_ROOT/scripts/lib_mfa_storage.sh"
DEPLOY_ROOT="${DEPLOY_ROOT:-/opt/micu-market}"
RELEASES="$DEPLOY_ROOT/releases"
CURRENT="$DEPLOY_ROOT/current"
APP_CONFIG="${APP_CONFIG:-/etc/micu-market/app.env}"
MIGRATION_CONFIG="${MIGRATION_CONFIG:-/etc/micu-market/migrate.env}"
SERVICE_NAME="${SERVICE_NAME:-micu-market.service}"
APP_HOST_NAME="${APP_HOST_NAME:-market.micutu.com}"
RUN_MIGRATIONS="${RUN_MIGRATIONS:-1}"
RUN_PUBLIC_SMOKE="${RUN_PUBLIC_SMOKE:-0}"
DATABASE_NAME="${DATABASE_NAME:-micu_market}"
MIGRATION_ROLE="${MIGRATION_ROLE:-micu_market_migrate}"
RUNTIME_ROLE="${RUNTIME_ROLE:-micu_market_app}"
BACKUP_ROLE="${BACKUP_ROLE:-micu_market_backup}"
STAGED_LINK=""
PREVIOUS=""

cleanup() {
  if [[ -n "$STAGED_LINK" ]] && sudo test -L "$STAGED_LINK"; then
    sudo unlink "$STAGED_LINK"
  fi
}
trap cleanup EXIT

assert_root_config() {
  local path="$1"
  local metadata
  if ! sudo test -f "$path"; then
    echo "Missing production configuration: $path" >&2
    exit 1
  fi
  metadata="$(sudo stat -c '%U:%G %a' "$path")"
  if [[ "$metadata" != "root:root 600" ]]; then
    echo "$path must be root:root mode 600 (found $metadata)." >&2
    exit 1
  fi
}

run_django() {
  local config="$1"
  shift
  sudo bash -c '
    set -Eeuo pipefail
    config="$1"
    python="$2"
    manage="$3"
    shift 3
    set -a
    source "$config"
    set +a
    export DJANGO_SETTINGS_MODULE=Micu_market.settings_production
    export STATIC_ROOT="$(dirname "$manage")/staticfiles"
    export PYTHONDONTWRITEBYTECODE=1
    export PYTHONUNBUFFERED=1
    exec "$python" "$manage" "$@"
  ' _ "$config" "$release/venv/bin/python" "$release/manage.py" "$@"
}

cd "$SOURCE_ROOT"
assert_root_config "$APP_CONFIG"
assert_root_config "$MIGRATION_CONFIG"
id micumarket >/dev/null

if [[ -n "$(git status --porcelain --untracked-files=normal)" ]]; then
  echo "Local changes detected; deployment will use committed HEAD only:" >&2
  git status --short >&2
fi

release_sha="$(git rev-parse --verify 'HEAD^{commit}')"
release_id="$(git rev-parse --short=12 "$release_sha")-$(date -u +'%Y%m%dT%H%M%SZ')"
release="$RELEASES/$release_id"
deploy_user="$(id -un)"
deploy_group="$(id -gn)"

sudo install -d -o root -g root -m 0755 "$DEPLOY_ROOT" "$RELEASES"
sudo install -d -o "$deploy_user" -g "$deploy_group" -m 0750 "$release"
git archive "$release_sha" | tar -x -C "$release"

python3 -m venv "$release/venv"
"$release/venv/bin/python" -m pip install --disable-pip-version-check --no-input -r "$release/requirements.txt"
"$release/venv/bin/python" -m pip check
"$release/venv/bin/python" -m compileall -q "$release"

sudo chown -R root:root "$release"
sudo chmod -R a-w,go+rX "$release"

run_django "$APP_CONFIG" check --deploy --settings=Micu_market.settings_production
run_django "$APP_CONFIG" makemigrations --check --dry-run --settings=Micu_market.settings_production
if [[ "$RUN_MIGRATIONS" == "1" ]]; then
  run_django "$MIGRATION_CONFIG" migrate --noinput --settings=Micu_market.settings_production
fi
sudo -u postgres psql -X -v ON_ERROR_STOP=1 \
  --dbname "$DATABASE_NAME" \
  --variable="database_name=$DATABASE_NAME" \
  --variable="migration_role=$MIGRATION_ROLE" \
  --variable="runtime_role=$RUNTIME_ROLE" \
  --variable="backup_role=$BACKUP_ROLE" \
  --file "$release/deploy/postgres/runtime-privileges.sql"
run_django "$APP_CONFIG" collectstatic --noinput --clear --settings=Micu_market.settings_production
run_django "$APP_CONFIG" encrypt_mfa_secrets --check --settings=Micu_market.settings_production
run_django "$APP_CONFIG" doctor --settings=Micu_market.settings_production
sudo chown -R root:root "$release"
sudo chmod -R a-w,go+rX "$release"

if sudo test -L "$CURRENT"; then
  PREVIOUS="$(sudo readlink -f "$CURRENT")"
fi
STAGED_LINK="$DEPLOY_ROOT/.current-$release_id"
sudo ln -s "$release" "$STAGED_LINK"
sudo mv -Tf "$STAGED_LINK" "$CURRENT"
STAGED_LINK=""

healthy=0
if sudo systemctl restart "$SERVICE_NAME"; then
  for _ in $(seq 1 40); do
    status="$(curl -sS -o /dev/null -w '%{http_code}' \
      -H "Host: $APP_HOST_NAME" -H 'X-Forwarded-Proto: https' \
      http://127.0.0.1:18082/healthz || true)"
    if [[ "$status" == "200" ]]; then
      healthy=1
      break
    fi
    sleep 0.25
  done
fi

if [[ "$healthy" == "1" ]]; then
  SMOKE_HOST_HEADER="$APP_HOST_NAME" SMOKE_FORWARDED_PROTO=https \
    "$release/scripts/smoke_check.sh" http://127.0.0.1:18082 || healthy=0
fi
if [[ "$healthy" == "1" && "$RUN_PUBLIC_SMOKE" == "1" ]]; then
  "$release/scripts/smoke_check.sh" "https://$APP_HOST_NAME" || healthy=0
fi

if [[ "$healthy" != "1" ]]; then
  echo "Deployment failed; checking the previous release." >&2
  if [[ -n "$PREVIOUS" ]] && mfa_storage_compatible "$release" "$PREVIOUS"; then
    STAGED_LINK="$DEPLOY_ROOT/.rollback-$release_id"
    sudo ln -s "$PREVIOUS" "$STAGED_LINK"
    sudo mv -Tf "$STAGED_LINK" "$CURRENT"
    STAGED_LINK=""
    sudo systemctl restart "$SERVICE_NAME" || true
  else
    echo "No compatible previous MFA storage version; keeping the service stopped for operator recovery." >&2
    sudo systemctl stop "$SERVICE_NAME" || true
  fi
  sudo journalctl -u "$SERVICE_NAME" -n 50 --no-pager
  exit 1
fi

echo "Release $release_id deployed and healthy."

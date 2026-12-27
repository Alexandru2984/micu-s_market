# Operations runbook

## Healthcheck

The application exposes:

```text
GET /healthz
GET /pages/healthz
```

Expected healthy response:

```json
{"status": "ok", "database": "ok", "cache": "ok"}
```

Use this endpoint from uptime monitoring and internal deployment checks. It verifies that Django can reach PostgreSQL and the configured cache.

## PostgreSQL connection budget

Production uses a psycopg connection pool with persistent Django connections
disabled. Settings are per process:

| Variable | Default | Constraint |
| --- | --- | --- |
| `DB_POOL_MIN_SIZE` | 1 | At least zero, no greater than the maximum |
| `DB_POOL_MAX_SIZE` | 4 | Positive |
| `DB_POOL_MAX_WAITING` | 16 | Positive; zero/unbounded queues are rejected |
| `DB_POOL_TIMEOUT` | 10 seconds | Finite and positive |

Multiply the maximum by the Gunicorn worker count, then add separate allowances
for job, email, migration, backup and other application processes. With the
checked-in three-worker configuration, the web tier alone may use 12 connections.
Leave PostgreSQL capacity for administration and recovery. Confirm the actual
role/server limits before increasing any of these values.

View-level pool exhaustion returns 503 with `Retry-After: 10`; clients should back
off rather than retry in a tight loop. Alert on sustained capacity failures and
inspect connection usage, slow queries, worker count and job overlap. Do not mask
an underlying outage by increasing queue sizes. The anonymous 503 page does not
need another database connection to render.

After a release or worker reload, check `/healthz` and confirm there are no pool
errors or worker restart loops. Gunicorn's preload/fork hooks must remain enabled
so a child never inherits a live pool from the master process.

## Listing creation quota

`LISTING_CREATE_PER_HOUR` defaults to 10 public creations per account over a rolling
hour, shared by the website and both APIs. A rejected request returns 429. Values
at or below zero disable this shared allowance, while endpoint throttles remain.
Keep `listing.created` audit events for at least one hour: the ledger preserves the
allowance after deletion or moderation, and a missing creation record rolls back
the operation with a retryable 503. Administrative imports are outside this quota.

## PostgreSQL backup

Backups run as the dedicated service account and read only the split backup
configuration (database plus off-site storage credentials):

```bash
sudo install -d -o micumarket-backup -g micumarket-backup -m 700 /var/backups/micu_market
sudo systemctl start micu-market-backup.service
sudo systemctl status micu-market-backup.service --no-pager
```

Restore drill:

```bash
sudo /opt/micu-market/current/scripts/verify_postgres_backup.sh \
  /var/backups/micu_market/<backup>.dump
```

## Logs

Production settings log to stdout/stderr by default. Prefer `journalctl` for Gunicorn:

```bash
journalctl -u micu-market -f
journalctl -u micu-market --since "1 hour ago"
```

If file logging is enabled with `DJANGO_LOG_TO_FILE=True`, create the directory first and configure logrotate:

```bash
sudo install -d -o micumarket -g www-data -m 750 /var/log/micu_market
```

```text
/var/log/micu_market/*.log {
    daily
    rotate 14
    compress
    missingok
    notifempty
    copytruncate
}
```

## Deploy checklist

```bash
cd /home/micu/Micu_market
git pull --ff-only
scripts/preflight_release.sh
scripts/deploy_release.sh
```

Smoke checks only:

```bash
APP_BASE_URL=https://market.micutu.com scripts/smoke_check.sh
```

Smoke checks verify `/healthz`, the homepage, the public listings API, security headers, and that private chat media paths are not served directly.

Load test from a non-production shell:

```bash
BASE_URL=https://market.micutu.com SEARCH_TERM=telefon LISTING_SLUG=slug-real scripts/run_load_test.sh
```

Default thresholds fail the run if page p95 is above 800ms, API p95 is above 500ms, or the HTTP error rate reaches 1%.

The deploy always archives committed `HEAD`; local tracked or untracked changes
are reported and excluded. It builds a versioned virtualenv under
`/opt/micu-market/releases/`, runs production checks and migrations, publishes
the root-owned release with an atomic symlink, and restores the prior symlink if
the local health or smoke check fails and its MFA storage format is compatible.
If the prior format is incompatible, it stops the service for operator recovery.

External service checks for the active release:

```bash
sudo systemctl start micu-market-jobs.service
```

To verify SMTP delivery explicitly, pass a real inbox:

```bash
sudo systemctl start micu-market-notification-emails.service
```

Rollback to a previous immutable release:

```bash
sudo readlink -f /opt/micu-market/current
sudo find /opt/micu-market/releases -mindepth 1 -maxdepth 1 -type d -printf '%f\n'
ROLLBACK_CONFIRM=1 scripts/rollback_release.sh <release-id>
```

Rollback never reverses database migrations. Create and verify a backup first,
then select a release whose code is compatible with the current schema.

## systemd service

First-time runtime isolation:

```bash
sudo useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin micumarket
sudo useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin micumarket-backup
sudo install -d -o root -g root -m 755 /opt/micu-market/releases
sudo install -d -o root -g root -m 700 /etc/micu-market
sudo install -d -o micumarket -g www-data -m 750 /var/lib/micu-market/media
sudo install -d -o micumarket-backup -g micumarket-backup -m 700 /var/backups/micu_market
sudo install -o root -g root -m 600 app.env /etc/micu-market/app.env
sudo install -o root -g root -m 600 migrate.env /etc/micu-market/migrate.env
sudo install -o root -g root -m 600 backup.env /etc/micu-market/backup.env
sudo install -o root -g root -m 644 deploy/systemd/micu-market.service /etc/systemd/system/micu-market.service
sudo systemctl daemon-reload
sudo systemctl enable micu-market
scripts/deploy_release.sh
```

`app.env` contains only runtime Django, database, SMTP, and media credentials.
`migrate.env` has the migration database credential. `backup.env` contains only
the runtime database credential and R2 backup credential. All three must remain
`root:root 0600`; the checkout `.env` is never read in production. The service
cannot see `/home`, cannot read `/etc/micu-market`, sees `/opt/micu-market`
read-only, and may write only its media and optional log state.

The backup unit uses the separate `micumarket-backup` identity. The web process
therefore cannot read local dumps or inspect the backup process environment for
the off-site R2 credential.

## PostgreSQL privilege model

Production uses three login roles with unrelated generated passwords:

- `micu_market_migrate` owns the database, tables and sequences and appears
  only in root-owned `migrate.env`;
- `micu_market_app` owns nothing and receives table DML plus sequence usage;
- `micu_market_backup` owns nothing and receives read-only table/sequence
  access through `backup.env`.

All roles are non-superusers without `CREATEDB`, `CREATEROLE`, replication,
bypass-RLS or role memberships. Routine deploys apply migrations with the owner
role and then reapply `deploy/postgres/runtime-privileges.sql`, so new migration
objects cannot silently remain inaccessible or over-granted. Never put the
migration credential in `app.env` or `backup.env`.

Install scheduled operations:

```bash
sudo install -o root -g root -m 644 deploy/systemd/micu-market-backup.* /etc/systemd/system/
sudo install -o root -g root -m 644 deploy/systemd/micu-market-notification-emails.* /etc/systemd/system/
sudo install -o root -g root -m 644 deploy/systemd/micu-market-media-cleanup.* /etc/systemd/system/
sudo install -o root -g root -m 644 deploy/systemd/micu-market-jobs.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now micu-market-backup.timer
sudo systemctl enable --now micu-market-notification-emails.timer
sudo systemctl enable --now micu-market-media-cleanup.timer
sudo systemctl enable --now micu-market-jobs.timer
systemctl list-timers 'micu-market-*'
```

Mailcow outbound delivery check:

```bash
sudo cp /home/micu/Micu_market/deploy/systemd/mailcow-netfilter-egress-fix.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mailcow-netfilter-egress-fix.timer
sudo systemctl start mailcow-netfilter-egress-fix.service
sudo systemctl status mailcow-netfilter-egress-fix.service --no-pager
sudo docker exec mailcowdockerized-postfix-mailcow-1 postqueue -p
```

The service keeps the Mailcow `MAILCOW` iptables chain idempotently seeded with an `ESTABLISHED,RELATED` accept rule. Without it, outbound SMTP connections can send SYN packets but drop the returning SYN-ACK packets before they reach Postfix.

Install the delivery health check:

```bash
sudo cp /home/micu/Micu_market/deploy/systemd/mailcow-delivery-check.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mailcow-delivery-check.timer
sudo systemctl start mailcow-delivery-check.service
sudo systemctl status mailcow-delivery-check.service --no-pager
```

The delivery check fails when the Mailcow egress iptables rule is missing, the Postfix queue grows beyond `MAILCOW_QUEUE_MAX_MESSAGES` (default `20`), the deferred queue grows beyond `MAILCOW_DEFERRED_MAX_MESSAGES` (default `5`), or the Postfix container cannot receive a `220` SMTP banner from the configured probe host.

Queue and execute background work manually through the hardened unit:

```bash
sudo systemctl start micu-market-jobs.service
sudo journalctl -u micu-market-jobs.service -n 50 --no-pager
```

## Nginx vhost

Install or refresh the vhost after adjusting certificate paths in `deploy/nginx/micu-market.conf`:

```bash
sudo install -o root -g root -m 644 deploy/nginx/micu-market-security-headers.conf /etc/nginx/snippets/micu-market-security-headers.conf
sudo install -o root -g root -m 644 deploy/nginx/micu-market-rate-limit.conf /etc/nginx/conf.d/micu-market-rate-limit.conf
sudo install -o root -g root -m 644 deploy/nginx/micu-market.conf /etc/nginx/sites-available/market.micutu.com
sudo nginx -t && sudo systemctl reload nginx
```

The vhost depends on `$from_cloudflare_origin` from the shared
`/etc/nginx/conf.d/cloudflare-origin-guard.conf`; never duplicate or weaken that
map. It rejects direct-origin requests, proxies only to `127.0.0.1:18082`, and
uses the project rate-limit zones. Keep the market-specific security header
snippet in every location that defines its own `add_header`, because those
locations do not inherit the server-level headers.

## Email deliverability DNS

Current production DNS policy:

```text
_dmarc.micutu.com      TXT "v=DMARC1; p=none; rua=mailto:postmaster@micutu.com; ruf=mailto:postmaster@micutu.com; fo=1; adkim=s; aspf=s"
_mta-sts.micutu.com    TXT "v=STSv1; id=<yyyymmddhhmmss>"
_smtp._tls.micutu.com  TXT "v=TLSRPTv1; rua=mailto:postmaster@micutu.com"
mta-sts.micutu.com     A   <origin-ip>
```

MTA-STS policy is served from:

```text
https://mta-sts.micutu.com/.well-known/mta-sts.txt
```

Install or refresh the policy host:

```bash
sudo install -d -o root -g root -m 755 /var/www/mta-sts.micutu.com/.well-known
sudo cp /home/micu/Micu_market/deploy/mta-sts/mta-sts.txt /var/www/mta-sts.micutu.com/.well-known/mta-sts.txt
sudo cp /home/micu/Micu_market/deploy/nginx/mta-sts.micutu.com.conf /etc/nginx/sites-available/mta-sts.micutu.com
sudo ln -sfn /etc/nginx/sites-available/mta-sts.micutu.com /etc/nginx/sites-enabled/mta-sts.micutu.com
sudo nginx -t
sudo systemctl reload nginx
curl -fsS https://mta-sts.micutu.com/.well-known/mta-sts.txt
```

The initial MTA-STS policy is `mode: testing` with a one-day `max_age`. Move to `mode: enforce` and a longer `max_age` only after TLS-RPT reports show no inbound delivery failures.

## MFA encryption keys and conversion

`MFA_ENCRYPTION_KEYS` is required for every Django process. Provision 1–5
comma-separated Fernet keys in the protected application environment and in the
environment used by the migration/release commands. The first key encrypts; the
remaining keys only decrypt. Use a distinct key from `DJANGO_SECRET_KEY` and its
fallbacks. Never generate a new production key on every startup.

Generate a key in a trusted, private administrative environment:

```bash
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode("ascii"))'
```

Treat the output as a secret. Store it in root-owned mode-600 application/migration
configuration, with independent protected recovery custody. Do not put keys in
Git, a command-line argument, build output or the database backup environment.
Database dumps and their decryption keys must have separate access boundaries.

For initial conversion or a key change, use a planned maintenance window:

1. Prepare a reviewed, root-owned candidate release and its required configuration.
   Preserve a protected pre-conversion backup and verify recovery access to its
   keys. Stop the web service and relevant jobs/timers that can write MFA data;
   legacy workers cannot read newly encrypted records.
2. Run the following with the candidate virtualenv, production settings and the
   protected application environment. `MFA_RELEASE` must identify that reviewed
   candidate, not an arbitrary writable checkout. The default invocation is a
   dry run; `--apply` is the explicit transactional write.

```bash
"$MFA_RELEASE/venv/bin/python" "$MFA_RELEASE/manage.py" encrypt_mfa_secrets --settings=Micu_market.settings_production
"$MFA_RELEASE/venv/bin/python" "$MFA_RELEASE/manage.py" encrypt_mfa_secrets --apply --settings=Micu_market.settings_production
"$MFA_RELEASE/venv/bin/python" "$MFA_RELEASE/manage.py" encrypt_mfa_secrets --check --settings=Micu_market.settings_production
```

3. If validation fails, resolve key custody or record integrity before restarting;
   the failed command commits no row changes. Do not replace/erase MFA records as
   a workaround. Keep the key ring fixed during conversion.
4. Publish/start the encryption-aware release through the normal release process.
   Both that script and Compose enforce `--check`. Test a staff login and recovery
   flow, then resume jobs/timers and exercise alert delivery. Primary-factor
   rewrites require staff to confirm MFA again. Reload unfinished setup pages.

For rotation, prepend the new key and retain the old key while converting. After
`--apply` and `--check` pass, verify actual TOTP/recovery authentication before
retiring the old key from the active ring. Retain separately protected old keys
for any retained encrypted backups. A restore without its corresponding key can
make those factors unusable. Test this in an isolated restore environment.

Storage format `1` releases can roll back only to compatible-format releases.
The updated rollback script rejects a legacy target before changing symlinks.
Automatic recovery stops the service if only an incompatible target is available.
Prepare an encryption-aware recovery release; an old rollback script lacks this
guard. Do not downgrade data back to plaintext to make legacy code work.

Alert on `mfa_secret_unreadable` and startup/conversion failures. Wrong keys and
corrupt values deny MFA without logging the secret. Historical plaintext backups
still need protection/retention handling. If factor secrets were exposed, replace
the factors and recovery codes; re-encrypting them does not revoke stolen copies.
See the [review and evidence](../docs/security/mfa-encryption-2026-12-05.md).

## Staff MFA and WebSocket admission

The [MFA/WebSocket review](../docs/security/mfa-websocket-2026-12-05.md) records
the implementation, isolated integration results and remaining rollout gates.
Staff must have a verified email, an enrolled factor and MFA confirmed within
30 minutes to use admin/staff dashboards. Password-only sessions cannot read or
regenerate recovery codes after enrollment. Enroll through the account security
page and store recovery codes separately. There is no password-only staff bypass.
Do not delete the final factor as a recovery shortcut; follow an independently
verified, logged operator recovery procedure.

Keep `Micu_market.workers.BoundedUvicornWorker` in the Gunicorn configuration:
64 KiB messages, four-message queue, compression disabled. Other ASGI launchers
need equivalent transport settings. Both socket routes share the same Redis
budgets: 256 total / 8 per account, 90-second leases renewed every 30 seconds,
120 incoming messages per 10-second connection window and one-hour lifetime.
The total is shared across workers, not multiplied by their number.

Use the same private `CHANNELS_REDIS_URL` for all workers. Every key (cache,
channel layer, socket leases) starts with `micumarket:`; the production Redis
ACL user is limited to that pattern, so new keys must keep the prefix. Size Redis client and
memory limits for these sockets plus channel/cache/job usage. Leases must not be
evicted or independently cleared while sockets are active. A failed/missing
lease closes the socket; clients can reconnect subject to available capacity.
Keep the channel-layer socket timeout above its five-second blocking read;
the configured ten-second timeout prevents redis-py 8 from closing idle sockets.

Alert on sustained `websocket_budget_unavailable` and
`websocket_budget_release_failed` events and unexpected handshake rejection
increases; verify alert delivery to the responsible operator. Socket close codes:
4401 unauthenticated, 4403 revoked/forbidden, 4429 allowance exceeded, 1003 binary
input, 1009 oversized payload, 1013 unavailable lease/dependency or expired
connection lifetime. A rejected pre-upgrade handshake uses HTTP 403.

## Cloudflare/origin checks

- Cloudflare SSL/TLS mode: `Full (strict)`.
- Direct origin requests must return 403; this is a deployment gate, not an optional control.
- Nginx must return 404 for `/media/chat/private/`.
- The public Nginx listener must overwrite `X-Forwarded-Proto` with `$scheme`.
- `DJANGO_USE_X_FORWARDED_PROTO=True` and `DJANGO_TRUSTED_PROXY_CHAIN_CONFIGURED=True` should stay enabled only while the proxy chain is verified.

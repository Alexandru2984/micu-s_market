# Production deployment verification

**Date:** 2026-12-05
**Application:** https://market.micutu.com
**Deployed source:** `569414e50a0400f7917abd0d934887e65498006c`
**Release:** `569414e50a04-20261205T133156Z`

The versioned release script completed successfully with public smoke checks
enabled. Production now includes the marketplace redesign, authentication and
upload hardening, atomic creation quotas, bounded PostgreSQL pools, staff MFA,
WebSocket limits and encrypted MFA storage documented in the preceding reviews.
The application service restarted at 13:32:43 UTC; subsequent health checks
passed and systemd reported no automatic restarts.

## Preparation and data handling

- Confirmed that the existing production service was healthy before deployment.
- Provisioned one dedicated MFA key ring consistently in the protected application
  and migration configurations. Files retain root ownership and mode 600. A
  root-only local recovery copy exists separately from database backups; no key
  values were printed, placed in Git or included in this report.
- Created a protected pre-release database dump and restored it into a separate
  database with public connection privileges revoked. That dump was taken during
  the earlier preparation session; the final deployment followed after work was
  resumed. This was a schema/recovery rehearsal, not a claim of zero recovery-point
  loss for production traffic between preparation and cutover.
- The restored database passed production settings checks, the two pending audit
  migrations and MFA verification. The scratch database was removed afterward.
- Actual production migrations `audit.0004_auth_login_failed` and
  `audit.0005_alter_auditevent_event_type` completed successfully.
- The production MFA scan reported zero authenticators requiring conversion;
  no existing MFA factors were rewritten. Normal application reads still reject
  plaintext values, and future factors use the configured encryption adapter.
- Created and validated a fresh protected post-release database dump. Deployment
  dumps are kept outside the daily backup job's traversal so their root-only
  directory cannot cause that job to fail. Apply the established backup retention
  policy to these additional operator snapshots.

## Runtime verification

| Check | Result |
| --- | --- |
| Versioned release and public smoke checks | Passed |
| Production settings and dependency compatibility | Passed |
| Database/cache health endpoint | HTTP 200; both healthy |
| Homepage and public listings API | HTTP 200 |
| Private chat media URL | HTTP 404 |
| Frame denial, nosniff, permissions and HTTPS headers | Passed |
| Doctor: database, cache, SMTP connection and storage round trip | Passed |
| Actual ASGI worker | `Micu_market.workers.BoundedUvicornWorker`, three workers |
| Background job/email timers | Remained active |
| Production browser review | Homepage at 1440 and 390 pixels; login at 390 pixels |
| Layout/assets | No horizontal overflow; fonts loaded; no failed loaded images |

The deployed green/white interface was inspected in Chromium, including mobile
and desktop screenshots and the login form. Production accounts were not created
or impersonated to test privileged login. Browser console messages included
blocked Cloudflare-injected scripts and the report-only policy's ignored
`upgrade-insecure-requests` directive. The enforced application CSP was retained;
no inline-script or external-script exception was added to silence these messages.

## Remaining assurance work

This verifies deployment, not completion of every operational security gate.
Actual staff enrollment, off-host recovery custody of the MFA key, alert delivery,
the incident tabletop, provider permission review and attachment malware handling
remain to be established. The local key recovery copy is not evidence of an
independent off-host copy. Use the existing
[incident procedure](incident-response.md) and
[MFA key/conversion procedure](../../deploy/ops-runbook.md#mfa-encryption-keys-and-conversion).

Earlier isolated validation remains recorded in the
[MFA encryption review](mfa-encryption-2026-12-05.md): 290 passing tests, 80.0%
application coverage and successful CI on Python 3.13/3.14. These source-level
results complement the runtime checks above.

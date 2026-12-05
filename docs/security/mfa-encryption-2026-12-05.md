# Security follow-up: encrypted MFA storage and safe conversion

**Date:** 2026-12-05

This continues the [MFA/WebSocket review](mfa-websocket-2026-12-05.md). Tests used
disposable PostgreSQL/Redis, synthetic accounts and a temporary encryption key.
No production data, key configuration or running service was changed.

## Finding and control

The default allauth encryption adapter returned its input unchanged. A database
dump could therefore expose TOTP secrets and recovery-code seeds. The enrollment
form also stored its pending TOTP secret unencrypted in the Django session.

The application now uses allauth's documented
[encryption hooks](https://docs.allauth.org/en/latest/mfa/adapter.html) for stored
TOTP secrets, recovery seeds and legacy migrated recovery codes. A custom setup
form also encrypts the pending session secret while retaining upstream code
verification, throttling and reauthentication. The selected form is configured
through [MFA_FORMS](https://docs.allauth.org/en/latest/mfa/configuration.html).
The form initializer follows the pinned allauth version's setup behavior and
must be rechecked when upgrading that dependency.

Encryption uses the installed cryptography library's
[Fernet/MultiFernet](https://cryptography.io/en/latest/fernet/). Each ciphertext
has a version marker and authenticated application-purpose marker. Randomized
encryption means repeated storage of the same secret produces different tokens.
The first configured key encrypts new values; older keys only permit decryption.
The format does not expire stored factors according to ciphertext age.

`MFA_ENCRYPTION_KEYS` is a required, ordered list of 1–5 distinct Fernet keys,
separate from Django's signing key and its fallbacks. There is no derived-key,
plaintext or temporary-key fallback in normal application settings. Missing or
invalid keys stop application initialization. Test settings generate an ephemeral
key when none is supplied; this behavior is confined to automated tests.

An unreadable, wrong-key or invalid-purpose ciphertext raises a generic 403 and
records `mfa_secret_unreadable`, without including keys or secret values. Both
administrative sessions and public account MFA use the same storage protection.
Existing MFA no-store response headers remain in place.

## Conversion and rotation

The management command `encrypt_mfa_secrets` reads legacy plaintext only for
explicit conversion. Its default mode validates and reports counts without
writing. `--apply` locks each selected row and commits all changes in one database
transaction. A malformed record, unreadable ciphertext or database failure rolls
back earlier updates. It preserves recovery usage masks, viewing metadata and
the underlying codes. Legacy lists of migrated recovery codes are covered too.
TOTP data is checked for valid Base32 material before commit.

The command rewrites ciphertext encrypted with a retired primary key under the
current first key. It leaves already-current ciphertext unchanged. `--check`
fails if any selected row still needs conversion or rotation. Output contains
counts rather than account identifiers, keys or secret values. The scope is
TOTP/recovery authenticators; WebAuthn remains disabled in this application.

Rewriting a primary factor changes its stored fingerprint, invalidating existing
staff MFA confirmation. Staff can confirm again with the same valid factor;
reenrollment is not required. A no-op conversion preserves current confirmations.
Open setup pages using an older/legacy session secret may require a reload.

## Release compatibility

Both the versioned release script and Docker Compose entry command run the
read-only conversion check before starting the selected application version.
Key provisioning and conversion are explicit operator steps, not an automatic
database rewrite during startup.

Release metadata declares MFA storage format `1`. Manual rollback refuses an
incompatible or missing format marker before changing the current symlink. The
failed-release recovery path uses the same compatibility guard: if its previous
release cannot read the encrypted format, it keeps the service stopped for
operator recovery instead of starting that incompatible code. Compatible-format
rollbacks retain the existing health/smoke-check flow. Use the updated rollback
script; an older script cannot enforce a control it does not contain.

## Validation

- **290 tests passed**, **80.0% application coverage**, Python 3.14.4, isolated
  PostgreSQL 18 and Redis 8. The previous 266-test suite remains covered.
- Tests exercise randomized ciphertext, both key-ring directions, independent
  Django-key rotation, wrong keys, tampering, malformed formats, purpose binding,
  startup denial, session storage and inherited enrollment throttling.
- Conversion tests cover dry run, check mode, idempotence, legacy recovery codes,
  preserved code usage, retirement of an old key, malformed data, rollback on
  database errors and staff confirmation invalidation after rekeying.
- A real concurrent PostgreSQL test holds conversion's row lock while another
  connection attempts recovery-code consumption. Validation waits for conversion
  and the consumed code remains unusable afterward.
- Shell tests execute the rollback script against disposable release directories
  with simulated privilege/service commands. Incompatible, missing and malformed
  markers leave the current symlink untouched; matching formats permit rollback.
  The shared automatic-recovery guard also rejects the legacy format.
- Separate CLI invocations converted two synthetic legacy authenticators:
  dry run reported two pending updates, apply committed two, check reported zero
  pending updates. The existing staff TOTP still authenticated afterward.
- Fresh enrollment completed in Chromium against the three-worker Gunicorn app,
  including password confirmation, QR rendering, code verification, recovery
  display and administrative access. Twelve page checks at 320/390/768/1440 pixels
  passed without horizontal overflow or JavaScript errors.
- Ruff, Bandit, dependency audit, dependency compatibility, migration consistency,
  production settings with synthetic configuration, shell syntax and YAML parsing
  pass. These results do not establish production deployment or restore readiness.

Machine-readable results: [encryption evidence](mfa-encryption-evidence-2026-12-05.json).
Deployment procedure: [operations runbook](../../deploy/ops-runbook.md#mfa-encryption-keys-and-conversion).

## Threat model and remaining operational gates

**Verdict: MITIGATE THEN SHIP.** The source-level plaintext storage defect is
mitigated. Actual key custody and production conversion are still required.

The principal threats are information disclosure from database copies, elevation
of privilege using exposed factors, and denial of service through lost or
incorrect encryption keys. A database-only theft should no longer reveal the
protected values after conversion. A compromised running process/host can still
access its encryption keys and decrypted data. This control does not protect all
other personal data in a database dump or prevent a fully privileged database
writer from modifying account roles.

Keep production keys in the protected application and migration configurations,
with separately protected recovery custody. Do not add them to the database
backup role's environment or store them alongside dumps. Retain the keys needed
for older encrypted backups outside the active application ring. Restore tests
must verify both key availability and actual MFA behavior.

Historical plaintext dumps remain sensitive. Encryption-key rotation preserves
the original authenticator secrets/codes; it does not revoke a stolen copy. If
those values were exposed, replace factors and recovery codes, revoke affected
sessions/API keys and follow the [incident procedure](incident-response.md).

Alert the responsible operator on any unexplained `mfa_secret_unreadable` event
or repeated initialization/conversion failures. Validate delivery rather than
equating log output with detection. Actual user counts, measured MTTD and
financial-loss estimates are unavailable. No new runtime vendor or external data
processor was introduced. Production enrollment, key custody, historical backup
protection, restore exercise, alert delivery, incident tabletop and attachment
malware handling remain unverified.

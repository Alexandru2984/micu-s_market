# CISO review: production isolation plan

**Date:** 2026-10-08
**Scope:** Micu Market application, PostgreSQL database, media, email, backups,
Cloudflare edge/tunnel and the shared VPS trust boundary.

## Threat model

The three highest risks by likelihood and impact are:

1. **Information disclosure / elevation of privilege — high / high.** The web
   process and scheduled jobs run as the interactive `micu` account. A single
   application exploit can read credentials belonging to this and unrelated
   services, modify the checkout, and inherit the operator's broad host access.
2. **Elevation of privilege / tampering — high / high.** The production Django
   process connects as database owner `micu`; that role also has `CREATEDB`.
   A SQL injection or process compromise can perform DDL and create databases,
   instead of being limited to application DML.
3. **Spoofing / denial of service — medium / high.** The origin currently serves
   direct requests, bypassing Cloudflare WAF and edge rate limits. Nginx has no
   project-specific request zones for this host.

Secondary risks are supply-chain compromise from unhashed Python packages,
credential reuse or provider-side persistence after local isolation, absent
security alerting, and untested incident response.

## Blast radius

- Database snapshot at review time: 7 user accounts, 29 listings, 2
  conversations and 4 messages.
- Data classes: account identifiers, profile/contact data, listing content,
  private messages and attachments, audit/security events and email metadata.
- Credentials in the legacy runtime file: Django signing secret, PostgreSQL,
  SMTP, public-media object storage, off-site backup storage and a Cloudflare
  API credential. Values are intentionally excluded from this report.
- A full compromise could alter or disclose all application records and media,
  send mail as the service, modify/delete object-storage data within the key's
  provider permissions, and pivot into every other service sharing `micu`.
- A defensible annualized loss expectancy cannot be calculated from this repo:
  loss-event frequency, incident labor cost, contractual exposure, revenue and
  regulatory impact inputs are absent. Formal risk acceptance is blocked until
  those inputs exist; a fabricated currency estimate would be misleading.

## Detection

- **Current MTTD:** unbounded. Journald and application audit records exist, but
  logs alone are not an alert and no paging/on-call integration was evidenced.
- **Target MTTD:** 15 minutes for process crashes, repeated authentication
  failures, origin-guard violations, backup failure and anomalous 5xx/429 rate.
- Required signals: systemd unit failures, Nginx status/rate-limit events,
  Django security/audit events, PostgreSQL permission errors, object-storage
  audit logs and provider authentication/key-use events.
- Required action: wire those signals to an alert owned by the VPS operator and
  test delivery; do not mark monitoring complete from log retention alone.

## Response

- Operational backup/deploy/rollback instructions exist in
  `deploy/ops-runbook.md`.
- A security incident-response runbook, evidence-preservation checklist,
  provider revocation order and customer communication template were not found.
- No tabletop date or evidence was found. A tabletop for stolen runtime
  credentials and database exfiltration is required after the technical gates.
- The pre-change PostgreSQL custom dump was fully restored into a scratch
  database and key row counts matched production.

## Regulatory

GDPR is likely in scope because the service processes account, contact and
message data. Article 33 requires supervisory-authority notification without
undue delay and, where feasible, within 72 hours after awareness of a personal
data breach unless the breach is unlikely to create risk to individuals. Legal
assessment still determines whether a specific incident is notifiable.

Authoritative source: [GDPR, Article 33 (EUR-Lex)](https://eur-lex.europa.eu/eli/reg/2016/679/oj#d1e3555-1-1).

## Vendors and supply chain

- Observed integrations: Cloudflare edge/tunnel and R2, Resend SMTP, Python
  Package Index dependencies, and optional Sentry telemetry.
- No DPA register, subprocessor register, last security-review date, retention
  decision or data-residency record was found in the repository.
- Provider-side rotation is mandatory for credentials that remained readable by
  the shared runtime account. Rotation must happen after split configs are live
  and must be verified with health, upload, email and backup tests.
- Dependency scanning found remediable Django, Pillow and cryptography
  advisories. The compatible upgrade set was tested before production rollout.

## Verdict and gates

**Verdict before rollout: RED — mitigate before ship.**

Technical gates for moving to yellow:

1. dedicated `micumarket` identity and root-owned immutable release;
2. split root-only application/migration/backup configurations;
3. non-owner, DML-only PostgreSQL runtime role;
4. fail-closed Cloudflare origin guard and Nginx request limits;
5. verified local/public health, backup/restore, timers and rollback;
6. no production/content service running as `micu`.

Residual manual gates before green:

- rotate Cloudflare, SMTP, media-storage and backup-storage credentials at their
  providers, then remove the old credentials;
- configure and test actionable alerts;
- complete vendor/DPA and data-retention reviews;
- write and tabletop the incident-response procedure;
- coordinate the pending kernel reboot in a maintenance window.

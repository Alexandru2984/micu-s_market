# Micu's Market incident response

This is an operational procedure to exercise with the service owner. It does not
record a completed incident or tabletop. Assign a primary responder, a backup and
an alert destination before relying on it in production.

## Start a restricted incident record

Record the UTC detection time, earliest suspected event, who is responding,
affected services, known facts and confidence. Preserve the running release SHA,
relevant audit events, Nginx/systemd/PostgreSQL logs and provider activity records.
Copy evidence to restricted storage outside the potentially compromised account;
record hashes and collection times. Do not paste credentials, private messages or
raw customer data into public issues or commits. Preserve original evidence.

Assess whether ongoing access, exfiltration or destructive activity is occurring.
For suspected active compromise, prioritize containment over uptime. Use a known
clean administrative host and out-of-band access to hosting/provider accounts.

## Contain

- Restrict public access at the edge/origin and stop affected application/jobs
  when necessary. Preserve logs before rebuilding; do not erase evidence.
- Disable compromised accounts. Revoke their sessions and API keys. Current
  WebSockets recheck authorization/session state on events and every 30 seconds
  while idle; do not rely on closing a browser tab to revoke server-side access.
- A password change invalidates Django-authenticated sessions, but personal API
  keys remain separately revocable and must also be reviewed.
- If application signing secrets are exposed, invalidate affected sessions and
  tokens and replace the secret. Keeping a compromised key in fallback settings
  can preserve an attacker's ability to sign data.
- Separate the potentially compromised process/host from databases and storage
  without deleting the data needed for investigation.

## Rotate and revoke from a clean environment

Inventory which credentials the compromised identity could read. Replace and
verify each applicable credential, then revoke its predecessor:

1. privileged hosting, edge, repository and CI access;
2. application signing secret and database runtime/migration credentials;
3. SMTP and public-media storage credentials;
4. backup/off-site storage credentials, if they were reachable.

Do not assume runtime compromise exposed root-only backup credentials; establish
actual permissions. Likewise, do not assume separation worked without evidence.
Review provider activity and persistence mechanisms, not just local configuration.
Use separate least-privilege application, migration and backup identities.

For MFA-key or factor exposure, use the
[MFA encryption procedure](../../deploy/ops-runbook.md#mfa-encryption-keys-and-conversion)
from a clean environment. Re-encrypting stored data preserves the same underlying
factor secrets and recovery codes; replace exposed factors/codes and revoke
affected sessions/API keys as well. If the problem is key loss or corruption,
recover the correct key through independently verified custody; do not disable
MFA or accept plaintext as a workaround. Keep decryption keys needed for retained
backups separately protected. Use an encryption-aware recovery release.

## Assess impact and notification duties

Determine affected users/data categories, access period, unauthorized changes,
possible exfiltration, persistence and confidence. Preserve uncertainties rather
than inventing a precise affected-user count. Confirm whether backups or other
services were reached. Track the time of awareness for regulatory assessment.

Engage the appropriate privacy/legal contact. GDPR Article 33 generally requires
notification without undue delay and, where feasible, within 72 hours of awareness,
subject to its risk exception; high-risk communication is addressed by Article 34.
Document the decision and follow-up information. [GDPR](https://eur-lex.europa.eu/eli/reg/2016/679/oj).

## Recover

Rebuild from a reviewed release on a trusted host; do not merely restart an
unexamined compromised environment. Patch the entry point, verify privilege
boundaries and rotate exposed credentials before reopening access.

Follow `deploy/ops-runbook.md` for release/rollback and backup procedures. Restore
first into an isolated database, verify integrity and application behavior, and
reconcile changes after the last known clean backup. Preserve the compromised
copy for investigation under restricted access and defined retention.

Before reopening, verify HTTPS/headers, origin restrictions, authentication/MFA,
private attachments, uploads, messaging, rate limits, health checks, background
jobs and alert delivery. Monitor closely for recurrence and document the incident
closure decision, unresolved risks and assigned follow-up owners.

## Customer communication draft

> Subiect: Informare privind securitatea contului Micu's Market
>
> La [data și ora, fus orar] am identificat [faptele confirmate]. Investigarea
> indică faptul că [datele și intervalul confirmate] ar putea fi afectate.
> [Precizați clar ce rămâne necunoscut.]
>
> Am luat următoarele măsuri: [măsuri confirmate]. Vă recomandăm [acțiuni concrete
> relevante situației]. Nu vă vom cere parola sau coduri de autentificare prin
> email. Pentru întrebări, ne puteți contacta la [canal verificat]. Vom comunica
> informații suplimentare la [termen/canal confirmat].

Use only verified facts. Confirm the sender, recipient list, appropriate legal
content and secure support channel before any actual communication. This file
alone does not authorize or send a notification.

## Tabletop exercise

Scenario: a staff session is stolen, then a runtime credential is discovered.
Walk through detection, evidence capture, account/session/API-key revocation,
provider key replacement, database impact assessment and recovery from backup.
Confirm where the 72-hour assessment clock starts. Exercise alert delivery and a
scratch restore, rather than only discussing them. Record the date, participants,
duration, failed controls and owners/deadlines. No exercise date is claimed here.

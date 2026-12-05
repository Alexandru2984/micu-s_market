# Security follow-up: staff MFA and WebSocket budgets

**Date:** 2026-12-05

Subsequent phase: [encrypted MFA storage and conversion](mfa-encryption-2026-12-05.md).

This continues the [initial audit](audit-2026-12-04.md) and the
[quota/database review](hardening-2026-12-05.md). Changes were tested against
disposable PostgreSQL 18 and Redis 8 instances with synthetic accounts. These
commits do not deploy the application or change production accounts.

## Staff authentication

An existing staff session could reach administrative views without an enrolled
second factor. Enrollment by itself also does not establish that the current
session has passed an MFA challenge.

The admin and three staff dashboard views now require a verified email, an
enrolled primary factor and MFA confirmation in the current session within the
last 30 minutes. Checks apply to old sessions on their next privileged request.
Ordinary marketplace use and seller statistics retain their existing permissions.
An expired administrative POST returns 403 and requires explicit resubmission;
its body is not saved or automatically replayed.

Session evidence comes from allauth's successful authentication/enrollment
signals. It binds the user, factor and primary-factor fingerprint to a timestamp.
Removing or replacing the primary factor invalidates existing evidence. Recovery
code generation cannot create evidence. Staff cannot remove their last primary
factor through the allauth management flow. Enrolled staff must also pass the MFA
gate before viewing, downloading or regenerating recovery codes; a password-only
session cannot obtain those codes to satisfy the gate.

The allauth dependency is updated from 65.18.0 to 65.23.0. Its recent security
fixes include throttling TOTP enrollment verification and protecting the full
TOTP replay window. See the [upstream release notes](https://docs.allauth.org/en/latest/release-notes/recent.html).
The implementation uses the documented [MFA signals](https://docs.allauth.org/en/latest/mfa/signals.html)
and [adapter hook](https://docs.allauth.org/en/latest/mfa/adapter.html), retaining
the library's code validation and rate limits.

Setup, challenge, password confirmation and recovery pages use the marketplace's
existing green/white styling. MFA responses carry private/no-store headers.
The QR image uses allauth's encoded image URI rather than injecting raw SVG.

## WebSocket resource limits

The configured Gunicorn worker now explicitly uses Uvicorn's `websockets`
protocol with a **64 KiB** message limit, a **four-message** receive queue and
compression disabled. This limits buffering before application JSON parsing,
including fragmented messages. Deployments using another ASGI launcher must
configure equivalent limits. See [Uvicorn's WebSocket settings](https://uvicorn.dev/settings/).

After Origin and session authentication, both chat and notification routes pass
through shared admission control:

- **256 connections total**, **8 per account**, shared across workers through
  atomic Redis scripts. Both socket types consume the same allowance.
- Leases expire after **90 seconds** and renew every **30 seconds**, using Redis
  server time. Normal disconnects release capacity; crashed workers cannot leave
  permanent reservations. A missing/expired reservation closes the connection.
- The renewal also checks account activity and the persisted session, closing
  idle revoked sessions without waiting for a chat/notification event.
- **120 incoming messages per 10-second window per connection**, counting
  malformed JSON too; binary messages are rejected. Existing chat send, typing,
  read and account-wide limits still apply.
- Connections have a **one-hour** maximum lifetime. Redis or session-check
  failures close admission/connections rather than granting an unlimited fallback.

Authenticated users can still consume their allocated budget; this is a finite
resource control, not a distributed-denial-of-service guarantee. The total limit
covers admitted application sockets. Reverse-proxy handshake limits, connection
backlogs, process memory and Redis capacity still need production sizing.

### Redis idle-read regression

The real server test exposed an additional availability defect: valid, idle
notification sockets closed after five seconds. redis-py 8 defaults to a
five-second socket timeout, which races channels-redis's five-second blocking
read. The channel-layer socket timeout is now explicitly ten seconds, with a
one-second connection timeout. The admission client retains separate short
timeouts. Redis documents this [blocking-command timeout consideration](https://redis.io/docs/latest/develop/clients/redis-py/produsage/#timeouts).

A regression test keeps an actual channel receive pending beyond five seconds,
then sends and successfully receives an event. CI now runs the Redis integration
tests against its own service on both supported Python versions.

## Validation

- **266 tests passed**, **79.5% application coverage**, on Python 3.14.4.
- MFA tests exercise real TOTP login, session rotation, password-only sessions,
  enrollment, stale/future evidence, factor changes, one-time recovery codes,
  recovery-page restrictions, email verification and administrative POST denial.
- Redis tests race 40 independent clients against per-account and global limits,
  then verify release, renewal and abandoned-lease expiry.
- Real Gunicorn, three workers: with deliberately reduced test limits of 3 per
  account and 12 total, **24 simultaneous attempts admitted exactly 3**, and
  **15 attempts across five accounts admitted exactly 12**. Rejections returned
  HTTP 403 before upgrade. These reduced limits are confined to test settings.
- The actual worker rejected oversized and cumulatively oversized fragmented
  messages with 1009, binary input with 1003 and a frame flood with 4429.
  Compression was not negotiated. Anonymous and foreign-Origin requests failed.
- A deleted session's idle socket closed with 4403 after **30.0 seconds**.
  Redis held **zero** connection reservations after normal test cleanup.
- Browser enrollment completed through password confirmation, QR setup, code
  verification, recovery display and administrative access. Twelve page checks
  at 320, 390, 768 and 1440 pixels passed without horizontal overflow or JavaScript
  errors. A mobile screenshot was visually inspected.
- Ruff, migration consistency, dependency compatibility, static collection and
  production settings checks pass. Bandit reports zero application findings;
  the dated dependency audit reports no known vulnerabilities.

Machine-readable results: [MFA/WebSocket evidence](mfa-websocket-evidence-2026-12-05.json).

## Production gates and detection

**Verdict: MITIGATE THEN SHIP.** The application controls above are implemented
and tested. Actual staff enrollment/recovery custody, rollout, alert delivery,
restoration and incident response remain operational gates.

1. Install the pinned requirements, run migrations/static collection and restart
   all workers through the normal release process. Confirm the bounded worker is
   active and every worker uses the same Redis service/database.
2. Verify each staff account's email and enroll TOTP through the account UI;
   keep recovery codes outside the phone. Existing password-only sessions will
   be denied administration. There is no password-only administrative fallback.
   Lost-factor recovery needs an independently verified, logged operator process.
3. Review database/backup access and encryption. The subsequent
   [encryption phase](mfa-encryption-2026-12-05.md) replaces the default plaintext
   adapter and adds explicit conversion/rotation. Actual key custody, conversion
   and historical backup protection remain production requirements.
4. Size the 256-socket budget, Redis clients and memory against the VPS, proxies,
   jobs and database pools. Redis must be private and its lease keys must not be
   independently cleared/evicted while active sockets depend on them. A Redis
   outage intentionally interrupts real-time features. Existing HTTP features
   remain subject to their own cache/database dependencies.
5. Configure and exercise alert delivery: page the operator for sustained
   `websocket_budget_unavailable`/`websocket_budget_release_failed` events or
   abnormal upgrade rejections; correlate repeated failed staff MFA challenges
   and unexpected factor changes. Logs alone do not prove working alerts.

No production account count or measured MTTD is available; affected users and
financial loss cannot be quantified from the test environment. A compromised
staff identity could expose or modify marketplace/account data. No new external
runtime vendor is introduced. Provider permissions, attachment malware handling,
restore tests, incident tabletop and the original review's GDPR notification
assessment remain applicable. See the [incident runbook](incident-response.md).

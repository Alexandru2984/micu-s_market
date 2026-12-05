# Security follow-up: creation quotas and database capacity

**Date:** 2026-12-05

Subsequent phase: [mandatory staff MFA and WebSocket budgets](mfa-websocket-2026-12-05.md).

This continues the [December 4 review](audit-2026-12-04.md). It reviews and
integrates the previously pending quota and connection-pool changes rather than
treating their presence in a local working tree as a deployed control. Production
runtime, credentials, alerts and provider settings are not changed by these commits.

## Shared creation quota

Public creation through the website, legacy JSON API and v1 API now uses one
transactional service. A PostgreSQL row lock serializes attempts by the same
account before checking the rolling-hour allowance and saving the listing.
Separate accounts do not share that lock. PostgreSQL's `no_key` lock allows
unrelated writes that only reference the account's ID.
[Django locking reference](https://docs.djangoproject.com/en/6.0/ref/models/querysets/#select-for-update).

Creation events count toward the allowance after the listing is deleted or hidden
for moderation. Existing listing rows and creation events are combined by distinct
listing ID, preserving the transition from releases without creation events while
avoiding double-counting. Historical deletions without an audit event cannot be
reconstructed. Retain `listing.created` audit events for at least one hour; deleting
or rewriting that ledger early can weaken enforcement.

`LISTING_CREATE_PER_HOUR` defaults to 10. Values at or below zero disable this shared
quota; endpoint/IP throttles still apply. The limit covers public write paths,
not trusted administrative imports. Invalid form submissions do not consume it.
Full allowances return HTTP 429 on all three public surfaces. Failure to record a
creation rolls back the transaction and returns 503, allowing a later retry.
Slow image processing runs after the short creation transaction releases its lock.

Legacy API JSON validation also rejects non-object bodies and invalid or oversized
favorite identifiers, including booleans and non-finite numeric values.

### Evidence

- Before remediation, five of seven new behavioral tests failed, including
  deletion-based allowance resets and simultaneous creation requests.
- Website and both APIs share one allowance; rotating bearer keys cannot bypass it.
- A concurrent website/API request test admits exactly one creation for the final
  slot, with the other returning 429.
- Tests cover moderated listings, expired windows, account separation, pre-existing
  rows, logged deletions, invalid forms and rollback when the creation log fails.
- Full suite after this phase: **234 tests passed** on isolated PostgreSQL.

## Bounded PostgreSQL pools and overload responses

ASGI production connections now use a psycopg pool with `CONN_MAX_AGE=0`, rather
than persistent connections tied to request threads. This follows Django's
[ASGI connection guidance](https://docs.djangoproject.com/en/6.0/topics/async/#queries-the-orm)
and uses its [PostgreSQL pool integration](https://docs.djangoproject.com/en/6.0/ref/databases/#connection-pool).
The required `psycopg[pool]` dependency is included in the release requirements.

Defaults apply **per process**: minimum 1 connection, maximum 4, at most 16 waiting
clients, and a 10-second acquisition deadline. Invalid sizes, an unbounded waiting
queue, and zero/negative/non-finite deadlines fail configuration checks at startup.
Budget every Gunicorn worker and background process separately; three web workers
can consume up to 12 pooled connections in addition to jobs and other services.
The existing Gunicorn fork hooks close master connections/pools and reset inherited
pool state in children.

Pool-capacity exceptions raised by views return HTTP 503 with `Retry-After: 10`
and `Cache-Control: no-store`; the JSON APIs use a generic JSON message, and the
website uses an anonymous error page that makes no further database query. Ninja's
exception handling is registered explicitly, so its internal catch does not
turn these failures into debug tracebacks. Other database errors are not
reclassified as pool exhaustion. This control is not a general database outage
handler: failures outside view handling can still use Django's ordinary errors.

Overlapping health checks previously wrote different tokens to one shared cache
key, which could make a healthy service report unavailable. Each probe now uses
and removes its own key. A controlled concurrency test reproduced a 503 against
the earlier source, then passed with the isolated probes.

### Evidence

- Full suite: **240 tests passed**, with **78.5% coverage**, excluding test files.
- Native PostgreSQL pool tests verify connection and queue limits under eight
  concurrent clients and a finite deadline while a connection is held.
- HTTP tests cover direct and Django-wrapped pool exceptions on the website,
  legacy API and v1 API, without another query or connection-detail disclosure.
- A real Gunicorn/ASGI probe ran three workers with a deliberately warmed master
  pool before forking. Test settings used a two-connection pool and four waiting
  clients per worker. Of 40 simultaneous slow-query requests, 18 succeeded and 22
  received retryable 503 responses. Exactly six distinct database backends were
  used, and all 24 subsequent health checks succeeded. The stress endpoint existed
  only in a disposable local configuration and is not shipped with the app.
- Dependency audit and application Bandit scan are clean. Production system checks,
  migration consistency, dependency compatibility and static collection pass.

Machine-readable summary: [follow-up evidence](hardening-evidence-2026-12-05.json).
Operational settings and capacity budgeting: [operations runbook](../../deploy/ops-runbook.md).

## Production status

**Verdict: MITIGATE THEN SHIP.** The source-level quota and pool defects are closed; actual
rollout, staff MFA enrollment, provider permissions, alert delivery, restore tests
and the incident tabletop remain to be verified as described in the original
review. No current production user count, measured MTTD or annual-loss figure is
available. No new runtime vendor is introduced.

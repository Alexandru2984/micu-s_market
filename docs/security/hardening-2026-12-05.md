# Security follow-up: creation quotas and database capacity

**Date:** 2026-12-05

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

## Production status

**Verdict: MITIGATE THEN SHIP.** The source-level quota defect is closed; actual
rollout, staff MFA enrollment, provider permissions, alert delivery, restore tests
and the incident tabletop remain to be verified as described in the original
review. No current production user count, measured MTTD or annual-loss figure is
available. No new runtime vendor is introduced.

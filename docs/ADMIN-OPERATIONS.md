# Sensitive billing administration

This document defines the testable control boundary for refunds and payment
reconciliation. It does not create an administrator, mint credentials, or
enable a production operation.

## Current enforcement

`POST /api/v2/payments/{id}/refunds` requires an `admin` token from the
`operations` client with `billing:refunds:create`. Statement reconciliation
requires a separate `billing:refunds:reconcile` scope. The two capabilities are
tested independently in `tests/test_admin_access.py`; a token with one scope
cannot call the other route. The guard also requires `APP_ENV=test` and
`BANK_MODE=off`, so the current branch cannot perform a live administrative
refund.

The following are denied by design: user, delegated-user, and service tokens;
the e-commerce client; an admin token with the wrong scope; production mode;
and `BANK_MODE=live`. These checks are authorization controls, not evidence
that a business operator has been provisioned.

## Proposed step-up procedure (commercial blocker)

Before enabling an administrative operation in a non-test environment, the
identity service and the owner must approve a short-lived RS256/JWKS token
issued for the `billing` audience. The approval record must identify the
operator, operation, payment or statement scope, expiry (maximum five minutes),
unique `jti`, and a second-factor/step-up result (`amr`/`acr`). Billing must
reject the operation unless that step-up assertion is present and must record
the approval reference in the financial audit record. This claim-level step-up
enforcement is intentionally not enabled by this PR; until it is implemented
and reviewed, production admin remains blocked.

The intended grant/revoke sequence is:

1. Owner approves a ticket naming the operator, capability, time window and
   reason. The identity service issues a one-use, short-lived token; no static
   admin key is shared with the operator.
2. Billing verifies issuer, audience, RS256/JWKS key, scope, product context,
   token kind, `jti`, expiry and step-up claims. It writes an audit entry before
   the sensitive transition and links the evidence hash for reconciliation.
3. Revocation is performed at the identity service by `jti`/session and key
   rotation if compromise is suspected. The revoke event is audited and the
   old token is not retried.
4. A second operator reviews the result and evidence. A failed or uncertain
   provider result remains pending/unknown and cannot be submitted as a new
   refund attempt.

Required audit fields are operator subject, client, token `jti`, capability,
resource/payment id, request/idempotency key, approval reference, evidence
hash, timestamp, outcome and reviewer. Existing refund proof and incident
records remain the source of financial evidence; inability to recalculate an
entitlement must be a separate incident, never a rewrite of the payment fact.

## Test-only verification

Run the authorization regression with synthetic claims:

```sh
APP_ENV=test BANK_MODE=off python -m pytest -q tests/test_admin_access.py
```

Do not put real credentials in fixtures or CI. Enabling this capability for a
commercial environment requires a separately reviewed implementation of the
step-up claim, revocation store, audit persistence and operator runbook.

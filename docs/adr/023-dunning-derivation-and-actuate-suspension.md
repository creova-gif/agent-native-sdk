# ADR-023: Dunning derivation and actuate suspension

**Status:** Accepted (2026-12-18)

## Context

§5.8 defines the dunning journey: failed payment → provider retry →
14-day grace (banner + email) → downgrade to read-only ingest
(control-actuate suspended, data retained 90 days, export available
throughout). Two pieces existed — the Stripe webhook ingress (deduped,
payload retained) and the `billing_failure` alert condition (the
"email" leg: fired alerts deliver to configured webhook destinations).
Missing: the org binding, the state derivation, the enforcement, and
the banner.

## Decision

- **Org binding by convention:** Stripe objects carry
  `metadata.org_id` — the documented hook for operators wiring Stripe
  subscriptions to plane orgs. Events without the metadata bind to no
  org (they still dedupe and list in the event history).
- **Derived, never stored:** `dunning_state()` folds the org's retained
  webhook payloads at read — `invoice.payment_failed` opens grace
  (14 days from event `created`), `invoice.paid` clears it,
  `customer.subscription.deleted` suspends immediately, grace expiry
  without recovery suspends. Suspension carries `retention_until` =
  suspension + 90 days (§5.8/M10). Nothing is persisted — the billing
  event log is the single source of truth, so the state can never
  drift from the wire.
- **`GET /v1/billing/dunning`** returns non-clean states for every
  org-bound event stream (billing-actor gated).
- **Enforcement at the control boundary:** `Actuator.invoke` checks
  the cluster's org after pull-resolution — suspended orgs get
  `403 ORG_SUSPENDED` on **every** action (the spec suspends
  control-actuate entirely), non-retryable because resolution is a
  payment, not a retry. Ingest and export are untouched — records keep
  landing, `GET /v1/records/export` keeps streaming.
- **Banner:** the Billing view renders `role="alert"` notices —
  grace countdown (`N days of grace remaining`) or suspension with the
  90-day retention date.

## Consequences

- **Not built:** the 90-day deletion sweep itself (ops-side per §7.2 —
  `DELETE /v1/orgs/{id}` already performs deletion with an audit
  receipt; automatic expiry deletion is documented as an ops
  responsibility) and literal email delivery (webhook destinations are
  the documented transport; any mail gateway can subscribe).
- Dunning evaluation is a pure fold over `billing_events` — testable
  end-to-end by posting signed webhook envelopes, no Stripe account
  needed.
- Derived-state semantics: backdating or replaying events can't
  resurrect a suspended org; a newer `invoice.paid` only clears grace,
  never a `subscription.deleted` suspension.

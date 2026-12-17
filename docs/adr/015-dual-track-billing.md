# ADR-015: Dual-track billing — offline license key + event-derived metering

**Status:** Accepted (2026-12-16)

## Context

Spec §4.9/§4.10 and §7.7 define billing as **dual-track**, and TD-3a
makes the flat track the primary commercial surface:

- **Flat track** — a signed license key installed once per deployment.
  Enterprise/self-host customers require *no phone-home*: the plane must
  verify entitlement fully offline and degrade gracefully (never
  hard-fail ingest on a billing check).
- **Metered track** — usage computed from data the plane already
  ingests (event counts + committed records per org per month), with
  Stripe as the billing provider via signed webhooks.

The two tracks are independent: a self-host deployment can run entirely
on the flat track with Stripe unconfigured, and the hosted track can
meter without any license installed.

## Decision

**License keys are Ed25519-signed offline tokens.** Format
`ans_lic_<b64url(payload)>.<b64url(signature)>`; the payload is a fixed
entitlement (`license_id`, `org_scope`, `seats`, `clusters`,
`issued_at`, `expires_at`) serialized canonically (sorted keys,
compact separators) before signing. The plane keeps only the
**public** verify key via `PLANE_LICENSE_PUBLIC_KEY`; issuance is a
separate operator-side tool — the plane can never mint entitlement.

**Absent verifier → typed 503, never silent.** If
`PLANE_LICENSE_PUBLIC_KEY` is unset, install attempts return
`LICENSE_VERIFICATION_UNAVAILABLE` (503); `LicenseVerificationUnavailable`
is re-raised ahead of the generic invalid-signature catch so
misconfiguration never masquerades as a bad key (a bug the test lane
caught — the catch-all originally flattened it to `LICENSE_INVALID`).

**Grace, not gate.** `license_state` reports `none | active | grace |
expired`: a license expired within 14 days reports `grace`. Billing
state is *reported*, never enforced — the plane does not gate ingest or
reads on entitlement (TD-3a: billing is commercial telemetry, not a
kill switch). Uninstall revokes the row (`revoked_at`), audited as
`license.install` / `license.revoke`.

**Usage is derived, not metered.** `GET /v1/billing/usage?month=YYYY-MM`
aggregates `ingest_events` per org (events_total, committed_records) —
no separate metering pipeline, no writes on the read path. Usage is
exactly what the dedupe/transition table already records.

**Stripe webhook is the only unsigned-auth surface.** `POST
/v1/billing/stripe-webhook` authenticates by `Stripe-Signature`
(`t=,v1=` scheme, HMAC-SHA256 over `t.payload`, 300 s timestamp
tolerance) — no session or admin token, because the caller is Stripe.
Verified events persist to `billing_events` keyed by provider `event_id`
for replay dedupe (`{"received": true, "deduped": true}`); payloads
stay server-side (never re-emitted). Unconfigured secret → 503
`WEBHOOK_NOT_CONFIGURED`.

**Billing admin = owner session OR bootstrap token.** The
`require_billing_admin` dependency accepts an owner session or the
`X-Admin-Token` bootstrap path; operator/auditor roles get 403
`INSUFFICIENT_ROLE`. Billing mutates commercial state, so it sits one
role above the mutation floor.

## Consequences

- Two new store tables (`licenses`, `billing_events`) on both backends;
  `licenses` is single-slot (one active install per deployment).
- No new runtime dependency — `cryptography` (already required for the
  pull-credential AESGCM) provides Ed25519.
- Console gains an owner-only Billing view (license state + install +
  usage + webhook events) under the existing zero-build shell.
- Issuer tooling is deliberately out of process — the public key can
  rotate without touching deployments beyond one env var.

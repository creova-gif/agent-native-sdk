# ADR-013: Operator sessions and RBAC — the D36 self-host path

- **Status:** Accepted (2026-12-13)
- **Owner:** Justin Mafie

## Context

ADR-010 deferred "operator session/OIDC authn (D36)" — until now every
admin surface was guarded by the `PLANE_BOOTSTRAP_TOKEN` machine
credential and the read path only by org-bound `ingest-read` keys. The
D36 contract (spec §3) defines the real operator model: server-side
sessions over an HttpOnly cookie, Owner/Operator/Auditor roles, a
single-use bootstrap for the first Owner, copy-once minted credentials
with forced rotation, lockout after repeated failures, and
`operator_audit` on every mutation (spec §6.5). The OIDC half of D36
requires an external IdP and remains deferred; the self-host
local-admin path is fully spec'd and buildable offline.

## Decision

**Sessions are server-side rows, not bearer tokens.** `POST
/v1/auth/login` mints an `ans_sess_` token that is never stored — the
`operator_sessions` table holds a prefix-indexed SHA-256 salted hash
(constant-time compare, same discipline as ingestion keys). The cookie
is `HttpOnly`, `SameSite=Lax`, `Path=/`, `Max-Age=7d`; `Secure` binds
to the request scheme (https in production, plain for ASGI tests —
flagged in the spec as dev-topology only). Two expiry clocks apply:
idle 12h (sliding, `touch_session` on each authenticated request) and
absolute 7d (fixed `expires_at` at issue). A lapsed session renders
`SESSION_EXPIRED` — the UI's session-expired interstitial — while
absent or forged renders `SESSION_REQUIRED` (spec §4.1).

**Bootstrap is single-use.** `POST /v1/auth/bootstrap` creates the
first Owner atomically (`bootstrap_owner` inserts only while zero
operators exist) behind `X-Admin-Token`, issues a copy-once secret and
a session, then permanently 409s. The bootstrap credential is itself
`must_rotate`-gated — an admin-held secret must not authorize real
work — so the first Owner's only permitted mutation is
`POST /v1/auth/rotate`, which verifies the presented secret, installs
a fresh hash, clears the gate, kills all prior sessions, and issues a
new session (T-16 re-authentication on privilege change).

**Three roles, one gate per surface.** `owner` does user
administration (mint/disable/enable/role/logout-all under
`/v1/auth/users*`); `operator` and `owner` reach every mutation surface
(`require_admin`, `_admin_actor`); `auditor` reaches the read path
only and gets `INSUFFICIENT_ROLE` (403, not 401) on mutations — an
authenticated-but-forbidden distinction the UI needs. All three roles
read tenant-wide via `operator_from_request`, with `?org_id=` narrowing
(T-18 single-tenant MVP); org-bound `ingest-read` keys stay pinned to
their org.

**Sessions are additive auth, not a replacement.** `require_admin`
accepts an owner/operator session *or* falls through to
`X-Admin-Token` — the bootstrap token remains the machine path for
automation. `/v1/keys` minting moved to the same dual rule
(`_admin_actor`) and now audits the authenticated operator email
rather than a caller-supplied `actor` field — closing an
attribution gap where `mint_key`/`revoke_key` recorded a
body-controlled or hardcoded identity.

**Lockout is per-operator, generic on failure.** Five consecutive
failed logins lock the account for 15 minutes (`AUTH_LOCKED` 429 with
`retry_after_seconds`); a correct credential during the window is
still refused. Failure envelopes are identical for unknown emails and
wrong secrets — no account enumeration. Successful login resets the
counter.

**Privilege change kills sessions.** `disable`, `set_operator_role`,
and `set_operator_secret` revoke the target's sessions; `logout-all`
revokes all but the caller's current session (self-service kill
switch without self-lockout).

## Alternatives Considered

- **JWT/opaque bearer tokens.** Rejected — server-side rows give
  instant revocation on disable/role change/rotation without a
  revocation list, match the store-protocol parity discipline
  (SQLite + Postgres implementations), and keep the session
  inspectable in `operator_audit`. JWT remains available for the
  deferred OIDC half.
- **Auditor = 401.** Rejected — 403 `INSUFFICIENT_ROLE` preserves the
  authenticated identity for audit and lets the UI distinguish
  "log in" from "not permitted" interstitials.
- **Session-per-org scoping.** Deferred — T-18 declares the plane
  single-tenant at MVP; sessions read tenant-wide and org keys keep
  their binding. Multi-tenant org-scoped sessions land with the
  billing/org-membership model.

## Consequences & Failure Modes

- The bootstrap token still exists for machine automation; if it
  leaks, it mints keys and registers pull clusters — mitigated by
  `operator_audit` attribution and documented rotation runbook, not
  by removal.
- Cookie `Secure` is scheme-bound; a deployment behind a TLS-
  terminating proxy must forward `X-Forwarded-Proto` correctly or
  cookies downgrade — called out in README deployment notes.
- Idle-expiry sliding touch means a continuously active session
  survives to the 7d absolute bound; operators who want shorter
  absolute lifetimes rotate earlier — there is no per-operator TTL
  knob yet (UI shell milestone).
- Postgres parity is structural (same protocol, same semantics) but
  session paths are only exercised against SQLite in tests — the
  live-PG suite remains env-gated like the rest of the plane.

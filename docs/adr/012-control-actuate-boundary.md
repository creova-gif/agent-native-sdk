# ADR-012: Control-actuate boundary — grants, allowlist, invocation

**Status:** Accepted (2026-12-12)

## Context

Spec §6.3 defines **control-actuate**: the hosted plane can invoke
reversibility operations on a customer-reachable plane instance —
the SDK already serves `GET /mcp/rollback/{key}/preview`,
`POST /mcp/rollback/{key}`, `GET /mcp/transactions/{tx}/preview-rollback`,
`POST /mcp/transactions/{tx}/rollback`, and `POST /mcp/rollback-all`,
authenticated with the customer's own API key. The plane therefore must
(a) hold a credential it *presents* to the customer endpoint and
(b) bound what an operator may invoke — actuate executes real
compensating side-effects in the customer environment, so the grant is
the security boundary, not the endpoint.

## Decision

**Actuate is pull-gated.** A grant can only be issued against a
registered `pull_cluster` — the pull registration is the only place a
customer-reachable endpoint + bearer credential is established (spec
§2's topology table: actuate requires the pull leg). No standalone
actuate endpoint registration exists, so the credential surface stays
single-rooted.

**Actuate credentials reuse `pull_credentials`.** The customer SDK API
key is stored in the same AES-256-GCM-encrypted `pull_credentials`
table used by ADR-011 (same master key, same nonce-per-record), keyed
by a fresh `cred_id` — not merged with the pull credential, so revoking
a grant revokes only its credential and vice versa. Plaintext is never
returned by any read path.

**Grants are per-cluster with an explicit action allowlist.**
`actuate_grants` rows map `cluster_id → cred_id + allowed_actions[] +
status(active|suspended)`. `POST /v1/actuate/clusters/{id}/invoke`
requires *some active grant* whose allowlist covers the requested
action; the allowlist is the operator's least-privilege knob (e.g.
grant `rollback.preview` only for read-only inspection, never a
mutating invoke). Unknown actions are rejected at grant time
(`ACTUATE_ACTION_UNKNOWN`).

**A fixed action registry maps names to wire calls.** The registry is
the single place the SDK's actuate surface is declared — new SDK
endpoints are opt-in grants, never implicit. `rollback.*` and
`transaction_rollback.*` require a `target`; `rollback.all` does not.

**Suspend is the kill switch.** `POST .../grants/{id}/suspend`
flips status in place; `resume` restores. `DELETE` deregisters the
grant *and* revokes its credential. Suspend/resume/revoke and every
invoke — allowed or denied — write a full `operator_audit` event
carrying `grant_id`, `cred_id`, action, target, upstream status, and
the deny reason. Denied invokes are audited with `denied: <reason>` so
the audit log is the complete record of every actuate decision.

## Consequences

- The blast radius of a compromised/stolen plane bootstrap token is
  bounded by the union of issued grants — there is no ambient ability
  to actuate a cluster that was never granted.
- Because invokes present the customer's own SDK API key, the
  customer-side action's own auth (and its own audit) sees the real
  caller; the plane is a governed conduit, not an impersonator.
- `rollback.all` is invocable but grants nothing extra over
  `rollback.record` unless an operator explicitly allowlists it.

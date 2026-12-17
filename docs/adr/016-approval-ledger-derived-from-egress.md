# ADR-016: Approval ledger derived from egress events

**Status:** Accepted (2026-12-16)

## Context

Spec §4.4 defines an **Approvals** surface in the console: an
expiry-ordered queue of dry-run approval grants with TTL countdowns —
the operator's view into which gated mutations agents have previewed
and which are about to lapse.

The SDK's approval model is *proof-of-preview*: a dry-run request
records a `request_fingerprint` grant with a TTL; a live mutation
carrying the same fingerprint is permitted. There is no remote
approve/deny step — grants are issued locally in the gateway, so the
plane never sees them as first-class objects unless the wire carries
them.

Two design options:

1. **Derive the ledger from egress events** — the SDK emits an
   `approval.granted` event when a dry-run grant lands, and threads
   `request_fingerprint` into `record.committed` payloads. The plane
   folds `ingest_events` into a ledger: granted → pending/consumed/
   expired.
2. **Store approvals plane-side as a new entity** — a remote
   approve/deny API with its own tables, auth surface, and lifecycle.

## Decision

**Option 1 — the ledger is derived, not stored.**

- **SDK emit:** `record_dry_run_approval` returns `expires_at`
  (previously discarded by the protocol wrapper); a successful dry-run
  appends an `approval.granted` egress event directly as
  `COMMIT_CONFIRMED` — the grant is a settled fact the moment the row
  lands, with no pending/commit lifecycle to guard. The payload
  carries `request_fingerprint`, `expires_at`, `action_name`,
  `method`, `path`, `actor_sub`.
- **Consumption correlation:** `_egress_event_payload` /
  `_egress_begin_commit` thread the fingerprint into
  `record.committed` payloads, so a consuming record and its grant
  join on `(org_id, request_fingerprint)` — no new correlation key.
- **Plane derivation:** `store.list_approvals` fetches
  `approval.granted` rows + consuming `record.committed` rows
  (`json_extract` on SQLite, `::jsonb` on PG), then shared Python
  folds them into expiry-ordered `ApprovalRow`s. `consumed` wins over
  `expired` — consumption is a historical fact, so a grant used inside
  its TTL reports `consumed` even when viewed after expiry.
- **Endpoint:** `GET /v1/approvals` follows the read-path contract —
  `require_read_key` (Bearer org key or session cookie), keys pin to
  their org binding, sessions see the tenant-wide queue and may narrow
  via `?org_id=`; `?state=` filters pending/consumed/expired;
  `ttl_remaining_seconds` is computed at render so TTLs are honest at
  read time.
- **Console:** the Approvals view renders expiry-ordered rows —
  dot-pill state, amber TTL under 120 s, expired rows struck through —
  under Govern, after Fleet (decaying objects get top billing, spec
  §4.4).

`approval.granted` is a new `kind` on the existing
`agent-sdk-egress/1` schema — additive and backward-compatible; older
planes ignore it, older SDKs simply produce an empty ledger.

### Explicitly not built

A remote **approve/deny API** (option 2) is deliberately out of
scope: the SDK's approval primitive is dry-run gating, not human
authorization — there is no approve/deny semantic to expose remotely
without changing the trust model (the plane would become an
authorization oracle for customer mutations). If a future contract
adds human-in-the-loop approval, it will be a new wire kind and a new
ADR, not a mutation of this one.

## Consequences

- The ledger is **exactly as honest as the wire** — a grant whose
  SDK never emitted (egress disabled, queue full) simply never
  appears. This matches the ingest path's fail-open posture; the
  console shows what the plane provably saw, not what it hoped for.
- No new tables, no migrations — the entire surface is a derivation
  over `ingest_events`, so it works identically on SQLite and PG and
  on any previously-ingested history that already carries the kinds.
- `record_dry_run_approval`'s return type change (`None` → `float`)
  ripples across the protocol + all four store impls (SQLite,
  in-memory, PG, Redis) and the async face — callers that ignored the
  return value are unaffected.
- The plane adds zero trust surface: `GET /v1/approvals` is a read
  endpoint under the existing read-key/session auth, org-pinned like
  every other read.

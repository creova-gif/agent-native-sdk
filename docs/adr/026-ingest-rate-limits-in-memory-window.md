# ADR-026: Per-org ingest rate limits — in-memory fixed window

**Status:** Accepted (2026-12-18)

## Context

Spec §7.6's abuse controls list per-org ingest rate limits alongside
the batch cap (≤500 events, shipped), the payload cap (5MB
`Content-Length`, shipped), and operator-login lockout (shipped,
ADR-013). The rate cap was the last unshipped item: without it a
compromised or misconfigured org key can flood the event store — a
single-tenant-quality failure that also distorts reconciliation
(ADR-025) for every other org.

## Decision

- **`PLANE_INGEST_RATE_PER_MIN`** (default 10 000 events/min, ≤0
  disables) caps admitted events per `org_id` in a fixed 60-second
  window. Overflow is a typed `429 INGEST_RATE_LIMITED` —
  `retryable: true` + `Retry-After` — which the egress sidecar already
  treats as back-off-and-resume (at-least-once, so the cap sheds load,
  it doesn't lose data).
- **Counter position matters:** the check runs *after* key auth,
  schema-major, batch-cap, and per-event org-scope validation, so a
  malformed or cross-org batch never consumes quota. It counts
  *arrivals* (`len(batch.events)`), not committed records — a deduped
  redelivery still cost the plane work.
- **In-memory `app.state.ingest_windows`**, a `dict[org_id, (window_start,
  count)]`. Correct and sufficient for the single-process self-host
  artifact that is the revenue track (D16/TD-3a); a multi-replica
  hosted deploy makes the cap per-replica — tightening that means
  moving the window into the store, documented inline and in the
  README.
- Router split: `_rate_check` + `_ingest_impl` helpers keep
  `create_ingest_router` under the C901 ceiling — structural only.

## Consequences

- No schema change, no store protocol change, no console surface —
  abuse posture is a wire contract (`429` + `Retry-After`), which is
  exactly what the sidecar already understands.
- Fixed-window boundary admits up to 2× the cap across a rollover —
  accepted: this is an abuse guard, not a billing meter (metered usage
  is the deduped ledger, ADR-025).
- Per-replica semantics on a hosted multi-replica deploy is the known
  honest gap; a store-backed window is the upgrade path.

## Alternatives considered

- **Store-backed sliding window (event-timestamp counts).** Rejected —
  every ingest would pay a `COUNT(*)` scan; the counter must be cheaper
  than the thing it guards.
- **Token bucket per org.** Rejected — fixed window is the smallest
  honest thing; boundary burst is tolerable for an abuse guard.

# ADR-007: Egress outbox sidecar (`sdk_egress_queue.db`)

- **Status:** Accepted
- **Owner:** Justin Mafie

## Context

EXP-A (hosted control plane) requires the SDK's first outbound data path:
committed mutation records must reach a plane ingestion API for fleet
visibility, audit export, and metered billing. The governing constraint
(autoplan eng review, CRITICAL 2) is that **egress can never fail or block
gateway request handling** — the record commit is the product; plane
delivery is best-effort infrastructure. A plane outage must degrade to a
bounded local buffer with an explicit reconciliation signal, never silent
revenue/data loss and never a request-path SPOF.

## Decision

Implement `agent_native_sdk.egress` — a SQLite WAL sidecar queue
(`sdk_egress_queue.db`) that works identically across all record-store
backends (SQLite/Postgres/Redis/InMemory):

- **Envelope** — every event carries a durable `event_uuid` generated
  independently of `idempotency_key` (never a phantom-key collision),
  `schema_version` (`agent-sdk-egress/1`), immutable `cluster_instance_id`
  (per-queue identity persisted in `egress_meta`, NOT the display
  `cluster_id` config), display `cluster_id` (D25, `"default"` fallback,
  expand-only column migration), `org_id`, backend-issued `record_seq`
  (filled at COMMIT_CONFIRMED), `occurred_at`, `kind`, `state`, and a
  metadata-only `payload` (no request/response bodies).
- **State machine** — `PENDING -> COMMIT_CONFIRMED -> FLUSHED` plus the
  `ABORTED` tombstone. PENDING is appended before the store commit;
  COMMIT_CONFIRMED only after the store reports success; ABORTED on
  failure. Transitions re-arm FLUSHED rows so late markers redeliver.
  The plane quarantines PENDING until the marker arrives or a bounded
  timeout elapses — it never infers absence.
- **Failure isolation** — every public append is best-effort: sidecar
  failure returns `None` and increments `append_lost_total`; the record
  commit proceeds regardless. Unusable sidecar paths degrade to
  no-egress at SDK construction rather than failing startup.
- **Capacity** — bounded (`max_pending`, default 50k unflushed rows).
  When full, new record events are dropped (stop-new, never drop-oldest)
  and a coalesced `gap.marker` event is emitted so the plane can
  reconcile billing under-counts.
- **Multi-worker** — `claim_batch(worker_id, fencing_token)` atomically
  leases deliverable rows; `ack_batch`/`release_batch` apply only while
  the caller holds the fencing token, so a stalled worker cannot mutate
  rows a newer claim owns. Delivery is at-least-once; the plane dedupes
  on `event_uuid`.
- **Reconcile** — `reconcile_pending(record_lookup, min_age_seconds)`
  resolves crash-orphaned PENDING rows at mount: `COMMITTED` records
  promote to COMMIT_CONFIRMED with `record_seq`; missing/`IN_FLIGHT`
  records become ABORTED tombstones.
- **Flush client** — `EgressClient` claims batches and POSTs them to a
  plane endpoint via an injectable transport; 2xx acks, anything else
  releases for retry.

The TypeScript mirror (`typescript/src/egress.ts`) implements the same
envelope, state machine, fencing, and gap-marker contract in-memory,
matching the TS registry's `in_memory` store tier.

## Alternatives Considered

- **Same-transaction enqueue inside the record store** — ideal (I-2) but
  requires per-backend store surgery (SQLite/PG share-tx feasible;
  Redis cannot). The sidecar's PENDING-first ordering + reconcile pass
  closes the same crash window with zero store-protocol changes; same-tx
  remains a possible future optimization for SQLite/PG deployments.
- **Redis-backed buffer** — disqualified: TTLs and `maxmemory` eviction
  cannot meet restart durability (review finding M6).
- **In-process queue only** — loses events on restart; rejected.
- **Synchronous plane POST on commit** — makes the plane a request-path
  SPOF; rejected by contract.

## Consequences & Failure Modes

- Egress adds one best-effort SQLite append + one post-commit `store.get`
  (for `record_seq`) per keyed mutation when `egress_db_path` is set;
  opt-in, off by default.
- Crash between PENDING append and commit leaves an orphan resolved by
  `reconcile_pending` at next mount (30s min-age guard avoids racing
  in-flight commits).
- Sidecar file loss loses only undelivered events — the record store
  remains authoritative; `gap.marker` + `append_lost_total` make loss
  observable, never silent.
- `cluster_instance_id` is immutable per sidecar file; a replaced file
  gets a new identity — correct, since the plane must distinguish queue
  instances.
- Metrics: `agent_egress_buffer_depth` (gauge), `agent_egress_flushed_total`,
  `agent_egress_dropped_total`, `agent_egress_append_lost_total` on
  `GET /mcp/metrics`.

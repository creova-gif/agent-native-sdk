# ADR-008: Atomic Postgres execution reservation via conditional upsert

## Status

Accepted — 2026-12 (landed with the multi-pod contention eval)

## Context

`PostgresIdempotencyStore.reserve_execution` was a check-then-act sequence:
SELECT the existing record, evaluate it, then `INSERT ... ON CONFLICT
(org_id, idempotency_key) DO UPDATE` — where the DO UPDATE clause
unconditionally overwrote the row. Under READ COMMITTED, two racing pods
both SELECT-see-nothing and both INSERT; the loser's conflict path
*overwrote the winner's IN_FLIGHT row with its own lease*, so every pod
believed it held the reservation. The multi-pod contention eval
(`run_contention_eval`, 8 barrier-synced connections) measured it
directly: 8 winners on one key — a double-execution violation.

The other backends were already atomic by construction: SQLite serializes
writers (BEGIN IMMEDIATE file lock), Redis reserves via a single Lua
script, InMemory holds a lock.

## Decision

Make the conflict update conditional:

```sql
ON CONFLICT (org_id, idempotency_key) DO UPDATE SET ...
WHERE agent_idempotency_records.status = 'IN_FLIGHT'
  AND agent_idempotency_records.expires_at <= :now
RETURNING seq
```

- Row returned → caller owns the lease (fresh insert or expired-lease
  reclaim).
- No row → a non-reclaimable record exists; refund the consumed dry-run
  approval (`_restore_approval_unlocked`, same tx), re-SELECT, evaluate to
  CONFLICT_IN_FLIGHT / CONFLICT_PAYLOAD / REPLAY / CONFLICT_ROLLED_BACK.
- Re-select returning nothing (row vanished between conflict and read)
  falls back to CONFLICT_IN_FLIGHT — safe, the caller retries.

## Consequences

- Exactly-once now holds under multi-pod contention on all four backends
  (measured: 1 winner / 7 conflicts / 8 replays / single record_seq).
- Expired-lease reclaim is preserved as the sole overwrite path.
- The contention lane is wired into the benchmark report, --check gate,
  and EvalReportCard (`multiworker_exactly_once`) so the guarantee is
  continuously re-measured, not just fixed once.
- Postgres `save_committed_record` keeps unconditional upsert — direct
  record writes are caller-authoritative by contract.

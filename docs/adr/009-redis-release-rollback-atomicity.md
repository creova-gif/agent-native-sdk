# ADR-009: Atomic Redis rollback-claim release via Lua compare-and-delete

## Status

Accepted — 2026-12 (landed with the rollback-claim contention eval)

## Context

`RedisIdempotencyStore.release_rollback_claims` was a two-round-trip
check-then-act: `GET` the claim key, compare the fencing token in Python,
then `DEL`. Between the check and the delete a fresh
`claim_rollback_batch` (atomic Lua `SET NX`) could write a new fencing
token — and the stale `DEL` would delete *that* claim, not the released
one. The claimant believes it holds rollback exclusivity while the claim
key is gone, so a second coordinator can claim and both act: a double
compensating side-effect — the exact failure mode the fencing contract
exists to prevent.

The window was one network round trip, so the contention eval's 40-iteration
release-vs-claim race measured 0 lost claims — the hazard was structural
(probabilistic), not measured failing like the ADR-008 blind upsert. The
other backends were already atomic by construction: SQLite/PG do the
compare inside a single conditional statement, InMemory holds the lock
through check+delete.

## Decision

Move the compare-and-delete into Lua:

```lua
if redis.call("GET", KEYS[1]) ~= ARGV[1] then
    return 0
end
return redis.call("DEL", KEYS[1])
```

The whole release is now one atomic script: a claim that lands first is
seen (mismatched token → no delete); a delete that lands first is seen by
the claim (`SET NX` succeeds legitimately). No interleaving can delete a
claim taken after the release began.

## Consequences

- `release_rollback_claims` returns the count actually deleted by the
  script — same contract, now race-safe.
- `run_rollback_contention_eval` keeps the release-vs-claim race as a
  continuous measurement of the phantom-claim invariant on all backends.

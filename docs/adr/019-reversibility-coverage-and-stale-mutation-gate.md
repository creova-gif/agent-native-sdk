# ADR-019: Reversibility-class coverage rollups and the §5.1 stale-data mutation gate

**Status:** Accepted (2026-12-18)

## Context

Two spec contracts close the loop on actuation safety:

1. **§5.2 reversibility-class rendering.** The console must show
   coverage *by class* — reversible / compensatable / irreversible —
   and is forbidden from collapsing it to a flat percentage. Until
   now the egress wire carried `action_name` but not the resolved
   class, so the plane had nothing honest to count.
2. **§5.1 stale-data mutation rule (D30).** When cluster data is
   stale — ingest lag beyond the expected cadence — mutation
   affordances must demand a fresh-read confirm round-trip rather
   than silently acting on a view that may have moved.

## Decision

### The SDK stamps the resolved class onto every record event

`_egress_event_payload` (Python) and `_egressBeginCommit`
(TypeScript) now include `reversibility` and `rollback_confidence`
in every `record.committed` payload. Both fields are the *resolved*
values — Python reads `ctx.spec.reversibility` /
`ctx.spec.rollback_confidence` (always populated at decoration
time); TS resolves the optional `ActionDefinition` fields through
the existing `actionReversibility` / `actionRollbackConfidence`
helpers, mirroring `decorators._resolve_reversibility` exactly:
explicit → `read_only` → `rollback_fn` presence, never defaulting
unknown to `reversible`. The schema stays `agent-sdk-egress/1` —
additive payload fields are backward-compatible; pre-change events
simply lack the field and count toward `unknown`.

### Coverage is a derived rollup, never stored per-cluster

`ClusterRow.reversibility_coverage` is a `dict[str, int]` computed
in `list_clusters` on both backends — SQLite `json_extract` /
Postgres `payload_json::jsonb->>'reversibility'` inside
`COUNT(*) FILTER` clauses over `kind='record.committed' AND
state='COMMIT_CONFIRMED'` events. No new table, no migration: the
count is a projection of the event log it summarizes. The
remainder of `committed_records` beyond the three classes is
implicitly `unknown` — rendered as `unknown N` by the console,
never silently dropped. `GET /v1/clusters` exposes the dict plus
`stale` and `ingest_lag_seconds`.

### Staleness is a server-side flag, the gate is a console confirm

`PLANE_FRESH_SECONDS` (default 900s) sets the ingest-cadence
budget. `_freshness` in `read.py` computes `ingest_lag_seconds`
from `MAX(occurred_at)` and flags `stale` when the lag exceeds it
(a cluster with no events is stale by definition). D30's "2× flush
interval" maps to the configured cadence here — the plane doesn't
see the SDK's flush interval on the wire, so the budget is the
operator-tunable approximation, documented as such.

The console gate lives at click time, not render time: `staleGate`
re-fetches `/v1/clusters` on every mutating actuate invoke
(`read_only === false` per `/v1/actuate/actions`) and, when the
target is stale, requires a second click within 30s — the
fresh-read confirm round-trip §5.1 mandates. Read-only invokes
(manifest.get, rollback.preview) are exempt: they mutate nothing.
Fleet cards and the drill header render `stale` as a pill and a
banner so the flag is visible before the operator reaches a
mutation affordance.

## Consequences

- **Honest by construction.** Coverage counts come from the wire
  payloads themselves; a cluster whose SDK predates the stamping
  reports `unknown`, not a fabricated class.
- **No schema migration.** Both SQL dialects read the payload blob
  they already store.
- **Additive wire fields.** Older planes ignore
  `reversibility`/`rollback_confidence`; older SDKs produce
  `unknown` coverage — degrading informatively, never wrongly.
- **The gate is UX, not auth.** A determined operator can still
  confirm through — §5.1 asks for a confirm round-trip on stale
  data, not a hard block (the spec's second option). Pull-grant
  enforcement remains the real authority check.
- **`fresh_seconds` is a proxy.** D30's literal "2× flush
  interval" isn't observable on the wire today; if flush cadence
  ever lands in the envelope, `PLANE_FRESH_SECONDS` becomes the
  fallback and the multiplier can tighten.

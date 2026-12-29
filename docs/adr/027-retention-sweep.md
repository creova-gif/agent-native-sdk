# ADR-027: Retention sweep — derived prunes at open + daily

**Status:** Accepted (2026-12-28)

## Context

Spec §7.2 sets retention windows: governance metadata 13 months
(configurable), operator audit log 24 months, audit exports immutable.
Nothing previously enforced either window — the event store and
operator audit table would grow without bound, and the spec's deletion
posture (bounded retention, no silent rows) was unimplemented.

## Decision

- **`prune_events(before)` / `prune_operator_audit(before)`** on the
  store protocol, both backends — timestamp-cutoff `DELETE`s keyed on
  `occurred_at`, matching `prune_sessions`' existing convention. They
  delete rows, they don't tombstone: the spec's "restore never
  resurrects deleted tenants" concern lives at the backup layer, and
  billing/audit *exports* already issued from those rows are immutable
  artifacts outside the tables.
- **`PLANE_RETENTION_DAYS` (default 395 ≈ 13mo)** and
  **`PLANE_AUDIT_RETENTION_DAYS` (default 731 ≈ 24mo)** — the spec's
  defaults, env-configurable; ≤0 disables that window's sweep.
- **A daily sweeper task in the app lifespan** — prunes once at open
  (so a cold start always lands retention) then every 24h. Same
  background-task posture as `PullPoller`: one asyncio task, cancel on
  shutdown, no new infrastructure. Env parsing moved into a frozen
  `_PlaneConfig` (`config_from_env`) — `create_app` was past the C901
  ceiling after the additions.
- **Deletes are honest, not reversible.** Retention is a spec-mandated
  data-lifecycle contract, not a bug guard; operators who want longer
  windows set the env vars, and quarantined/ingested history within the
  window is untouched — billing reconciliation (ADR-025) always sees
  the full in-window ledger.

## Consequences

- No schema change; two protocol methods + two SQL impls each.
- The sweep is coarse (whole-table cutoff DELETE) and cheap — both
  tables are `occurred_at`-indexed or small.
- Hosted multi-replica: every replica sweeps independently — DELETEs
  are idempotent, no coordination needed.

## Alternatives considered

- **Tombstone/soft-delete rows.** Rejected — spec says erasure for the
  retention path; tombstones add columns + read-path filtering for zero
  customer value.
- **Archive-then-delete into cold storage.** Deferred — export already
  exists for compliance artifacts; archiving inside the plane is a
  hosted-product feature, not self-host posture.

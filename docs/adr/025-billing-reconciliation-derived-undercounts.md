# ADR-025: Billing reconciliation — derived under-counts, never silent correction

**Status:** Accepted (2026-12-18)

## Context

Spec §7.7 requires a reconciliation pass that cross-checks what the
plane ingested against what it billed, so a dropped/gapped/quarantined
event is a *visible line item* rather than silent revenue drift.
§4.8/DD-4a already established that under-counts must surface to the
customer instead of being corrected quietly. Two honest primitives
already exist: `ingest_events` retains every event the plane saw
(including `gap.marker` kinds and quarantined `PENDING` rows), and
`billing/usage` meters `committed` records only. The gap between the
two — ingested-but-unmetered — is exactly the reconciliation delta.

## Decision

- **`GET /v1/billing/reconciliation`** (`?month=YYYY-MM`, defaults to
  the current UTC month) returns one row per org: `events_total`,
  `committed_records`, `gap_markers`, `pending_quarantined`,
  `under_count` (gap + quarantined), `expected_events`
  (`events_total + gap_markers` — a gap marker stands in for an event
  that never arrived), `discrepancy_ratio` (`under / expected`), and
  `flagged` at the spec's >0.5% threshold (returned as `threshold: 0.005`
  so the UI never hardcodes it). Same period-bound semantics as
  `/v1/billing/usage`; malformed months are 422 `USAGE_PERIOD_INVALID`.
- **Derived at read — no reconciliation job, no stored state.** Both
  backends compute the rollup in SQL (`SUM(CASE ...)` on SQLite,
  `FILTER (WHERE ...)` on Postgres). A scheduled job could double-count
  across a crash window or silently skip an org; a read-time rollup is
  trivially consistent with the usage view it cross-checks — the same
  derivation posture as dunning (ADR-023), approvals (ADR-016), and
  rotation overlap (ADR-024).
- **`billing_reconciliation` alert condition** fires when any org's
  trailing-24h under-count exceeds 0.5% — org-scoped (`org_id` set, so
  delete-org-data erasure is correct per ADR-017), deep-link →
  `billing`. The email/notification leg rides the existing webhook
  destinations; nothing new is stored.
- **Billing view renders a Reconciliation card** after the usage card —
  per-org table with gap/quarantine columns and a flagged-row warn
  style. The card states plainly that under-counts are line items,
  never silently corrected.

## Consequences

- `store.py` gains `billing_reconciliation` on the protocol + both
  impls; `models.py` gains `ReconRow`; `billing.py` splits route
  registration into helpers (ruff C901) — no behavioral change to
  existing endpoints.
- A customer comparing "events" vs "committed" on the usage card can
  now see *why* the numbers differ (gap markers, quarantined events)
  instead of suspecting metering loss.
- The 0.5% flag threshold is spec-fixed; changing it later is a spec
  revision, not config — keeping it a wire constant
  (`threshold: 0.005`) means the console and any API consumer read the
  same number.

## Alternatives considered

- **Nightly reconciliation job writing to a table.** Rejected — first
  job in the plane, crash-window double-count risk, and the data is
  already fully derivable.
- **Auto-crediting under-counts into the invoice.** Rejected by
  §4.8/DD-4a — under-counts are disclosed line items for the customer
  to resolve (re-push, drain quarantine), never silently corrected.

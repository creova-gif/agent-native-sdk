# ADR-020: Embedded diagnostics consumption via read-only actuate actions

**Status:** Accepted (2026-12-18)

## Context

§6.6 requires the plane to consume cluster-reported `/mcp/diagnostics`,
`/mcp/health`, and `/mcp/metrics`. For pull clusters the channel already
exists: actuate invokes are authenticated GET/POST calls into the
embedded SDK. Two read surfaces were missing — the actions in the
registry and a place to render the result.

## Decision

`cluster.health` → `GET /mcp/health` and `cluster.diagnostics` →
`GET /mcp/diagnostics` join `ACTUATE_ACTIONS` as target-less read-only
actions. They inherit every existing actuate property unchanged:
pull-registration required, `allowed_actions` grant scope, audited
invokes, the pull credential carried as Bearer (which is exactly what
`sdk._auth_org` expects on the diagnostics route).

The drill view renders an "Embedded diagnostics" card between the
health header and the pane tabs — pull-gated like the manifests pane —
fetching both actions lazily in parallel: gateway liveness (status,
version, mode, store backend, registered actions, uptime), tenant
counters (requests, dry-runs, replays, rollbacks, self-healed), and
`actions_by_reversibility` rendered per class per §5.2 — the
SDK-declared action coverage, complementing the event-derived
`reversibility_coverage` on the health header (declared actions vs.
observed records; both honest, neither flat-percent).

`cluster.*` actions are `read_only`, so they bypass the §5.1 stale
gate — the semantics are right: a diagnostics read on a stale cluster
is *more* useful, not dangerous.

## Consequences

- **Push clusters degrade informatively** — the card only renders when
  a pull registration exists; push topology is told to register pull
  (same posture as the manifests pane).
- **`/mcp/metrics` left out deliberately** — Prometheus text is a
  scrape format, not a pane render; the diagnostics JSON covers the
  same counters. If scrape federation ever lands it belongs server-side,
  not in the console.
- **Declared-vs-observed divergence is now visible** — a cluster that
  declares `compensatable` actions but emits unclassified records shows
  `comp 1` on the diagnostics card and `unknown N` on the header,
  which is exactly the drift §5.2 wants operators to see.

# ADR-018: Manifest actuate actions, plane audit export, and §5.9 context deep-links

**Status:** Accepted (2026-12-18)

## Context

Three remaining spec surfaces share one decision shape — the plane
exposes SDK-side capability through its own contract rather than
re-implementing it:

1. **§4.5 manifests pane.** Pull-mode clusters run an embedded SDK
   serving `/mcp/manifests/*` (EXP-E). The console needs a read path
   into that registry without a new wire.
2. **§4.6 third export tier.** The SDK already defines
   `agent-sdk-audit-export/1` — JSONL + SHA-256 checksum manifest,
   unsigned per D11. Operators need the same artifact from plane-held
   data (push clusters never served their own export).
3. **§5.9 embedded transition.** Deep links from plane to embedded
   console must carry record context (`?record=`/`?tx=`) so the
   operator lands on the specific object, not a generic page.

## Decision

### Manifest reads ride the actuate path as GET actions

`manifest.get` and `manifest.diff` join `ACTUATE_ACTIONS` as the
first non-rollback entries. They are ordinary actuate invocations —
pull-gated, grant-scoped (`allowed_actions`), audited — that resolve
to GET calls on the cluster's embedded SDK. `read_only` is derived
from `method == "GET"`, not a hand-maintained flag. The invoke body
gains an optional `query` map (`{"base": "1.0.0", "target": "2.0.0"}`)
URL-encoded onto the upstream path; `target` is confined to a single
safe path segment (`/` `?` `#` `..` rejected) so a manifest name
cannot become path injection.

Why actuate rather than a `/v1/manifests` proxy endpoint: the grant
model is the whole point — a manifest read against a customer
cluster is a privileged operation the org must have authorized and
the audit trail must record. A proxy endpoint would duplicate the
grant/audit machinery.

### The plane emits the SDK's own export contract

`GET /v1/records/export` streams `agent-sdk-audit-export/1` JSONL —
canonical sorted-key compact lines, `sha256(line + "\n")` per entry,
chain digest over the concatenated entry digests. Identical rules to
the SDK's `AuditExporter`, so **`verify_export_files` verifies
plane exports unchanged** — one integrity tool covers both origins.

Manifests are recorded in the operator audit trail
(`action=export.records`, `cluster_id=export_id`) rather than a new
table: the trail is already append-only, actor-stamped, and the
natural place "who exported what" must live. `/v1/exports` list/get
filter that trail. The stream hashes while yielding, so memory is
O(page), not O(export); ranges cap at `EXPORT_MAX_RANGE`.

### Context params are the transition contract

Plane-side deep links emit `{endpoint}/mcp/console?record=<key>`
(per-record ↗, pull-gated since only pull clusters have a reachable
endpoint). The embedded console reads `record`/`tx` at boot: filters
the timeline to the key and renders the location banner — "deep-linked
from the control plane" — so an operator crossing surfaces keeps
orientation (§5.9's real requirement: never a silent context switch).

## Consequences

- Read-only actuation is now a proven pattern: the same grant +
  audit machinery that gates `rollback.*` gates manifest reads.
- Export integrity is uniform across plane and SDK artifacts; an
  operator's offline verifier never branches on provenance.
- The embedded console grew a boot-time contract — `?record=`/`?tx=`
  are now wire, versioned with the console not the egress schema.
- `pull_clusters` list-key mismatch fixed (`drill()` read `clusters`;
  endpoint emits `pull_clusters`) — pull gating in the drill view was
  silently dead until browser-verified.

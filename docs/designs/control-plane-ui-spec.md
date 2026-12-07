# Control Plane UI Specification — AgentNativeSDK EXP-A (v2.0 rewrite)

- **Status:** Specification gate for T11b (D38). Supersedes the Phase-2 draft
  (stale Next.js spec for a different product — M7/D17).
- **Owner:** Justin Mafie
- **Topology:** EXP-A hosted + self-hostable control plane (`control-plane/`,
  D21) — separate ingestion API service (D20), Next.js 15 UI (D17), Postgres,
  dual-track billing (D16). Pull leg runs in customer VPC via the self-host
  artifact (D13).
- **Design system:** `DESIGN.md` (canonical tokens D33, keyboard map D34);
  embedded `/mcp/console` keeps `system-ui` as a documented zero-build
  constraint.
- **Governing decisions:** D12 (push primary + pull), D13 (self-hostable
  plane), D16 (dual-track billing), D17 (Next.js rewrite), D20 (separate
  ingestion API), D21 (`control-plane/` in-repo), D25–D38 (this spec).

---

## 1. Information architecture

```
Fleet (L0)                      ← zero-data state is first-class (§4.2)
 └─ Cluster (L1)                ← push | pull | self-host-pull topology badge
     └─ Org (L2)                ← cross-cluster filter dimension (D26)
         └─ Records (L3)        ← record_seq-ordered audit rows
```

Cross-cutting surfaces (not in the drill chain): **Approvals queue**
(top-level, TTL-ordered — D28), **Connect ceremony** (empty-fleet state +
post-onboarding re-run), **Billing** (two tracks — D32), **Settings**
(operator authn, alert destinations, pull credentials).

Org is a *filter*, not a navigation level: the same record/approval/buffer
data is reachable per-cluster (cluster → org → records) and fleet-wide
(org selector filters across clusters).

## 2. Topology model & pull-gated authority

Every cluster reports one of three data-path topologies (D12/D13):

| Topology | Data path | Mutation authority |
| :--- | :--- | :--- |
| `push` | SDK egress sidecar → plane ingestion API | **Read-only.** Rollback/replay controls disabled with tooltip + deep-link to the cluster's embedded `/mcp/console`. |
| `pull` (hosted-assist) | Plane pulls `GET /v1/records` from a customer-reachable endpoint | Full control when `control-actuate` scope is granted (default OFF). |
| `pull` (self-host) | Self-hosted plane in customer VPC pulls locally | Full control; license-gated. |

**Effective permission = min(role, topology).** A pull cluster with
`control-actuate` OFF renders mutation affordances disabled-with-tooltip
even for Owner role. Capability-asymmetry copy is explicit: *"push =
observe-only; pull = full control"* (gate DD-1a).

### 2.1 `pullRequired` affordance registry

Single enumerated registry — every gated control declares one entry:

```text
pullRequired: {
  control: "rollback_execute" | "rollback_preview_actuate" |
           "replay_request" | "approval_decide" | "key_revoke_remote",
  gated_behavior: "disabled+tooltip" | "hidden" | "readonly_render",
  role_floor: "operator" | "owner",
  fresh_read_required: true | false
}
```

One shared disabled-treatment component renders every gated control
(consistent tooltip + lock glyph + deep-link affordance where applicable).
Topology changes at runtime (push→pull key rotation, pull credential
revocation) flip affordances without reload via the cluster heartbeat.

## 3. Operator authentication contract (D36)

Server-side sessions; no long-lived bearer tokens in the browser.

| Surface | AuthN | Notes |
| :--- | :--- | :--- |
| Hosted plane | OIDC SSO — email + Google/GitHub now, SAML-ready | Sessions: HttpOnly+Secure+SameSite=Lax cookie, server-side store, idle 12h / absolute 7d. Email invites for first users; Owner bootstraps, invites Operator/Auditor. |
| Self-host plane | Local admin bootstrap (first-run credential) + optional OIDC | Same session contract; bootstrap credential single-use, forces rotation. |

RBAC roles: **Owner** (billing, keys, settings, all mutations),
**Operator** (approvals, rollback actuate, records), **Auditor**
(read-only everything, export). `AgentRuntime` remains an API-key role on
the SDK side, never a plane session role.

STRIDE coverage: `docs/THREAT_MODEL.md` §3 T-16..T-19 + asset A-08.

## 4. View inventory

Legend for state rows: every view specifies LOADING / EMPTY / ERROR /
PARTIAL / SUCCESS. PARTIAL means some data present but degraded (stale
ingest, partial export, mixed cluster health).

### 4.1 Login

- **First:** email/OIDC button group (hosted) or admin credential form
  (self-host bootstrap).
- **Second:** session-expired interstitial with return-URL preservation.
- **Third:** locked-out state after repeated failures (typed error, no
  user-enumeration copy).
- States: LOADING (spinner on OIDC redirect), ERROR (bad creds/SSO
  failure → generic copy + support link), SUCCESS → role-aware landing
  (Auditor → Fleet read-only; Owner/Operator → Fleet).

### 4.2 Connect ceremony — the empty-fleet state (D31, gate DD-3a)

**The ceremony IS the empty-fleet view** — auto-presented with the
fleet-grid skeleton rendered behind it. It becomes nav-accessible only
after ≥1 cluster exists (re-run for additional clusters).

Six steps:

1. **Topology picker** — push (default for SaaS-hosted customers) vs pull
   (self-host artifact download / endpoint URL). Copy states the
   capability asymmetry (§2).
2. **Org-key mint** — plane generates a per-org ingestion key shown
   **copy-once** with explicit "you cannot retrieve this again" warning.
   `X-Org-Id` binding rules stated inline, including `"default"` →
   ungrouped-org handling.
3. **Config snippet** — generated SDK config block. `cluster_id` (D25)
   written into the snippet at this step: **identity lives at the SDK;
   the plane name is a display label** (§6.4).
4. **Listening wait state** — live "waiting for first event" indicator
   with elapsed timer. **Dead-air contract:** after 60–120s with no first
   event → diagnostic checklist (env var set? `egress_db_path` configured?
   endpoint reachable? key valid?) + "send test event" affordance +
   skip-to-explore escape.
5. **First-event confirmation** — payoff beat: confirmation
   micro-interaction + immediate deep-link into that first record (§6.5).
6. **Name cluster** — display label only; `cluster_id` remains the wire
   identity.

States: LOADING (key mint), EMPTY (pre-first-event = the ceremony itself),
ERROR (key rejected → typed error + step-2 retry), PARTIAL (first event
received but fields unparseable → quarantine notice), SUCCESS (cluster
card animates into fleet grid).

Optional (gate DD-3a): **seeded demo cluster** — clearly labeled demo
data, never fabricated as real telemetry; dismissible.

### 4.3 Fleet Health (`/fleet`)

- **First:** cluster card grid — per-cluster health badge, last-ingest
  age, pending-approval count, buffer depth, topology badge.
- **Second:** fleet rollups — actions by reversibility class
  (`reversible | compensatable | irreversible` coverage — **never a flat
  "self-healed %"**, supersedes old wireframe), ingest lag distribution,
  open alerts.
- **Third:** alert feed with deep-links (§6.6).

**Zero-data Fleet state** is a first-class designed view (not an error):
empty grid + ceremony CTA + docs links.

States: LOADING skeleton grid while first ingest page loads; EMPTY =
zero-data view; ERROR = ingestion API unreachable (banner + last-known
data marked stale); PARTIAL = some clusters degraded (per-card badges,
never whole-page failure); SUCCESS = full grid.

**Badge precedence on fleet rows** (fixed order, multi-badge layout
allowed): TTL-expiring approvals (amber <120s) > buffer-saturated/breaker
> stale-ingest > offline.

### 4.4 Approvals queue (`/approvals`)

Top-level surface (D28) — decaying objects get top billing.

- **First:** expiry-ordered list — each row: action, org, cluster, TTL
  countdown (amber <120s), reversibility class badge.
- **Second:** row detail — payload diff preview (rollback-preview diff
  format §6.7), side-effect evidence, approve/deny controls
  (pull-gated where they actuate).
- **Third:** bulk triage for Auditor (export selection).

**Expired-at-click transition:** a row whose TTL lapses between render
and click flips to expired treatment in place (strikethrough + "expired"
badge — never silently removed), the action returns a typed
`APPROVAL_EXPIRED` error with copy, and the queue re-sorts.

States: LOADING skeleton rows; EMPTY "no pending approvals" + link to
records; ERROR ingest lag > threshold → stale banner + disabled mutate;
PARTIAL mixed org visibility (role-scoped rows hidden, count disclosed);
SUCCESS actionable rows.

**Mobile:** this is the mobile-critical surface (D35) — full responsive
pass, 44px touch targets, approve-before-TTL from a phone.

### 4.5 Cluster Detail (`/clusters/[id]`)

- **First:** health header — topology badge, last-ingest age, buffer
  state, open alerts, pull-credential status.
- **Second:** tabbed panes — Records / Approvals / Egress Buffer /
  Manifests / Settings-scoped.
- **Third:** per-pane drill (record detail, manifest diff, buffer event
  inspect).

**Pull-connectivity-loss mid-session (D27/D37):** when the pull
connection drops, the cluster badge flips to read-only/degraded, all
in-flight mutation affordances disable with tooltip, an alert fires, and
push-mode data continues rendering (last-known marked stale per D30).

States mirror Fleet rows; ERROR on pull auth failure → credential-status
pane with rotate/revoke CTAs (Owner only).

### 4.6 Records (`/clusters/[id]/orgs/[org]/records`)

`record_seq`-ordered audit rows (T4 `iter_records_range` lineage):

- **First:** seq-ordered table — seq, occurred_at, action, org, status,
  reversibility class, trace_id.
- **Second:** row expansion — request/response metadata (redacted-minimal
  by default; raw snapshots behind separate explicitly-authorized scope —
  pull-credential boundary §7.4), replay affordance (pull-gated).
- **Third:** export — JSONL manifest-signed export (T7) download.

States: LOADING cursor pagination; EMPTY per-org empty state; ERROR seq
range beyond watermark → typed `SEQ_RANGE_EXPIRED` with resume hint;
PARTIAL gap rows rendered as `gap.marker` entries (never interpolated);
SUCCESS rows.

### 4.7 Org Keys (`/settings/keys`)

- **First:** key list — prefix, org binding, scopes (`ingest-read` /
  `control-actuate`), created/last-used, status.
- **Second:** mint flow — scope picker with capability copy, copy-once
  secret display.
- **Third:** rotation & revocation — rotate-on-leave workflow, immediate
  revoke, customer-visible scope display (§7.4).

States: LOADING; EMPTY "no keys — run connect ceremony"; ERROR mint
failure; PARTIAL (revoked key still cached at edge → propagation notice);
SUCCESS.

### 4.8 Egress / Buffer + Reconcile (`/clusters/[id]/egress`)

The revenue-path surface (D29) — buffer states are first-class:

`filling → draining → saturated(gap_marker) → breaker-open → recovered`

- **First:** state banner + depth/max gauge + drop/append-lost counters.
- **Second:** event stream — `event_uuid`, kind (`record.committed` /
  `gap.marker`), state machine position, cluster_instance_id.
- **Third:** reconciliation view — under-count line items (gate DD-4a:
  customer-visible, honest, never silent correction) tied to billing.

States: LOADING; EMPTY "buffer empty — all events flushed"; ERROR
sidecar unreachable (cluster-reported); PARTIAL saturated-with-gap-marker
(reconciliation CTA); SUCCESS draining.

### 4.9 Billing — Flat track (`/billing/license`)

License-install ceremony (no Stripe, no phone-home — D16):

- **First:** license key entry + entitlement state
  (active / invalid / expired / grace).
- **Second:** seat/cluster entitlement usage vs license terms.
- **Third:** renewal/reminder state + deactivation path.

States: LOADING validation; EMPTY no license (track-select CTA); ERROR
invalid/expired → grace-window banner → documented downgrade behavior;
PARTIAL grace period; SUCCESS active.

### 4.10 Billing — Metered track (`/billing/usage`)

- **First:** usage meters — events ingested, active clusters, API calls —
  mapped to tier pricing ($149–499/mo bands).
- **Second:** invoice history + Stripe webhook status.
- **Third:** dunning journey (§6.8).

**Metered-egress degraded state:** when customer-side billing egress fails
→ grace window banner → documented entitlement behavior (never silent
throttle).

States: LOADING meter fetch; EMPTY free-tier zero usage; ERROR webhook
failure surfaced honestly; PARTIAL delayed meter ("as of Ns ago");
SUCCESS current period.

### 4.11 Settings (`/settings`)

Operator profile/session, alert destinations (D37 — §7.3 SSRF rules),
data-residency display, audit-log export of operator actions, danger zone
(delete tenant data per §7.2).

## 5. Cross-cutting interaction contracts

### 5.1 Freshness contract (D30)

- Per-cluster **"last ingest Ns ago"** on every surface that renders
  cluster data.
- Approval rows carry `expires_at` **in the event payload** — countdowns
  render from payload, not local-clock guesses.
- Stale banner when ingest lag > 2× the cluster's flush interval.
- **Stale-data mutation rule:** mutation affordances require a
  fresh-read confirm round-trip (re-fetch on actuation) or are blocked
  when last-ingest exceeds the D30 threshold.

### 5.2 Reversibility-class rendering (contract, not decoration)

Every preview, record, plan-delta, and KPI surface renders
`reversible | compensatable | irreversible` + `rollback_confidence` per
action. Fleet/diagnostics rollups report **coverage by class** — a flat
"self-healed %" or "100% rollback" claim is a spec violation (supersedes
the Phase-2 wireframe KPI).

### 5.3 Alert → deep-link triage (D37)

Every alert resolves to the specific cluster + surface:

| Condition | Destination |
| :--- | :--- |
| `gap_marker` / buffer >80% / breaker open | Cluster → Egress Buffer view |
| Approval TTL <120s | Approvals queue filtered to that org+cluster |
| Cluster offline / pull loss | Cluster Detail health pane |
| Delegation-claim spike | Cluster → Records filtered by `delegation_policy` |
| Billing egress failure | Billing metered view |

Alert delivery: email + webhook destinations (operator-configured).
Webhook SSRF rules in §7.3.

### 5.4 `cluster_id` identity contract (D25)

- `cluster_id` is written into the SDK config at ceremony step 3; the
  plane-side name is display-only.
- Identity is **immutable per egress sidecar file**
  (`cluster_instance_id` is the per-queue UUID; `cluster_id` is the
  operator-assigned display identity — both on the wire).
- Multiple clusters reporting `cluster_id="default"` render an
  **ungrouped warning state** prompting rename-at-source — never silently
  merged.

### 5.5 First-event confirmation payoff beat

On first event: micro-interaction (cluster card materializes in grid) +
immediate deep-link into that first record. This is the "they thought of
that" moment — the governance data sells itself.

### 5.6 Rollback-preview diff format

Side-by-side JSON for structured snapshots; **field-level table**
(fallback for non-JSON or oversized snapshots — renders key/value rows
with redaction applied). Diff is computed plane-side from
`pre_state_snapshot` vs proposed payload; non-JSON snapshots degrade to
the table view with a "non-JSON snapshot" badge.

### 5.7 PERSUADE track-selection content spec

Track selection appears **late in the ceremony** (gate DD-2a) — after
first cluster connect + first rollback preview, before paywall:

- Named objections addressed inline: "will this phone home?" (flat =
  no), "can I self-host?" (yes, D13), "what if I outgrow it?" (metered
  upgrade path).
- Proof: link to published benchmark table + EvalReportCard artifact.
- Risk reversal: 14-day metered trial, flat license annual with
  documented refund window.
- Tier→track mapping: $149/mo starter-metered, $299/mo growth-metered,
  $499/mo scale-metered; flat annual license priced per cluster-band
  (final pricing is a billing-config value, not hardcoded in UI).

### 5.8 Dunning journey

Failed payment → retry (Stripe Smart Retries) → **grace window (14d,
banner + email)** → downgrade to read-only ingest (control-actuate
suspended, data retained) → **data-retention behavior per M10**: tenant
data retained 90d post-cancellation, then deletion per §7.2; export
available throughout grace + retention.

### 5.9 Plane ↔ embedded-console context transition

Deep links from plane → cluster's embedded `/mcp/console` carry record
context (`?record=<key>` / `?tx=<id>`) and render a location banner —
"you're viewing this cluster's embedded console" — across the D33 font
fork (plane Plex Sans/Mono vs console system-ui).

### 5.10 Keyboard map (D34 — spec canonical)

| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Cmd+K` | Global | Command palette — clusters, orgs, records, trace_ids |
| `J` / `K` | Lists | Row navigation |
| `Enter` | Detail | Open / act on selection (mutation variants pull-gated) |
| `Cmd+Z` | Detail | Rollback preview (actuate pull-gated; preview always available) |
| `/` | Tables | Filter focus |
| `Esc` | Global | Close modal/drawer |

Embedded console keeps its `R`/`/` subset — documented divergence, not
drift. Enter + Cmd+Z actuate variants render disabled-with-tooltip on
push clusters and pull-credential-OFF clusters.

### 5.11 Accessibility & responsive (D35)

- WCAG 2.1 AA inherited from console test bar: keyboard nav through all
  tables, ARIA on status badges, non-color signal on every health badge
  (icon + text, never color alone).
- 44px touch targets on all interactive elements (console's 40px is the
  documented gap the plane meets).
- Responsive: Approvals queue + Billing/Settings get the full mobile
  pass; Fleet/Records/Cluster Detail are desktop-primary with graceful
  degradation (cards stack, tables → card lists under 768px).

## 6. Data contracts

### 6.1 Ingestion (push path)

`POST /v1/ingest/events` on the ingestion API — accepts
`EgressFlushPayload` batches:

```json
{
  "schema_version": "agent-sdk-egress/1",
  "cluster_instance_id": "<uuid>",
  "batch_id": "<uuid>",
  "events": [ { "event_uuid": "...", "kind": "record.committed",
                "state": "COMMIT_CONFIRMED", "org_id": "...",
                "cluster_id": "prod-us-east", "idempotency_key": "...",
                "record_seq": 1042, "occurred_at": "...", "payload": {} } ]
}
```

Auth: per-org ingestion key (`ingest-write` scope). Replay protection:
`event_uuid` dedupe (at-least-once delivery contract); `batch_id` for
dispatch tracing. PENDING-state events are **quarantined** until the
COMMIT_CONFIRMED marker arrives or a bounded timeout elapses — the plane
never infers absence (T8 contract).

### 6.2 Pull path

`GET /v1/records?org_id=<org>&since_seq=<n>&limit=<n>` on the customer's
self-hosted (or reachable) plane instance — watermark resumes across
`record_seq` gaps; redacted-minimal envelope by default (§7.4).

### 6.3 Control-actuate scope

`POST /mcp/rollback/{key}` and `POST /mcp/transactions/{tx}/rollback`
against the customer endpoint — **separate credential scope**
(`control-actuate`), default OFF, opt-in per cluster, per-action
allowlist, complete audit events, customer kill switch. See §7.4 for the
full boundary spec.

### 6.4 Egress envelope versioning & compatibility policy (required deliverable c)

- `schema_version` (`agent-sdk-egress/1`) is **mandatory** on every event
  and every flush payload.
- **Forward compat:** unknown envelope fields are preserved-but-ignored
  by consumers; new optional fields may be added in minor revisions
  (`/1` → `/1.1`) without consumer changes.
- **Backward compat:** consumers must accept `schema_version` majors
  they declare support for; the plane rejects unknown majors with a typed
  `SCHEMA_VERSION_UNSUPPORTED` error (never silent drop).
- **Deprecation:** a schema major is deprecated ≥2 minor releases before
  removal; deprecation is announced via the manifest endpoint and
  `Sunset`/`Deprecation` HTTP headers; SDK emits a warning metric
  (`egress_schema_deprecated`) when configured for a deprecated version.
- **Migration:** SDK-side migration is config-only (`schema_version`
  emitted from `EGRESS_SCHEMA_VERSION` constant); plane-side migrations
  are expand-contract per §7.5.

### 6.5 Operator session & audit

Every operator mutation (key mint/revoke, pull-credential grant, billing
change, tenant delete, alert-destination change) writes an audit event —
actor, role, target, timestamp, request_id — visible in Settings audit
log and exportable. Operator actions are never attributed to tenant
identity; tenant-facing audit remains the SDK record stream.

### 6.6 Health & diagnostics consumption

Plane reads cluster-reported `/mcp/diagnostics`, `/mcp/health`,
`/mcp/metrics` (push clusters via ingest events carrying diagnostics
payloads; pull clusters via authenticated read). Diagnostics payloads
include `actions_by_reversibility` coverage — rendered by class (§5.2).

## 7. Security & operations specification (required deliverable b)

### 7.1 Data inventory & classification

| Data class | Examples | Plane storage | Classification |
| :--- | :--- | :--- | :--- |
| Governance metadata | action names, statuses, seq, timestamps, org/cluster ids | Postgres | Confidential-Internal |
| Redacted snapshots | `pre_state_snapshot` post-`redact_sensitive_data` | Postgres | Confidential-Internal |
| Raw payloads/snapshots | unredacted request/response bodies | **Not stored by default** — pull-scope-gated ephemeral or customer-VPC only | Restricted |
| Operator credentials | session tokens, OIDC claims | Session store (hashed) | Secret |
| Tenant keys | org ingestion keys, pull credentials | Hashed-at-rest (§7.4) | Secret |
| Billing data | meters, invoices, license entitlements | Postgres + Stripe | Confidential-Internal |
| Alert destinations | email/webhook URLs | Postgres (encrypted at rest) | Confidential-Internal |

### 7.2 Controller / processor roles, retention, residency, deletion

- **Hosted plane:** vendor is **processor**; customer is **controller**.
  DPA required before design-partner onboarding (M10).
- **Retention:** governance metadata 13 months default (configurable);
  audit exports immutable once issued; operator audit log 24 months.
- **Residency:** region-pinned deployment option (US/EU) — metadata
  residency only; raw snapshots never leave customer VPC unless the
  explicitly-authorized raw scope is granted.
- **Tenant deletion:** Settings danger zone → 30-day soft-delete grace →
  cryptographic erasure of tenant rows + key material; Stripe subscription
  cancelled separately; deletion receipts audit-logged.
- **Backup/restore:** Postgres PITR (daily snapshots + WAL); tenant-scoped
  restore tested quarterly; restore never resurrects deleted tenants
  (tombstone check).

### 7.3 Alert webhook SSRF rules (D37)

- `https://` only; block RFC1918, loopback, link-local, multicast,
  unspecified ranges — **unless** the self-host flag
  `ALLOW_PRIVATE_WEBHOOKS=true` is set (customer-VPC deployments).
- DNS resolve-check at registration AND at send time (rebind defense —
  same pinned-connect pattern as JWKS T0).
- Bounded retry: 3 attempts, exponential backoff; dedup identical
  alert+destination within 5min.
- Destination add/change/remove is audit-logged and Owner-only.

### 7.4 Pull-credential boundary spec (eng H9 — required)

The `control-actuate` credential is a **high-value bearer credential** —
it can trigger destructive compensating rollbacks inside the customer
VPC:

- **Storage:** hashed-at-rest (SHA-256 + per-tenant salt) or KMS-encrypted;
  plaintext shown copy-once at mint, never retrievable again.
- **Rotation:** rotate-on-leave workflow — departing operators' grants
  revoked; credentials support scheduled rotation with overlap window.
- **Scope visibility:** effective scope displayed on every credential row
  and in the cluster health pane — customer always sees what the plane
  can do.
- **Default posture:** `control-actuate` OFF by default; per-action
  allowlist (e.g. rollback-preview allowed, rollback-execute requires
  explicit opt-in); every actuate call writes a complete audit event
  (actor, credential id, action, target record, timestamp, result).
- **Kill switch:** customer-side revocation endpoint + plane-side
  suspend; revocation propagates <60s; in-flight actuate calls complete
  or abort cleanly (never half-applied).
- **Pull envelope minimization:** `ingest-read` returns a
  **redacted-minimal** envelope by default (metadata + redacted
  snapshots); raw request/response bodies require a separate
  explicitly-authorized `raw-snapshot` scope, per-org opt-in, audit-logged
  on every access.

### 7.5 Plane schema & migration lifecycle

- Postgres schema owned by the ingestion service; migrations are
  expand-contract (additive columns/tables → backfill → contract in next
  release); every migration ships with a rollback note.
- Schema version stamped on every ingest batch; mismatched majors
  rejected typed (§6.4).
- Self-host artifact pins a schema version range; upgrade path documented
  per minor.

### 7.6 SLOs, on-call, abuse

- Ingestion API SLO: 99.9% availability, p95 ingest latency <500ms,
  zero acknowledged-event loss (at-least-once + dedupe).
- Pull read SLO: p95 <2s per page (customer-VPC dependent — reported,
  not guaranteed).
- On-call: plane alerts route to operator email + webhook (§5.3);
  self-host customers own their plane's on-call (documented).
- Abuse: per-org ingest rate limits, batch size caps (≤500 events),
  payload size caps; credential-stuffing protection on operator login
  (progressive delay + lockout).

### 7.7 Billing reconciliation

- Metered usage derives from **ingested events** (deduped on
  `event_uuid`) — under-counts are customer-visible reconciliation line
  items (§4.8, gate DD-4a), never silently corrected.
- Stripe webhooks: raw-body signature verification, 300s timestamp
  tolerance, event-id dedupe (standard Stripe contract).
- Reconciliation job: daily ingest-vs-metered cross-check; discrepancies
  >0.5% alert operators.
- Flat license: offline-validatable signed license key (no phone-home);
  grace 14d on expiry; tamper evidence via key signature.

### 7.8 Incident & disclosure

- Operator-facing status page (hosted) + in-app banner for degraded
  ingest.
- Customer notification: ingest outage >15min → email affected orgs;
  security incident → disclosure per DPA terms within 72h.
- Self-host: incidents are customer-managed; plane ships runbook
  templates.

## 8. Competitive matrix (required deliverable a — T11a input)

Field check 2026-11-30 (autoplan Layer-2 correction): adjacent primitives
exist — differentiation is the in-SDK zero-dep posture + open contract.

| Product | Deployment | Integration depth | Reversibility semantics | Pricing/topology | SIEM/audit | Delegated identity |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **AgentNativeSDK plane (this spec)** | Self-host artifact + hosted option | In-process SDK, zero added deps, FastAPI/Pydantic-native | Dry-run + LIFO rollback + reversibility classes + open wire contract | Flat license OR metered; self-host in customer VPC | JSONL export + checksum manifests + operator audit | Verify-only delegated claims (EXP-B); OBO deferred |
| Saga Gateway | Hosted gateway | Proxy/gateway layer | Deterministic dry-runs + guaranteed rollbacks (claimed) | Hosted SaaS | Audit log (scope?) | N/A |
| ChronoMCP | Hosted/edge | MCP proxy | Impact preview + approval + rollback + tamper-evident audit | Hosted | Tamper-evident ledger | Partial |
| Reversi | Library/SDK | Tool manifests + saga rollback + hash-chained ledger | Saga rollback semantics | OSS/hosted | Hash-chained ledger | N/A |
| ForgeCrux | Gateway | Dry-run/shadow + policy | Preview/policy gates | Hosted | Policy audit | N/A |
| Okta Agent Gateway / Auth0 / Solo | Hosted IdP-adjacent | Identity proxy | N/A (identity, not reversibility) | Enterprise SaaS | SIEM integrations | **More complete** (full OBO/delegation) |

**Honest positioning:** we do not claim unique rollback — the moat is
owning the SDK-side safety contract, zero-added-dependency self-host
posture, typed self-healing errors, and offline operation. The plane
monetizes fleet visibility + audit + billing, not a novel rollback claim.

## 9. Report-card artifact format (EXP-F handoff)

Decision: **self-contained HTML** (provisional default confirmed) +
canonical JSON. Shipped in T10.5 as `agent-sdk-eval-report/1` —
quantized dimension scores, Wilson CIs, methodology, provenance,
failure modes, `INCOMPLETE` on crash. The plane's PERSUADE surfaces link
to this artifact as proof; format changes require a schema-version bump
and this spec's §5.7 update.

## 10. Amended state map (coverage checklist)

| Surface | LOADING | EMPTY | ERROR | SUCCESS | PARTIAL |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Login | spinner | n/a | bad creds/SSO | session | locked-out |
| Connect ceremony | key mint | pre-first-event | key rejected | cluster named | unparseable event |
| Fleet | skeleton | zero-data view | ingest unreachable | grid | degraded badges |
| Approvals | skeleton | none pending | ingest lag stale | actionable | role-scoped hidden |
| Cluster Detail | pane skeleton | no records yet | pull auth fail | tabs | pull-loss readonly |
| Records | cursor page | org empty | seq expired | rows | gap markers |
| Org Keys | list load | none issued | mint fail | keys | revoked propagating |
| Egress Buffer | gauge load | empty queue | sidecar unreachable | draining | saturated+gap |
| Billing flat | license check | no license | invalid/expired | active | grace window |
| Billing metered | meter fetch | free tier | webhook fail | invoice | egress degraded |
| Settings | profile load | n/a | save fail | saved | audit export pending |

## 11. User flow diagram

```text
Install SDK → GET /mcp/health 200 → (opt-in egress_db_path)
     │
     ▼
Hosted: Login (OIDC) ──→ Fleet = EMPTY → Connect ceremony
Self-host: admin bootstrap → same ceremony (pull default)
     │
     ├─ Step1 topology → Step2 key mint (copy-once) → Step3 config
     │   (cluster_id written) → Step4 listening (dead-air@60-120s
     │   → checklist + test event + skip) → Step5 first-event payoff
     │   → Step6 name cluster → card joins Fleet grid
     │
     ▼
Fleet Health ← alerts deep-link → Approvals queue (TTL countdowns,
expired-at-click) ← Cluster Detail → Records (seq order, gap markers,
redacted-minimal) → Egress Buffer (under-count reconciliation)
     │
     ├─ PERSUADE late-ceremony: track select → Billing flat|metered
     │   → dunning journey documented
     │
     └─ Settings: keys/credentials (control-actuate default OFF,
         kill switch), alert destinations (SSRF-guarded), audit log,
         tenant delete (30d grace → crypto-erasure)
```

## 12. Out of scope (explicit)

- T11b implementation (demand-gated per TD-2a).
- Plane-side heal analytics (consumes egress stream later).
- MCP `2026-07-28` manifest negotiation.
- Marketplace / fleet config push / remote kill-switch (egress envelope
  is the primitive; productization deferred).

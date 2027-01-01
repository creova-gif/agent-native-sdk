# TODOS

Deferred engineering items tracked after `v0.4.0` (`ADR-005`, `ADR-006`) and the
approved v0.4 expansion plan (`docs/designs/ceo-and-eng-review-plan.md`,
autoplan run `main-autoplan-20261130-103048`). Accepted deferrals are removed;
what remains is genuinely deferred, demand-gated, or pending owner opt-in.

## Demand-Gated Platform Work

### Hosted Control Plane & Billing (EXP-A / T11)

- **What:** Multi-cluster browser Control Plane (`control-plane/` — ingestion API
  + Next.js UI + Postgres) and billing. **T11b.1 ingestion spine landed
  (2026-12):** `agent-native-control-plane` distribution — ingest events
  endpoint (key auth, schema gate, dedupe, PENDING quarantine), org-key
  admin, Fleet/Org/Records read path, SQLite+PG stores (ADR-010). **T11b.2 pull leg landed
  (2026-12):** PullPoller federates customer-plane `/v1/records` with
  forward-only watermarks + AES-GCM pull credentials + suspend/deregister
  admin (ADR-011). **T11b.3 control-actuate landed (2026-12):** per-cluster
  invoke grants with action allowlist over the SDK `/mcp` actuate
  surface, encrypted customer-key storage, suspend/resume/revoke, full
  invoke audit (ADR-012). **T11b.4/.5 landed (2026-12):** operator
  sessions + RBAC (D36 — bootstrap/login/lockout/idle+absolute expiry,
  must_rotate, owner-only team admin; ADR-013) and the zero-build
  `/console` shell over all read/actuate surfaces (ADR-014), plus
  Dockerfile + compose self-host packaging. **T11b.6 dual-track
  billing landed (2026-12):** offline Ed25519 license keys
  (install/get/uninstall, grace states, verify-only public key —
  no phone-home, per TD-3a primary track) + event-derived monthly
  usage rollup + signed Stripe webhook ingress with replay dedupe
  (ADR-015); owner-only console Billing view. **T11b.7 approval
  ledger landed (2026-12):** `approval.granted` egress kind +
  `request_fingerprint` correlation on `record.committed`;
  `GET /v1/approvals` derives pending/consumed/expired from
  `ingest_events` (consumed wins over expired); console Approvals
  view — expiry-ordered TTL countdowns (ADR-016). **EXP-A server
  surface complete.** **T11b.8 alert system landed (2026-12):**
  derived alerts (`alerts` table, dedup-keyed upserts over gap
  markers/quarantine/approval-TTL/pull-loss/stale/billing-failure),
  SSRF-guarded webhook destinations (https-only, resolve-at-register
  + re-resolve-at-send, `ALLOW_PRIVATE_WEBHOOKS` VPC opt-out),
  owner-only destination CRUD + org-scoped danger-zone deletion with
  `tenant.delete` audit receipt, and the console Alerts triage +
  Settings views (ADR-017). **T11b.9 manifests + export + context
  links landed (2026-12):** `manifest.get`/`manifest.diff` read-only
  actuate actions (pull-gated, grant-scoped, query-param pass-through,
  path-injection-proof target), `GET /v1/records/export` streaming
  `agent-sdk-audit-export/1` JSONL + checksum manifests via the
  operator audit trail (`/v1/exports` registry), the cluster-drill
  manifests pane, and §5.9 `?record=`/`?tx=` context deep-links into
  the embedded console (location banner + timeline filter, ADR-018).
  **T11b.10 reversibility coverage + stale gate landed (2026-12):**
  `reversibility`/`rollback_confidence` stamped on `record.committed`
  payloads (both SDK mirrors), per-class coverage rollup on
  `GET /v1/clusters` (`COUNT(*) FILTER` over payload, no migration),
  `stale` + `ingest_lag_seconds` from `PLANE_FRESH_SECONDS`
  (§5.1/D30), fleet/drill coverage rendering (never a flat %), and a
  click-time fresh-read confirm on mutating actuate invokes
  (ADR-019). **T11b.11 diagnostics consumption landed (2026-12):**
  `cluster.health`/`cluster.diagnostics` read-only actuate actions →
  `/mcp/health`+`/mcp/diagnostics`; pull-gated "Embedded diagnostics"
  card on cluster drill (gateway liveness, tenant counters,
  actions_by_reversibility by class, §6.6/§5.2, ADR-020).
  **T11b.12 accessibility/responsive landed (2026-12):** 44px touch
  targets, focus-visible outlines, @media ≤768px collapse (sidebar
  strip + labelled table card-lists via data-label observer),
  aria-hidden decorators, #app live-region removed (§5.11/D35,
  ADR-021). **T11b.13 PERSUADE track selection landed (2026-12):**
  `GET /v1/billing/tracks` config-priced options (metered tiers, flat
  cluster-bands, trial/refund windows, proof URLs — all env); Billing
  view renders "Choose a track" pre-paywall with inline objections +
  risk reversal (§5.7/DD-2a, ADR-022).
  **T11b.14 dunning journey landed (2026-12):** Stripe metadata.org_id
  binding; derived grace(14d)/suspension; GET /v1/billing/dunning; 403
  ORG_SUSPENDED on actuate invokes; Billing banners w/ 90d retention
  (§5.8, ADR-023). **T11b.15 §7.4/§7.8 landed (2026-12):**
  effective actuate scope in the cluster health pane; degraded-health
  role=alert banner app-wide. **T11b.16 §7.4 rotation landed
  (2026-12):** actuate grant rotation with derived overlap window +
  rotate-on-leave `revoke-all` (ADR-024). **T11b.17 §7.7
  reconciliation landed (2026-12):** GET /v1/billing/reconciliation
  derived ingest-vs-metered cross-check (gap+quarantine under-counts
  disclosed, >0.5% flag, threshold on the wire); billing_reconciliation
  alert on trailing-24h discrepancy → billing deep-link; Billing-view
  card (ADR-025). **T11b.18 §7.6 abuse set closed (2026-12):**
  PLANE_INGEST_RATE_PER_MIN per-org ingest cap (typed 429 +
  Retry-After, post-validation admission counting, in-memory fixed
  window — per-replica caveat documented) completing batch/payload
  caps + login lockout (ADR-026). **T11b.19 §7.2 retention
  landed (2026-12):** prune_events/prune_operator_audit cutoff
  deletes (13mo governance / 24mo audit defaults, env-configurable),
  lifespan sweeper at open + daily; _PlaneConfig env parsing
  extracted (ADR-027). **T11b.20 §7.8 incident & disclosure
  landed (2026-12):** `ingest_outage` alert condition at the spec's
  15-minute customer-notification threshold; `mailto:` alert
  destinations delivered via `PLANE_SMTP_*` (stdlib smtplib off the
  event loop, channel disabled when unconfigured); `GET /status` +
  `GET /v1/status` public coarse component rollup; self-host runbook
  templates under `control-plane/runbooks/` (INCIDENT/INGEST_OUTAGE/
  NOTIFY_INGEST_OUTAGE/SECURITY_INCIDENT/NOTIFY_SECURITY). Residual
  for the hosted half: org-contact capture (orgs carry no contact
  email today — mailto destinations are operator-configured) and a
  hosted deployment to point the status page at. **T11b.21 Paper
  brand-kit consoles landed (2026-12):** embedded `/mcp/console`
  rebuilt as the kit's six light-register panels (tool manifest
  explorer, dry-run diff, error contract + `ansdk doctor` checks,
  metrics/observability with live Prometheus exposition, tenancy &
  rate limits, llms.txt view); plane console gained the dark
  a149-style transaction-detail card (commit-order actions table,
  LIFO rollback rail, irreversible-effects callout) driven through
  the real actuate relay. Brand fonts ship in the wheel behind
  whitelisted same-origin `/mcp/fonts/{name}` + `/console/fonts/`
  routes; diagnostics response exposes limiter config + burst headroom;
  `TenantRateLimiter.peek` added for read-only usage display.
  **T11b.22 backlog sweep landed (2026-12):** all five opt-in delights
  shipped (`since_seq` cursor on `/mcp/records`, llms.txt
  rollback-preview contract docs, `transaction_id` echo on error
  envelopes, per-action `rate_limit_rps`/`rate_limit_burst` overrides on
  HTTP + RPC paths, `scripts/release_check.py` + tag-triggered
  `publish.yml`); org-contact capture (`contact_email` on org records +
  `set_org_contact` write path, both stores); public
  `POST /v1/pilot-requests` intake (rate-limited, CORS-scoped to the
  site origin via `PLANE_PILOT_*`) + admin list + site CTA form; XG-0
  docs page (`site/docs.html`); and the P3 slice — JWKS extras
  (rotation-overlap window, Cache-Control honoring, per-issuer fetch
  budget) + optional HMAC-SHA256 signed export manifests on both SDK
  (`audit_signing_key`) and plane (`PLANE_AUDIT_SIGNING_KEY`).
  **Demand-gated
  per gate TD-2a (2026-11-30):** T11b build proceeds on the narrower-MVP-slice
  release condition per owner direction. **T11a spec gates
  landed (2026-12-01):** `control-plane-ui-spec.md` rewritten for EXP-A
  (Fleet→Cluster→Org→Records IA, connect ceremony, pull-gated affordance
  registry, D25–D38 contracts, competitive matrix, security/ops spec,
  `agent-sdk-egress/1` versioning policy); `DESIGN.md` design-system
  section (9-token palette, D33 font fork, D34 keyboard map, badge
  vocabulary); THREAT_MODEL operator-authn rows T-16..T-19 + asset A-08.
- **Revenue wedge per gate TD-3a:** self-host flat license is the primary
  billing track (ships with Helm/container); hosted metered is secondary
  pending demand.
- **Context:** All gateway data contracts (`GET /mcp/health`,
  `/mcp/diagnostics`, `/mcp/metrics`, `/mcp/records`, `/mcp/approvals`,
  `/mcp/tools.json`, `POST /mcp/rpc`, rollback preview/execute endpoints),
  `PostgresIdempotencyStore` / `RedisIdempotencyStore`, `JWTVerifier`, and the
  TypeScript `createFetchHandler()` already ship. The reversibility wire
  contract (`reversibility`, `rollback_confidence`, `external_side_effect`)
  landed in T0.7 as the open contract the plane consumes.
- **Priority:** P3 (gated) · **Depends on:** ~~T8 egress outbox contract~~
  (landed — `egress.py` sidecar + TS mirror, ADR-007), T4 `record_seq`
  watermark (landed), T11a spec.

## Async Execution Adapters

### Executor-Wrapped Async Store Adapters (EXP-D / T6, decision D23)

- **Status:** **Shipped** — `async_stores.py` (`ExecutorBackedAsyncStore` /
  `wrap_async_store`, `.aio` facade, bounded executor + cancellation
  contract) landed with the `_store_await` seam across sdk dispatch,
  rollback internals, previews, and health; `[asyncio]` extra added.
- **What remains deferred:** Native `asyncpg` / `redis.asyncio` store
  wrappers — revisit only if live-lane benchmarks (T5) show executor
  contention.
- **Priority:** P2 · **Depends on:** T5 env-parity lane (sequenced first),
  T4 `iter_records_range`.

## Protocol & Identity Extensibility

### RFC 8693 Token Exchange (OAuth 2.0 On-Behalf-Of)

- **What:** Full OBO token exchange — issuance, consent, and scope narrowing.
- **Status:** **Deferred.** EXP-B ships delegated-*claims* verification +
  propagation (`sub` + `act`, `delegation_policy`) only; exchange semantics
  stay with the IdP. Revisit if design partners require plane-mediated
  exchange rather than verify-only propagation.
- **Priority:** P3.

### MCP `2026-07-28` Compatibility Manifest

- **What:** Advertise/consume the newer MCP revision's capability manifest.
- **Status:** **Deferred (autoplan 2026-11-30).** Adoption-side negotiation
  risk noted: clients must opt into revision negotiation; shipping a manifest
  without measured client demand adds surface without payoff.
- **Priority:** P3 · **Depends on:** design-partner signal.

## Security Hardening Extras

### JWKS Hardening Extras (beyond T0)

- **What:** Remaining transport hardening beyond the shipped streamed 256KB
  cap + DNS-rebind connect pinning + `jwks_response_too_large` metric
  (commit `448045f`): `kid`-rotation overlap windows
  (`rotation_overlap_seconds`, default 300s), JWKS `Cache-Control`
  honoring (`max-age`/`no-store`/`no-cache` shorten the next refresh but
  never stretch it past the configured interval), and a per-issuer
  rolling-minute fetch budget (`max_fetches_per_minute`, default 30).
- **Status:** **Landed** (T11b.22) — all three extras shipped on
  `RemoteJWKSFetcher`; injected transports see no Cache-Control hint
  (default-transport only).
- **Priority:** done.

## Governance & Export Follow-ups

### Manifest store backend parity (EXP-E / T7)

- **What:** `ManifestStore` currently ships `InMemoryManifestStore` +
  `SQLiteManifestStore` only. `PostgresManifestStore` / `RedisManifestStore`
  are **deferred** — T7 spec required "same backend family as records" and
  the embedded family satisfies single-node governance; add distributed
  manifest stores only if design partners run multi-pod SDK fleets sharing
  one manifest namespace.
- **Priority:** P3 · **Depends on:** design-partner demand.

### Signed audit exports (EXP-E-SIGN)

- **What:** Optional HMAC-SHA256 `signature` block on `agent-sdk-audit-export/1`
  manifests — authenticity on top of the integrity chain. SDK:
  `AgentNativeSDK(audit_signing_key=...)` / `AuditExporter.signing_key` /
  `sign_export_manifest`. Plane: `PLANE_AUDIT_SIGNING_KEY` signs every
  recorded export. `key_id` is a SHA-256 key fingerprint for rotation
  identification. Unsigned remains the default per D11; Ed25519 stays a
  future upgrade path.
- **Status:** **Landed** (T11b.22).
- **Priority:** done.

## Delight Items (opt-in pending — owner: Justin Mafie)

Carryover delights from the v0.4 plan; each decided at the next delight
opt-in ceremony. Delight #5 (README quickstart) was promoted into committed
work as T0.6 and is no longer pending.

- [x] `GET /mcp/records` cursor pagination params — `?since_seq=` forward cursor (T11b.22)
- [x] `/llms.txt` section documenting rollback-preview endpoints — `RollbackPreview`/`RollbackPreviewStep` contract + `since_seq` (T11b.22)
- [x] `X-Agent-Transaction-Id` echo on error responses — `transaction_id` field on `AgentErrorResponse` (T11b.22)
- [x] Per-action `rate_limit_rps`/`rate_limit_burst` overrides — `@agent_action` fields, per-action buckets on HTTP + RPC paths (T11b.22)
- [x] Automated publish workflows — `scripts/release_check.py` gate runner + tag-triggered `.github/workflows/publish.yml` (T11b.22)

## Completed / Superseded (removed from tracking)

- ~~Optional `asyncpg` / `redis.asyncio` store wrappers~~ — superseded by
  D23 executor-adapter decision (see above).
- ~~Remote JWKS fetcher~~ — shipped (`jwks.py`, TS `jwt.ts`) + hardened in T0.
- ~~README quickstart (delight #5)~~ — shipped in T0.6 (`examples/quickstart/`).

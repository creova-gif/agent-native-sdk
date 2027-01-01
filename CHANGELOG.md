# Changelog

All notable changes to `AgentNativeSDK` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Pilot-request intake** (`control-plane` + `site`): public
  `POST /v1/pilot-requests` — schema-validated, per-IP rate-limited
  (`PLANE_PILOT_RATE_PER_MIN`, default 5/min), CORS-scoped to
  `PLANE_PILOT_CORS_ORIGIN` — plus admin-gated `GET /v1/pilot-requests`.
  The marketing site's CTA band now carries a live pilot-request form
  posting to the plane.
- **Org-contact capture** (`control-plane`): `contact_email` on org
  records with an authenticated `set_org_contact` write path on both
  store backends — the hosted half of §7.8's "email affected orgs".
- **Signed audit exports (P3, opt-in)**: HMAC-SHA256 `signature` block on
  `agent-sdk-audit-export/1` manifests — `AgentNativeSDK(audit_signing_key=…)`
  / `sign_export_manifest` SDK-side, `PLANE_AUDIT_SIGNING_KEY` plane-side.
  Unsigned manifests remain the default per D11.
- **JWKS hardening extras (P3)**: `RemoteJWKSFetcher` gains
  `rotation_overlap_seconds` (retiring-kid window, default 300s),
  Cache-Control honoring (`max-age`/`no-store`/`no-cache` shorten the next
  refresh, never stretch it — default transport only), and
  `max_fetches_per_minute` (per-issuer rolling budget, default 30).
- **Delight items (all five)**: `?since_seq=` forward cursor on
  `GET /mcp/records`; `/llms.txt` documents the `RollbackPreview`/
  `RollbackPreviewStep` contract + records cursor; `transaction_id` echo
  field on `AgentErrorResponse` (additive error-contract change);
  per-action `rate_limit_rps`/`rate_limit_burst` overrides on
  `@agent_action` enforced on HTTP and RPC `tools/call`; release-gate
  automation via `scripts/release_check.py` + tag-triggered
  `.github/workflows/publish.yml`.
- **Docs site page** (`site/docs.html`): XG-0 register — SDK/plane
  install, mount, auth, federation, and incident-surface docs in the
  Paper kit's light register.
- **Incident & disclosure surface** (`control-plane`, spec §7.8):
  `GET /status` operator-facing status page + `GET /v1/status` JSON feed
  — unauthenticated, coarse component rollup (store / ingest / pull
  federation, no org or cluster identifiers), derived live. New
  `ingest_outage` alert condition fires at the spec's 15-minute
  notification threshold; `mailto:` alert destinations deliver customer
  notification email through `PLANE_SMTP_*` (host/port/from/user/
  password/starttls — absent host disables the channel, never fakes).
  Compose passes the `PLANE_SMTP_*` env through; runbook
  `NOTIFY_INGEST_OUTAGE.md` now documents the automated path alongside
  the manual template.

### Changed
- **Error contract (additive)**: `AgentErrorResponse` gained an optional
  `transaction_id` field echoing `X-Agent-Transaction-Id` on rejections —
  the pinned envelope-key set in `test_route_mount_map` was updated
  deliberately.
- **Hosted control plane deployment**: `render.yaml` Blueprint at the repo
  root provisions the Docker web service (`control-plane/Dockerfile`,
  repo-root context, `/v1/health` healthcheck) on Render; `PLANE_DSN` is a
  manual env var pointing at external Postgres (Neon). `__main__` now
  honors the PaaS `PORT` convention. Live at
  `agent-native-plane.onrender.com` — bootstrap → login → rotate → authed
  reads → console smoke verified on `PostgresPlaneStore`; `/status` linked
  from the marketing-site footer.
- **Console audit pass** (Gate B, ADR-028): `--faint` retokened to
  `#7C8B83` (WCAG AA 4.5:1 floor — was 3.5:1), new `--err-deep`
  `#A8383C` + `button.danger` variant replaces white-on-`--err` for
  destructive actions, `.sec` labels lifted to the 11px floor and
  de-uppercased (sentence case, tracking retained), `.notice` squared,
  fieldsets inset, and ` — ` clause separators replaced by
  colons/periods in UI copy and rendered server-side detail strings.
  `impeccable detect` reports 0 findings across the 15 captured
  console views.

### Added
- **Retention sweep** (`control-plane`, spec §7.2, ADR-027):
  `PLANE_RETENTION_DAYS` (default 395 ≈ 13mo) and
  `PLANE_AUDIT_RETENTION_DAYS` (default 731 ≈ 24mo) bound the
  governance-metadata and operator-audit windows; `prune_events` /
  `prune_operator_audit` on both backends run once at open then daily
  via a lifespan task. Issued billing/audit exports are immutable
  artifacts and unaffected.
- **Per-org ingest rate limits** (`control-plane`, spec §7.6, ADR-026):
  `PLANE_INGEST_RATE_PER_MIN` (default 10 000 events/min, ≤0 disables)
  caps admitted events per org in a fixed 60s in-memory window;
  overflow is typed `429 INGEST_RATE_LIMITED` with `Retry-After` —
  the sidecar's at-least-once contract turns the cap into back-off,
  not loss. Checked post-validation so malformed/cross-org batches
  never burn quota. Completes the §7.6 abuse set (batch cap, 5MB
  payload cap, login lockout were already shipped).
- **Billing reconciliation** (`control-plane`, spec §7.7, ADR-025):
  `GET /v1/billing/reconciliation` cross-checks ingested vs metered
  events per org — gap markers + pending-quarantined rows are
  disclosed under-count line items (`expected = ingested + gaps`),
  flagged at the spec's >0.5% threshold (`threshold` rides the wire).
  Derived at read on both backends — no job, nothing stored. A new
  `billing_reconciliation` alert condition fires on trailing-24h
  discrepancy (org-scoped, deep-link → billing); the Billing view
  renders a Reconciliation card.
- **Actuate credential rotation + rotate-on-leave** (`control-plane`,
  spec §7.4, ADR-024): `POST /v1/actuate/grants/{id}/rotate` mints a
  successor grant and keeps the old credential invocable for a
  configurable overlap window (derived at read — no scheduler); invoke
  prefers the successor. `POST .../grants/revoke-all` is the
  rotate-on-leave sweep — every grant + credential on the cluster dies
  together. Console shows rotating-out rows, a Rotate form, and an
  armed revoke-all.
- **Pull-credential scope visibility + degraded-ingest banner**
  (`control-plane`, spec §7.4/§7.8): the cluster health pane now renders
  the effective actuate scope — granted action list, "OFF — no active
  grants (default posture)", or "owner-scope" for non-owner sessions —
  so the customer always sees what the plane can invoke; `/v1/health`
  degraded now prepends a `role=alert` banner to every view.
- **Dunning journey** (`control-plane`, ADR-023, spec §5.8): Stripe
  events bind to orgs via `metadata.org_id`; `dunning_state()` derives
  grace (14d from `invoice.payment_failed` `created`) and suspension
  (`customer.subscription.deleted` or grace expiry) at read — nothing
  stored. `GET /v1/billing/dunning` lists non-clean states; suspended
  orgs get `403 ORG_SUSPENDED` on every actuate invoke (read-only
  ingest + export continue, `retention_until` = suspension + 90d);
  Billing view renders `role=alert` grace/suspension banners. The
  `billing_failure` alert (webhook destinations = the documented email
  transport) was already landing.
- **PERSUADE track selection** (`control-plane`, ADR-022, spec §5.7/DD-2a):
  `GET /v1/billing/tracks` returns config-priced track options —
  metered tiers via `PLANE_PRICE_METERED_{STARTER,GROWTH,SCALE}_CENTS`
  (spec defaults $149/$299/$499), flat cluster-bands via
  `PLANE_PRICE_FLAT_BANDS`, `PLANE_TRIAL_DAYS`,
  `PLANE_REFUND_WINDOW_DAYS`, `PLANE_PROOF_{BENCHMARK,EVAL}_URL`.
  The Billing view renders a "Choose a track" card pre-paywall
  (license not active): named objections inline, per-track risk
  reversal, proof links — prices always arrive over the wire, never
  hardcoded in UI.
- **Console accessibility & responsive pass** (`control-plane`, ADR-021,
  spec §5.11/D35): 44px touch targets on all interactive elements
  (buttons, nav, palette items, inputs, table links — the documented
  40px→44px gap closed); a uniform `button/a/[tabindex]:focus-visible`
  outline (keyboard focus was previously invisible on buttons — a WCAG
  2.4.7 failure); a `@media (max-width:767px)` block collapsing the
  sidebar to a scrolling strip and every table to a labelled card list
  (`data-label` injected by a MutationObserver on `#app`, no template
  churn); decorative status dots marked `aria-hidden`; the app-wide
  `aria-live="polite"` on `#app` removed in favour of the existing
  targeted `role=alert` regions. Verified at 390px (targets, card-list
  collapse, focus ring) and 1280px (desktop unchanged).
- **Embedded diagnostics consumption** (`control-plane`, ADR-020, spec
  §6.6): `cluster.health` + `cluster.diagnostics` join `ACTUATE_ACTIONS`
  as target-less read-only invokes mapping to `/mcp/health` +
  `/mcp/diagnostics` on pull-reachable SDKs. The drill view renders a
  pull-gated "Embedded diagnostics" card — gateway liveness, tenant
  counters, and `actions_by_reversibility` by class (§5.2) — showing
  SDK-declared action coverage alongside the event-derived
  `reversibility_coverage`. Read-only, so it bypasses the §5.1 stale
  gate; `/mcp/metrics` (Prometheus text) deliberately excluded.
- **Reversibility coverage + stale-data mutation gate** (SDK + `control-plane`,
  ADR-019, spec §5.2 + §5.1/D30): the egress `record.committed` payload now
  stamps the resolved `reversibility` + `rollback_confidence` on both mirrors
  (Python reads `ctx.spec`; TS resolves via `actionReversibility` /
  `actionRollbackConfidence`). The plane derives coverage-by-class counts in
  `list_clusters` — `COUNT(*) FILTER` over `payload.reversibility` on both
  backends, no migration — and `GET /v1/clusters` returns
  `reversibility_coverage`, `stale`, and `ingest_lag_seconds`
  (`PLANE_FRESH_SECONDS`, default 900s; a cluster with no events is stale).
  Console: fleet cards + the drill header render per-class coverage
  (`rev N · comp N · irrev N · unknown N` — never a flat %), a `stale` pill +
  banner, and a reversibility column in the records table; `staleGate`
  re-reads cluster freshness at click time on every mutating actuate invoke
  and demands a confirm round-trip (second click within 30s) when the view
  is stale — the §5.1 fresh-read confirm.
- **Manifest actuate actions, audit export, and context deep-links**
  (`control-plane` + SDK console, ADR-018, spec §4.5/§4.6/§5.9):
  `manifest.get`/`manifest.diff` join `ACTUATE_ACTIONS` as the first
  read-only actions — pull-gated, grant-scoped, audited; `read_only`
  derives from `method == "GET"`; the invoke body's `query` map is
  URL-encoded onto the upstream path and `target` is confined to one
  safe path segment. `GET /v1/records/export` streams
  `agent-sdk-audit-export/1` JSONL with `sha256(line + "\n")` entry
  hashes + chain digest — identical rules to the SDK's `AuditExporter`,
  so `verify_export_files` verifies plane artifacts unchanged.
  Manifests ride the operator audit trail (`export.records` action)
  rather than a new table; `/v1/exports` list/get filter it. Cluster
  drill gains a manifests pane (pull-gated: reads the embedded
  registry through actuate) plus per-record ↗ deep links carrying
  `?record=<idempotency_key>`; the embedded SDK console reads
  `record`/`tx` at boot, filters the timeline, and renders the
  §5.9 location banner. Fixed a dead pull-gate: `drill()` read
  `body.clusters` while `/v1/pull/clusters` emits `pull_clusters`.
- **Alert system** (`control-plane`, T11b.8, ADR-017, spec §5.3 + §7.3 + §4.11):
  alerts are derived rows — `evaluate_alerts` folds plane data into an
  `alerts` table with structural `dedup_key`s (`condition:cluster:org`),
  run on ingest and again at `GET /v1/alerts` read time. Conditions:
  `gap_marker`/`quarantine_backlog` (→ egress), `approval_ttl` <120 s
  (→ approvals), `pull_loss` (→ cluster), `stale_cluster` >1 h (→
  cluster), `billing_failure` <24 h (→ billing) — every row stamps the
  §5.3 `deep_link` surface. The spec's `delegation_*` conditions are
  skipped (no `delegation` wire kinds exist — honest derivation only).
  Webhook delivery via `Alerter` (lazy shared `httpx.AsyncClient`):
  fire-and-forget from the read path, 3 attempts with exponential
  backoff, `delivered_at` dedup; SSRF per §7.3 — https-only,
  resolve-and-block private/loopback/link-local/reserved at registration
  (`SSRF_BLOCKED` 422) *and* re-resolve at send (rebind defense);
  `ALLOW_PRIVATE_WEBHOOKS=true` opts out for customer-VPC self-hosts.
  Destinations CRUD is owner-only (`require_owner`) and audited.
  `POST /v1/admin/delete-org-data` — org-scoped danger-zone deletion,
  type-the-org-id confirmation, erases pull credentials + registrations,
  actuate grants, ingest events, keys, and alerts in one transaction,
  with a `tenant.delete` audit receipt (§7.2 gap: hard delete, no
  soft-delete recovery window — documented in ADR-017). Console gains an Alerts triage surface (open/acked, deep-link
  routing) and the §4.11 Settings view (profile, destinations CRUD,
  residency, danger zone). Live-PG lane covers derivation, SSRF block,
  and deletion receipts on real Postgres.
- **Keyboard map (spec §5.10, D34)** — `Cmd/Ctrl+K` command palette over
  clusters, org→cluster pairs, and views; `J`/`K` row selection across
  tables and fleet cards; `Enter` opens the selection; `/` focuses the
  page's filter input; `Esc` closes overlays; `Cmd/Ctrl+Z` opens a
  rollback-preview modal on the selected record (spec §5.6 diff format —
  side-by-side JSON or field-level fallback with a non-JSON badge —
  pull-gated with the spec's disabled state on push clusters).
- **Cluster Detail view (spec §4.5)** — fleet cards drill into a real
  cluster detail: health header (topology badge, last-ingest age, buffer
  state, quarantined + gap-marker counts, pull-credential status with
  degraded state + error surfacing) and tabbed panes for Records (§4.6
  paging), Approvals (cluster-filtered), and the Egress buffer stream.
  Fleet also renders the §5.4 ungrouped warning when multiple clusters
  report `cluster_id="default"` — rename-at-source, never merged.
- **Connect ceremony (spec §4.2, D31)** — the console's empty-fleet state is
  now the full connect ceremony: topology note, copy-once org-key mint with
  `X-Org-Id` binding, generated SDK config snippet with `cluster_id`,
  listening wait state with elapsed timer, 60-second dead-air diagnostic
  checklist + send-test-event affordance, and a first-event payoff beat that
  deep-links into the new cluster's records. Re-runnable from the Connect
  nav entry once a cluster exists.
- **Approval ledger** (T11b.7, ADR-016, spec §4.4): the SDK emits `approval.granted` egress events (`COMMIT_CONFIRMED` — the grant is a settled fact) when `record_dry_run_approval` lands, now returning `expires_at` across the protocol + all store impls, and threads `request_fingerprint` into `record.committed` payloads. The plane derives an expiry-ordered ledger from `ingest_events` — granted → `pending`/`consumed`/`expired` (consumed is a historical fact and wins over expired) — exposed via `GET /v1/approvals?org_id=&state=` (Bearer org key pins; sessions tenant-wide with `?org_id=` narrowing; `ttl_remaining_seconds` rendered at read). TypeScript mirror updated (`typescript/src/egress.ts` `appendApprovalGranted`, `index.ts` emit + fingerprint threading). Console gains an Approvals view under Govern — dot-pill states, amber TTL under 120 s, expired rows struck through. Remote approve/deny is an explicit non-goal (ADR-016).
- **Egress stream view** (spec §4.8): `GET /v1/events?org_id=&cluster_id=&kind=` returns the raw ingest stream — every kind and state, newest first — plus `gap_markers`/`quarantined_pending` counters. Console gains an Egress view under Observe: derived buffer-state banner (`saturated` when gap markers exist — honest under-count warning per DD-4a; `held` on quarantined pending; `draining` otherwise), org/cluster/kind filters, and the event stream with payload previews.
- **Dual-track billing** (`control-plane`, T11b.6, ADR-015): flat track — offline Ed25519-signed license keys (`ans_lic_<payload>.<sig>`; `POST/GET/DELETE /v1/billing/license`, single active install, `none|active|grace|expired` state with a 14-day grace window, verify-only `PLANE_LICENSE_PUBLIC_KEY`, absent verifier → typed 503 `LICENSE_VERIFICATION_UNAVAILABLE`, never enforced as a gate per TD-3a); metered track — `GET /v1/billing/usage?month=` aggregates `ingest_events` per org (no separate metering pipeline), and `POST /v1/billing/stripe-webhook` verifies `Stripe-Signature` (`t=,v1=` HMAC-SHA256, 300 s tolerance, no session auth — the caller is Stripe) and dedupes replays by provider `event_id` in `billing_events`. Billing admin = owner session or `X-Admin-Token`; operator/auditor → `403 INSUFFICIENT_ROLE`. Console gains an owner-only Billing view (license card + install + usage table + webhook events). New store tables `licenses` + `billing_events` on both backends; live-PG lane covers license lifecycle, usage rollup, and webhook dedupe on real Postgres.
- **Operator sessions + RBAC** (`control-plane`, T11b.4, ADR-013): D36 self-host authn — `POST /v1/auth/bootstrap` (single-use, bootstrap-token guarded, atomic while zero operators), `/login` (generic failure envelope; 5 failures → 15-minute `AUTH_LOCKED`), `/logout`, `/me`, `/rotate`, `/logout-all`, and owner-only `/v1/auth/users*` (mint/disable/enable/role/logout-all). Server-side `ans_session` rows — `ans_sess_` tokens hashed+salted at rest, prefix-indexed, `hmac.compare_digest` verified — behind `HttpOnly`+`SameSite=Lax` cookies with idle-12h sliding + absolute-7d expiry. Copy-once `ans_op_` secrets are `must_rotate`-gated; privilege changes revoke the target's sessions. `require_admin` (pull/actuate/keys) accepts owner/operator sessions or the `X-Admin-Token` machine path; auditor sessions → `403 INSUFFICIENT_ROLE`; all roles read tenant-wide, org keys stay org-pinned. Key mint/revoke audit rows now attribute the authenticated operator. Dead session rows pruned on every login (`prune_sessions`).
- **Console shell** (`control-plane`, T11b.5, ADR-014): `GET /console` — zero-build strict-CSP single-page console over the session surfaces: login/expired/lockout views, `must_rotate` gate, fleet grid + org rollup, records drill (`org_id` + `cluster_id` + `since_seq` paging), org-key mint (copy-once), pull topology (suspend/resume), actuate (grant lifecycle + invoke), operator audit trail, owner-only team management, quarantine inspector. Role-aware nav — auditors see read views only. Styled to the Paper design system (dark tokens, Govern/Observe sidebar, dot-pill statuses); verified view-by-view in a real browser, which also surfaced and fixed a multi-root `el()` template bug that had silently dropped the Fleet orgs table.
- **New read surfaces** (`control-plane`): `GET /v1/audit` (compliance trail over `operator_audit`), `GET /v1/quarantine` (held PENDING events for diagnosis), `GET /v1/actuate/actions` (action contract with `read_only` flags), `?cluster_id=` filter on `GET /v1/records`.
- **Self-host packaging** (`control-plane`): multi-stage Dockerfile (non-root UID 10001, `/data` volume, `/v1/health` healthcheck, `psycopg` in runtime for `PLANE_DSN` Postgres) and `docker-compose.yml` (plane + Postgres, health-gated startup). **Unverified** — built on the SDK's proven pattern; local Docker daemon was unavailable for a build check.
- **Hardened `/v1/health`** — now probes the store; reports `degraded` on failure instead of unconditional OK. Control-plane suite gated in CI.
- **Control-actuate** (`control-plane`, T11b.3 slice, ADR-012): the hosted plane can now invoke reversibility operations on customer-reachable plane instances — a fixed action registry maps grant names to the SDK's `/mcp` actuate surface (`rollback.preview`, `rollback.record`, `rollback.transaction_preview`, `rollback.transaction`, `rollback.all`). Operator grants are per-cluster with an explicit `allowed_actions` allowlist (`POST /v1/actuate/clusters/{id}/grants`); the grant is the security boundary for real compensating side-effects. Actuate is pull-gated — a grant requires a registered pull cluster, so the credential surface stays single-rooted. Customer SDK API keys reuse the AES-256-GCM `pull_credentials` store (never re-exposed). Suspend/resume/revoke kill switch on each grant; every invoke — allowed or denied — writes a full `operator_audit` event (`grant_id`, `cred_id`, action, target, upstream status, deny reason). Verified end-to-end over `ASGITransport`: a plane invoke executed an actual `rollback_fn` on a mounted SDK app.
- **Pull-topology sync** (`control-plane`, T11b.2 slice, ADR-011): the hosted plane can now pull `GET /v1/records` from a customer-reachable plane instance — `PullPoller` pages `since_seq` watermarks (forward-only, persisted across restarts) and re-ingests through the same `event_uuid` dedupe path as push, so watermark-loss re-pulls are no-ops. Pull admin (bootstrap-token guarded, audit-logged): register/suspend/resume/deregister + manual `POST /v1/pull/clusters/{id}/poll`. Pull credentials stored AES-256-GCM-encrypted under `PLANE_PULL_MASTER_KEY` (§7.4 KMS-encrypted option); secrets are never re-exposed. Opt-in background loop via `PLANE_PULL_INTERVAL_SECONDS`.
- **Control-plane ingestion spine** (`control-plane/` — separate `agent-native-control-plane` distribution, T11b.1 MVP slice, ADR-010): `POST /v1/ingest/events` accepts `agent-sdk-egress/1` flush batches from the T8 egress sidecar — per-org Bearer key auth (`ingest-write` scope, `ORG_SCOPE_MISMATCH` typed 403), `schema_version` major gate (`SCHEMA_VERSION_UNSUPPORTED` typed 415), `event_uuid` dedupe with forward-only PENDING → COMMIT_CONFIRMED|ABORTED transitions (atomic conditional upsert on Postgres; serialized tx on SQLite), 500-event batch cap. Org-key admin: copy-once mint (`POST /v1/keys`), list, revoke — secrets SHA-256+salt hashed at rest, bootstrap-token guarded until the D36 operator-session surface. Quarantine-aware read path: `GET /v1/clusters`, `GET /v1/orgs`, `GET /v1/records?org_id&since_seq&limit` — PENDING events older than `PLANE_QUARANTINE_SECONDS` (default 300s) report as `pending_quarantined`, never surfaced as records. Stores: `SQLitePlaneStore` (dev/test/self-host-lite) + `PostgresPlaneStore` (`[pg]` extra).

- Self-host posture evaluation (`run_selfhost_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `selfhost_posture` `EvalReportCard` dimension) — MOAT-D1 evidence: a subprocess probe imports the declared host deps (fastapi/httpx/pydantic), snapshots `sys.modules`, then imports `agent_native_sdk` and reports the top-level third-party delta (measured: **0 added modules**), socket-connect attempts during import (measured: **0** — offline-capable posture), and median-of-3 incremental cold-import cost (+120ms over declared deps, bounded <800ms). A second probe asserts every tool on `GET /mcp/tools.json` carries the reversibility wire contract (`reversibility`, `rollbackConfidence`, `externalSideEffect`, `annotations`) — machine-discoverable, not doc-only.
- Live PG/Redis store lane verified — `tests/env/test_live_stores.py` run against real Postgres 18.4 + Redis 8.12 services (previously ops-gated/skipped): both backends pass the full `IdempotencyStore` lifecycle contract (dry-run approvals, reserve/lease fencing, commit, `record_seq` range paging, LIFO listing, transaction records, rollback claim fencing, release, mark_rolled_back). MOAT-G1 evidence — one protocol spans edge to multi-pod.
- Redaction/leakage evaluation (`run_redaction_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `secret_redaction_coverage` `EvalReportCard` dimension) — MOAT-E1 evidence: secret-shaped payloads (`api_key`/`password`/`auth_token`/`secret`/`token` at top level, nested, inside lists, and beyond the recursion cap) committed through the real HTTP pipeline, then every SDK-owned egress surface — `GET /mcp/records`, dry-run preview, 422/428/409 error bodies, rollback preview/result, audit export JSONL, telemetry logs, metrics, diagnostics, and 500 exception paths — is scanned for raw secret values (13/13 surfaces clean, 0 leaked) with `[REDACTED]` markers and a non-sensitive canary proving field-level masking.
- `iter_sensitive_values` / `redact_sensitive_text` in `security.py` — collect raw string values under sensitive keys (subtrees past the depth cap treated as fully sensitive) and mask them inside free-text strings; applied to `AgentActionError` message/hints/recovery/`retry_example`, `{exc}` interpolations in `DRY_RUN_FAILED`/`SNAPSHOT_FAILED`/`INTERNAL_ACTION_ERROR`/rollback errors, and dry-run preview `summary`/`planned_changes`/`warnings`.
- Audit-integrity evaluation (`run_audit_integrity_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `audit_tamper_detection` `EvalReportCard` dimension) — MOAT-C1 evidence: real HTTP-committed mutations on a file-backed SQLite store exported via `write_export_files`, then verified against 8 adversarial variants (byte-flip, truncation, reorder, forged entry, manifest count/entry/field tamper, stale manifest pairing). Measured: detection_rate=1.00, 8/8 caught with specific errors, 0 false accepts/rejects, and durable records survive store restart byte-identical.
- Heal-detection evaluation (`run_heal_detection_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `heal_signal_fidelity` `EvalReportCard` dimension) — MOAT-P3 evidence: a 10-scenario ground-truth matrix over the real HTTP pipeline measuring precision/recall of `self_healed_count` (measured 1.00/1.00: 4 expected heals detected, 6 phantom-heal scenarios correctly silent — cross-trace, untagged, clean-2xx, unretried-4xx, cross-action, cross-org).
- Recovery-turn dimensions on `EvalReportCard` — `recovery_completion` (Wilson 95% CI), `recovery_intent_preservation`, and `recovery_turn_cost` scored from the contract-vs-generic A/B and folded into `build_report_card` output (methodology bumped to `partner-eval-v2`); reports missing recovery data as an honest `NOT_RUN` dimension. `FullBenchmarkReport` now carries per-arm recovered counts, scenario total, contract intent violations, and turn-reduction pct.
- Recovery-turn evaluation (`run_recovery_turn_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate) — MOAT-P2 evidence: a deterministic A/B measuring contract-aware recovery (`fix`/`hint`/`retryable`/`retry_example`/`field_hints`) vs. a generic status+code+message agent across six real induced rejections (schema enum, dry-run gate, payload mismatch, in-flight conflict, rolled-back key, rate limit). Honest results: raw turn count is parity (16v16); the measured deltas are recovery completion (generic fails `SCHEMA_VALIDATION_FAILED`), dedup semantics (generic writes a second mutation on `PAYLOAD_MISMATCH`), and an intent violation (generic mints a fresh key on `IN_FLIGHT` — the double-execution the contract prevents). `--check` now gates on contract recovering all scenarios plus ≥1 generic intent violation.
- EXP-A control-plane spec gates (T11a) — full rewrite of [docs/designs/control-plane-ui-spec.md](docs/designs/control-plane-ui-spec.md) for the D12/D13/D16/D17/D20/D21 topology (supersedes the stale Phase-2 draft): Fleet→Cluster→Org→Records IA, connect ceremony as the first-class empty-fleet state (dead-air diagnostic at 60–120s, copy-once key mint, `cluster_id` identity contract, first-event payoff beat), `pullRequired` affordance registry with role×topology matrix, freshness/stale-data rules, reversibility-class rendering, alert→deep-link triage, expired-at-click approvals, push/pull/self-host degraded states, dual-track billing + dunning journey, competitive matrix, security/operations spec (data inventory, controller/processor, retention/residency/deletion, pull-credential boundary, plane schema lifecycle, SLOs, billing reconciliation), `agent-sdk-egress/1` versioning/deprecation policy, and the amended state map + user flow. New `DESIGN.md` design-system section (console.py 9-token palette, D33 font fork, D34 keyboard map, badge vocabulary, copy voice); `docs/THREAT_MODEL.md` operator-authn STRIDE rows T-16..T-19 + asset A-08 per D36.
- `EvalReportCard` (`src/agent_native_sdk/eval_report.py`, EXP-F / T10.5) — partner-facing evaluation artifact honoring the report-card credibility contract: quantized pass/fail per `--check` threshold dimension, bucketed latency/throughput bands (raw run-varying values never published), Wilson 95% score intervals for proportions, versioned embedded methodology (`partner-eval-v2`), declared workflow provenance (`sdk_authored` / `partner_supplied` / `blind` via `WorkflowSuite`), and deterministic safety scenarios scoring the irreversibility, partial-recovery, and external-side-effect contracts. `run_report_card` emits an honest `INCOMPLETE` card on mid-run benchmark crashes; absent partner suites surface as a `NOT_RUN` coverage dimension. Artifacts: self-contained HTML (`render_html`; format confirmed by the T11a spec §9) and canonical deterministic JSON (`to_json`). CLI: `python -m agent_native_sdk.eval_report --html card.html --json card.json --check`. `benchmarks/run_benchmarks.py` now reports `crm_task_completed`/`crm_task_total` for interval computation.
- Durable egress outbox sidecar (`src/agent_native_sdk/egress.py`; TypeScript mirror `typescript/src/egress.ts`) enabling the SDK's first outbound data path for control-plane ingestion, audit, and metered billing (EXP-A / T8, [ADR-007](docs/adr/007-egress-outbox-sidecar.md)). Opt-in via `AgentNativeSDK(egress_db_path=..., egress_max_pending=50_000, cluster_id="default")`: committed keyed mutations emit `record.committed` events through a `PENDING → COMMIT_CONFIRMED → FLUSHED` state machine (plus `ABORTED` tombstones) in a SQLite WAL sidecar (`sdk_egress_queue.db`) with an immutable `cluster_instance_id`, `schema_version` (`agent-sdk-egress/1`), display `cluster_id`, `org_id`, backend-issued `record_seq`, and metadata-only payloads. Egress is strictly best-effort — sidecar failures increment `append_lost_total` and never block or fail the record commit; bounded capacity drops new events (stop-new) and emits coalesced `gap.marker` reconciliation signals. `EgressQueue.claim_batch`/`ack_batch`/`release_batch` provide multi-worker fencing-token leasing; `EgressClient.flush_once()`/`flush_all()` POST `EgressFlushPayload` batches to a plane endpoint; `reconcile_pending` resolves crash-orphaned `PENDING` rows against the record store at mount. New `agent_egress_buffer_depth`/`flushed_total`/`dropped_total`/`append_lost_total` metrics on `GET /mcp/metrics` and egress depth on `GET /mcp/diagnostics`.
- Optional remote OIDC JWKS fetcher `RemoteJWKSFetcher` (`src/agent_native_sdk/jwks.py` in Python; `typescript/src/jwt.ts` in TypeScript) with a background-refreshing key-rotation cache: HTTPS-only trust configuration with host allowlist, DNS resolve-check SSRF guard denying loopback/link-local/private/reserved/multicast ranges, no redirect following, bounded TTL refresh with jitter, stale-while-error retention that never poisons the cache on empty or malformed documents, `stale_max_age_seconds` fail-closed expiry, and `jwks_fetch_errors` / `jwks_empty_keys` observable counters. A `kid` miss never triggers a synchronous in-request fetch — the cache is consulted read-only and schedules a throttled background refresh; unknown `kid` values fail closed unless present in `pinned_keys_by_kid`.
- Optional `agent-native-sdk[crypto]` extra (`cryptography>=43.0`) enabling built-in `RS256` and `ES256` verification on Python `JWTVerifier` via `public_keys_by_kid`, including JWK→PEM conversion in the JWKS fetcher, plus `ES256` support in the TypeScript verifier for cross-runtime parity. The zero-dependency stdlib path (HS256 + `custom_signature_verifier`) remains unchanged for installs without the extra.
- Live key-source seams feeding the fetcher into both verifiers: `JWTVerifier(public_keys_by_kid=fetcher.key_view)` on Python and `JWKKeySource` (`keyView`) accepted alongside `Record`/`ReadonlyMap` on TypeScript `publicKeysByKid`, so miss-tracking, pinned-key fallback, and expiry logic stay inside each verifier.

- Multi-pod contention evaluation (`run_contention_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `multiworker_exactly_once` `EvalReportCard` dimension) — MOAT-G1 evidence: 8 barrier-synced store instances per backend race one `(org, idempotency_key)`; measured inmemory/shared, multi-connection SQLite, Postgres, and Redis each produce exactly 1 RESERVED winner, 7 CONFLICT_IN_FLIGHT, a single committed `record_seq`, and all-REPLAY on repeat reserve (ADR-008).
- Dry-run approval consume contention evaluation (`run_approval_contention_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `dry_run_approval_atomicity` `EvalReportCard` dimension) — MOAT-G1/P1 evidence: 8 pods racing a single dry-run approval per backend verify the `require_dry_run` gate's consume atomicity — exactly 1 consume winner, exactly 1 RESERVED through the gate on distinct keys (7 DRY_RUN_MISSING), exactly 1 RESERVED on the shared-key race, 0 burned approvals (a losing reservation refunds its claimed approval, verified end-to-end). A second consume winner would be a double-mutation path around the safety gate; measured 0 on all 4 backends.
- Rollback-claim contention evaluation (`run_rollback_contention_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `rollback_claim_fencing` `EvalReportCard` dimension) — MOAT-G1/P1 evidence: 8 coordinator pods racing `claim_rollback_batch` on one committed record measured exactly 1 claim winner + 1 finalize winner on all 4 backends; plus a 40-iteration release-vs-claim race verifying no claim is lost to a racing release (phantom claim → double compensation).
- Expired-lease reclaim evaluation (`run_lease_reclaim_eval` in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `expired_lease_reclaim` `EvalReportCard` dimension) — MOAT-G1 evidence: seeds an IN_FLIGHT row whose lease has expired, then races 8 pods per backend on `reserve_execution`; measured exactly 1 reclaim winner (the conditional-upsert arm added in ADR-008), the pre-reclaim stale lease fenced out of `commit_execution`, a single committed `record_seq`, and all-REPLAY on repeat reserve — the pod-failure takeover path verified under real contention on all 4 backends.

### Fixed
- **T8 egress client never sent configured headers** — `EgressClient(headers=...)` was stored but never applied: the transport contract is `(endpoint, payload)` and the default httpx transport ignored headers entirely, so org ingestion keys could not reach the plane (caught by the first real end-to-end plane flush). `_default_transport` now sends configured headers on every POST; custom transports own their wire. Also `flush_all` now propagates `status_code` on non-2xx rounds and stops on a zero-progress round — a permanent 401 previously spun all 100 rounds.
- **Redis rollback-claim release TOCTOU** — `RedisIdempotencyStore.release_rollback_claims` was a two-round-trip `GET`-then-`DEL`: a racing `claim_rollback_batch` could write a new fencing token between the check and the delete, so the release deleted the *new* claim — the claimant would believe it held rollback exclusivity while a second coordinator claimed too (double compensating side-effect). The release is now an atomic Lua compare-and-delete. See [docs/adr/009-redis-release-rollback-atomicity.md](docs/adr/009-redis-release-rollback-atomicity.md).
- Watermark/export completeness — `run_watermark_eval` (in `eval_harness.py`; wired into `benchmarks/run_benchmarks.py` report + `--check` gate + `watermark_export_completeness` `EvalReportCard` dimension). The lane caught two export-integrity bugs: `iter_export_lines` emitted IN_FLIGHT reservations as audit records, and records committing mid-export below the advanced `next_since_seq` watermark (seqs are allocated at reserve time) were silently lost. `manifest._iter_range_pages` now emits COMMITTED records only and rescans seqs that were pending during the sweep — measured recovery of below-watermark commits on all 4 backends. The store-level limitation (pages do not re-emit below-watermark seqs) is reported honestly as `raw_watermark_lost`, and pull-sync consumers needing completeness must implement the same pending-seq tracking.

- Self-host eval deepened — `run_selfhost_eval` gained a `wheel_contents` probe: builds the wheel via `uv` and audits shipped entries (measured: 28 entries, 0 foreign — nothing vendored under the package namespace, the gap the `sys.modules` delta could not see) plus unconditional `Requires-Dist` against the declared set (measured: exactly `fastapi`, `httpx`, `pydantic`; `cryptography`/dev tools correctly extra-marked). Probe skips honestly when no pyproject/builder is available.

- **Postgres exactly-once violation under multi-pod contention** — `PostgresIdempotencyStore.reserve_execution` was check-then-act: SELECT-then-`INSERT ... ON CONFLICT DO UPDATE` where the conflict clause unconditionally overwrote the row, so a racing pod clobbered the winner's IN_FLIGHT lease (measured: 8 winners on one key). The upsert is now conditional — `DO UPDATE ... WHERE status='IN_FLIGHT' AND expires_at <= now` (expired-lease reclaim only); losers refund their consumed dry-run approval in-tx and re-evaluate to CONFLICT_IN_FLIGHT/REPLAY. See [docs/adr/008-postgres-reserve-atomicity.md](docs/adr/008-postgres-reserve-atomicity.md).
- Redaction boundary gaps found by the E1 eval: audit export JSONL now redacts `request_payload`/`pre_state_snapshot`/`response_body` (was verbatim); 428 `DRY_RUN_REQUIRED` `retry_example` now redacted (was raw payload); dry-run `planned_changes`/`state_diff` no longer embed the raw payload; `redact_sensitive_data` replaces subtrees past the recursion cap with `"[REDACTED]"` instead of passing them through raw (cap raised 6→16).
- Self-heal telemetry correlation — `self_healed_count` previously correlated 4xx→2xx on `(org, transaction_id or "", action)`; requests without `X-Agent-Transaction-Id` collapsed onto an empty-string key, letting unrelated traces phantom-heal the counter. Correlation now requires evidence: a declared transaction id wins, else the W3C `trace_id` (matches only when the caller propagates `traceparent`). Untagged retries are honestly invisible to the signal rather than misattributed.

### Security
- Mitigated JWKS endpoint trust-boundary abuse: fetch URL is deploy-time configuration (never per-request input), restricted to HTTPS with an explicit host allowlist, redirects are never followed, and resolved addresses are denied when loopback/link-local/private/reserved/multicast/unspecified (threat rows S-1/S-2).

## [0.4.0] - 2026-11-26

### Added
- Multi-pod distributed storage adapters `PostgresIdempotencyStore` (PEP-249 structural `Protocol` using `INSERT ... ON CONFLICT`, `lease_token` predicates, `DELETE ... RETURNING` atomic single-use dry-run claims, and `BIGSERIAL seq` LIFO ordering) and `RedisIdempotencyStore` (`redis-py` structural `Protocol` using atomic Lua `eval` scripts and `INCR` LIFO `seq` counters) in `src/agent_native_sdk/distributed_stores.py` with zero mandatory C/Rust driver dependencies ([ADR-005](docs/adr/005-distributed-stores-jwt-federation-and-health-timeouts.md)).
- Zero-dependency JWT principal federation (`JWTVerifier` and `JWTClaims` in `src/agent_native_sdk/jwt_auth.py`; `verifyJwtToken` and `JWTAuthOptions` in `typescript/src/jwt.ts`) supporting `HS256`, `kid` rotation maps (`secrets_by_kid`, `public_keys_by_kid`), asymmetric `RS256` / custom verifiers, `exp` (`401 TOKEN_EXPIRED`), `nbf` / `iss` / `aud` (`401 INVALID_AUTH_TOKEN`), `org_claim` binding (`403 MISSING_TENANT_CLAIM`), and dual-credential coexistence alongside static `api_keys`.
- Store-aware readiness and liveness probe (`GET /mcp/health`, `MCPHealthResponse`, and `IdempotencyStore.ping()`) returning HTTP `200` (`status="healthy"`) when the backing store responds or HTTP `503` (`status="degraded"`) when connectivity fails, plus updated `Dockerfile` `HEALTHCHECK` targeting `/mcp/health`.
- Bounded live handler execution timeout (`action_timeout_seconds` / `AGENT_SDK_ACTION_TIMEOUT_SECONDS` in Python; `actionTimeoutMs` in TypeScript) returning HTTP `504 ACTION_TIMEOUT`, releasing the per-`(org_id, key)` lock, aborting the `IN_FLIGHT` reservation, and restoring claimed single-use `X-Dry-Run` approvals.
- TypeScript Governance Console parity (`GET /mcp/console`, `GET /mcp/records`, and `GET /mcp/approvals` gated by `enableConsole: boolean = true` on `AgentNativeTSRegistry.createFetchHandler()`).

### Changed
- Refactored `src/agent_native_sdk/errors.py` into single-purpose field-hint helpers so every module in `src/agent_native_sdk/` satisfies Ruff `C901` (`CC <= 5`) with zero per-file complexity exemptions, and bumped default `app_version` across Python and TypeScript packages to `"0.4.0"`.
- Updated `docs/API_REFERENCE.md`, `docs/OPERATIONS_RUNBOOK.md` (Kubernetes probe YAML, PostgreSQL/Redis multi-pod sizing, Playbook 6), `SECURITY.md`, `docs/THREAT_MODEL.md`, `.env.example`, `TODOS.md`, and `TASKS.md` for `v0.4.0`.

### Security
- Mitigated JWT algorithm confusion (`"alg": "none"`), expired token replay, cross-audience substitution, and forged tenant claims via strict `allowed_algorithms` enforcement, constant-time signature checks, `403 MISSING_TENANT_CLAIM`, and `403 TENANT_MISMATCH` (`T-12`).
- Mitigated hung downstream handler lock and worker exhaustion via `action_timeout_seconds` / `actionTimeoutMs` (`504 ACTION_TIMEOUT`) with atomic `IN_FLIGHT` lease abort and single-use dry-run approval restoration (`T-13`).

## [0.3.0] - 2026-11-26

### Added
- Pluggable `@runtime_checkable class IdempotencyStore(Protocol)` (14-method tenant-isolated storage contract) and zero-disk bounded-FIFO `InMemoryIdempotencyStore` (`max_records=5000`, `max_approvals=5000`, `lease_token` fencing, and monotonic LIFO `seq` ordering) for stateless edge runtimes and custom PostgreSQL/Redis store adapters ([ADR-004](docs/adr/004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md)).
- Field-level `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` diff hints (`compute_payload_diff` in `src/agent_native_sdk/diff.py` emitting `{added, removed, changed, changed_fields}` inside `field_hints[0].constraints.diff`) to accelerate single-turn agent self-correction on accidental key reuse.
- Non-destructive rollback previews (`RollbackPreview`, `RollbackPreviewStep`, `build_rollback_preview`, `sdk.preview_rollback()`, `sdk.preview_transaction_rollback()`, `GET /mcp/rollback/{idempotency_key}/preview`, and `GET /mcp/transactions/{transaction_id}/preview-rollback`) surfacing LIFO step order, redacted `pre_state_snapshot` state, and `irreversible_actions` before live compensation.
- Per-tenant token-bucket rate limiting (`TenantRateLimiter`, `RateLimitDecision`, `rate_limit_rps` / `AGENT_SDK_RATE_LIMIT_RPS`, and `rate_limit_burst` / `AGENT_SDK_RATE_LIMIT_BURST` with bounded FIFO `max_orgs=2000`) returning HTTP `429 RATE_LIMIT_EXCEEDED` with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining` headers.
- Zero-dependency OpenMetrics / Prometheus endpoint (`GET /mcp/metrics`, `text/plain; version=0.0.4; charset=utf-8`) exporting gateway and per-tenant request, dry-run, idempotent replay, validation error, self-healed, rate-limited, and rollback counters.
- TypeScript Web Standard Fetch gateway (`registry.createFetchHandler()` in `@agent-native-sdk/typescript` v0.3.0) bringing `GET /llms.txt`, `GET /mcp/tools.json`, `POST /mcp/rpc` (MCP `2025-03-26` JSON-RPC 2.0), `GET /mcp/diagnostics`, `GET /mcp/metrics`, rollback and rollback-preview routes, `GatewayMode` (`AGENT_SDK_MODE`), SHA-256 `crypto.timingSafeEqual` `apiKeys` auth, per-tenant rate limiting (`rateLimitRps`, `rateLimitBurst`), `maxBodyBytes`, `previewRollback()`, `previewTransactionRollback()`, `getDiagnostics()`, and `renderPrometheusMetrics()` to Next.js App Router, Hono, Bun, Deno, and Cloudflare Workers.

### Changed
- Upgraded `AgentNativeSDK(store=...)` to accept any `IdempotencyStore` implementation and bumped default `app_version` across Python and TypeScript packages to `"0.3.0"`.
- Upgraded the embedded Governance Console (`GET /mcp/console`) confirmation `<dialog>` to fetch and display live `RollbackPreview` step tables (highlighting irreversible steps) before executing rollbacks, and enforced WCAG 2.4.3 focus restoration back to the originating trigger button on close.

### Security
- Redacted both `retry_example` and `constraints.diff` via `redact_sensitive_data` on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` (`diff.py` and `sdk.py`), preventing sensitive values in previously committed payloads from being exfiltrated by probing an existing `Idempotency-Key` with a modified body (`T-07`).
- Mitigated noisy-neighbor runaway agent loops via bounded-FIFO (`max_orgs=2000`) per-tenant token-bucket rate limiting (`429 RATE_LIMIT_EXCEEDED`) across Python and TypeScript gateways (`T-11`).

## [0.2.0] - 2026-11-26

### Added
- Multi-tenant `org_id` isolation (`X-Org-Id` HTTP header, with missing or blank values normalized to `"default"`) across `SQLiteIdempotencyStore`, `compute_request_fingerprint`, single-use dry-run approvals, `MCPToolsManifest`, `/llms.txt`, diagnostics, and all `/mcp/rollback*` routes.
- Embedded zero-build WCAG 2.1 AA Governance Console (`GET /mcp/console` in `src/agent_native_sdk/console.py`) plus tenant-scoped inspection routes (`GET /mcp/records` and `GET /mcp/approvals`, gated by `enable_console: bool = True`) advertised via `console_endpoint` in `MCPToolsManifest` ([ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md)).
- Progressive runtime governance flag `mode` / `AGENT_SDK_MODE` (`enforcing` | `shadow` | `disabled`) enabling staged shadow rollouts and instant bypass without code changes.
- Streamable HTTP MCP JSON-RPC 2.0 endpoint (`POST /mcp/rpc` in `src/agent_native_sdk/rpc.py`) supporting `ping`, `initialize`, `notifications/*` (HTTP `202` empty body), `tools/list`, and `tools/call` via a shared in-process `httpx.AsyncClient` and `ASGITransport`.
- Tenant-scoped observability and self-healing telemetry (`src/agent_native_sdk/telemetry.py` and `GET /mcp/diagnostics`) emitting redacted structured JSON logs with W3C `traceparent` correlation, bounded FIFO tenant maps, `4xx -> 2xx` `self_healed_count` tracking, and `X-Agent-Action`, `X-Dry-Run-Executed`, and `X-Agent-Transaction-Id` response headers.
- Zero-decorator FastAPI onboarding via `sdk.import_openapi_routes()` (`src/agent_native_sdk/openapi.py`), automatically mapping `GET`/`HEAD` routes to `read_only=True` and `DELETE` routes to `destructive=True, require_dry_run=True` while persisting imported specs across `refresh_routes()`.
- Reproducible benchmark CLI (`benchmarks/run_benchmarks.py --check`), multi-stage non-root `Dockerfile` (`python:3.12-slim`, UID `10001` `agentuser`, `/llms.txt` healthcheck), `.dockerignore`, `.env.example`, [SECURITY.md](SECURITY.md), `.github/CODEOWNERS`, `.github/dependabot.yml`, [docs/API_REFERENCE.md](docs/API_REFERENCE.md), [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md), 10-threat STRIDE [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), [ADR-002](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md), [ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md), Phase 2 Control Plane UI specification ([docs/designs/control-plane-ui-spec.md](docs/designs/control-plane-ui-spec.md)), architecture SVG ([docs/assets/gateway-flow.svg](docs/assets/gateway-flow.svg)), [TODOS.md](TODOS.md), [CONTRIBUTING.md](CONTRIBUTING.md), [LICENSE](LICENSE), `.gitignore`, and GitHub issue/PR templates.

### Changed
- Upgraded `SQLiteIdempotencyStore` to schema v2 (`PRAGMA user_version = 2`) with `isolation_level=None`, `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=1000`, `BEGIN IMMEDIATE` `IN_FLIGHT` leases (`in_flight_ttl_seconds=60.0`) fenced by `uuid4` `lease_token`, automatic `v0 -> v2` table-rebuild migration, and SQLite-backed `agent_dry_run_approvals` (`dry_run_ttl_seconds=900.0`).
- Reordered live middleware gates so `Idempotency-Key` lookup runs before `require_dry_run` (`428`), while atomically claiming single-use dry-run approvals inside `BEGIN IMMEDIATE` (restoring the approval on `>= 400` or uncaught exceptions) and consuming approvals on every live mutating `2xx` response.
- Decomposed `sdk.py`, `store.py`, `telemetry.py`, `rpc.py`, `openapi.py`, `security.py`, and `console.py` so every function satisfies `CC <= 5` (`Ruff C90`), added `TypeAdapter` query/path validation during `X-Dry-Run: true`, compiled Starlette `route.path_format` and `param_convertors` (`{id:int}`, `{p:path}`), and switched cached replays to `starlette.responses.Response` to preserve `204 No Content`, multi-value `raw_headers`, and `background` tasks.
- Rescued unhandled exceptions in dry-run (`500 DRY_RUN_FAILED`), snapshot (`500 SNAPSHOT_FAILED`), live handlers (`500 INTERNAL_ACTION_ERROR`), and all rollback endpoints (`500 RollbackResult(status="partial_failure")` with prefix commits for completed steps).
- Upgraded TypeScript `AgentNativeTSRegistry` (`@agent-native-sdk/typescript`) to full core parity: `orgId` scoping, recursive key-sorted `node:crypto` SHA-256 fingerprints, single-use `requireDryRun` consumption on keyed and keyless calls, renewal-safe bounded FIFO `Map` storage (`maxRecords=1000`, `maxApprovals=1000`), and `404`/`409`/`428` error responses.
- Split GitHub Actions CI (`.github/workflows/ci.yml`) into parallel `python-sdk` (Python 3.12, `ruff check`, `mypy --strict`, `pytest --cov-fail-under=90`, shim verification, and `benchmarks/run_benchmarks.py --check`) and `typescript-sdk` (Node 22 `npm test`) jobs.

### Security
- Added zero-trust constant-time `hmac.compare_digest` API key verification (`api_keys` / `AGENT_SDK_API_KEYS` in `src/agent_native_sdk/security.py`), rejecting unauthenticated calls with `401 AUTHENTICATION_REQUIRED` and cross-tenant `X-Org-Id` spoofing with `403 TENANT_MISMATCH`.
- Enforced `max_body_bytes=1_048_576` (`AGENT_SDK_MAX_BODY_BYTES`) across action routes and `POST /mcp/rpc`, returning `413 PAYLOAD_TOO_LARGE` before buffering unbounded payloads.
- Added recursive sensitive-field masking (`redact_sensitive_data`) across `GET /mcp/records` inspector responses and structured telemetry logs, plus hardened HTTP security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`, and strict `Content-Security-Policy` on `/mcp/console`).
- Gated `POST /mcp/rollback-all` behind `enable_global_rollback: bool = False` (`403 GLOBAL_ROLLBACK_DISABLED` by default) and rejected reuse of already rolled-back idempotency keys with `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK`.
- Enforced URL `path_params` precedence over JSON body fields, URL-encoded RPC path parameters (`urllib.parse.quote(val, safe="")`), gave HTTP headers precedence over `params._meta`, and validated SQL table and column identifiers in `demo_crm.py` against `^[a-zA-Z_][a-zA-Z0-9_]*$`.

## [0.1.0] - 2026-11-25

### Added
- `@agent_action` FastAPI decorator and `AgentNativeSDK` middleware generating `/llms.txt` and `/mcp/tools.json` (`2025-03-26` specification).
- Self-correcting `AgentErrorResponse` interception for Pydantic `422` validation failures and domain `AgentActionError` exceptions with `FieldErrorHint` metadata and `retry_example` payloads ([ADR-001](docs/adr/001-dry-run-and-self-correcting-errors.md)).
- `X-Dry-Run: true` preview execution (`DryRunPreview`) and `require_dry_run` HTTP `428` guard.
- SQLite `Idempotency-Key` deduplication and LIFO compensating rollback endpoints (`POST /mcp/rollback/{idempotency_key}`, `POST /mcp/transactions/{transaction_id}/rollback`, `POST /mcp/rollback-all`).
- Initial TypeScript `AgentNativeTSRegistry` package (`typescript/src/index.ts`).
- 10-action Demo CRM (`examples/demo-crm/`) and deterministic 10-task benchmark harness (`src/agent_native_sdk/eval_harness.py`) achieving `100.0%` task completion vs `70.0%` raw REST baseline, `-62.29%` token usage, `-87.88%` retries, and `100.0%` database state restoration.

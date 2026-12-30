# agent-native-control-plane

Control-plane service for AgentNativeSDK — ingestion API for the
`agent-sdk-egress/1` wire contract, org ingestion keys, the
Fleet → Cluster → Org → Records read path, pull-topology
federation of customer-reachable plane instances, and
control-actuate grants over the SDK `/mcp` reversibility surface.

Landed: ingestion spine (T11b.1, ADR-010) + pull leg (T11b.2, ADR-011)
+ control-actuate (T11b.3, ADR-012) + operator sessions & RBAC
(T11b.4, ADR-013) + console shell & self-host packaging (T11b.5,
ADR-014) + dual-track billing (T11b.6, ADR-015) + the approval ledger
(T11b.7, ADR-016). A remote approve/deny API remains an explicit
non-goal — see ADR-016.

## Run

```bash
uvicorn agent_native_control_plane.app:create_app --factory
# Postgres: PLANE_DSN=postgresql://... python -m agent_native_control_plane
```

Self-host image (build context is the repo root — the plane wheel
depends on the SDK wheel):

```bash
docker build -f control-plane/Dockerfile -t agent-native-plane:0.1.0 .
docker run --rm -p 8400:8400 -v plane_data:/data \
  -e PLANE_BOOTSTRAP_TOKEN=<random-secret> \
  agent-native-plane:0.1.0
# console at http://localhost:8400/console
```

Non-root (UID 10001), SQLite persisted on the `/data` volume,
healthchecked on `/v1/health`. For Postgres set `PLANE_DSN` — the
image carries `psycopg`. A TLS-terminating proxy in front must forward
`X-Forwarded-Proto` correctly or session cookies downgrade off
`Secure` (ADR-013).

Compose quickstart (plane + Postgres):

```bash
cd control-plane
PLANE_BOOTSTRAP_TOKEN=$(openssl rand -hex 32) \
POSTGRES_PASSWORD=$(openssl rand -hex 24) \
  docker compose up --build
```

Env: `PLANE_DSN` (Postgres; default local SQLite file),
`PLANE_BOOTSTRAP_TOKEN` (required to mint org keys),
`PLANE_QUARANTINE_SECONDS` (default 300),
`PLANE_PULL_MASTER_KEY` (urlsafe-b64 32-byte key — required to register
pull clusters; generate with `python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`),
`PLANE_PULL_INTERVAL_SECONDS` (>0 enables the background pull loop),
`PLANE_INGEST_RATE_PER_MIN` (per-org ingest events/min cap, default
10000; ≤0 disables — in-memory fixed window, per replica),
`PLANE_RETENTION_DAYS` (governance-metadata window, default 395),
`PLANE_AUDIT_RETENTION_DAYS` (operator-audit window, default 731;
≤0 disables each sweep),
`PLANE_LICENSE_PUBLIC_KEY` (urlsafe-b64 Ed25519 verify key — required
to install license keys), `PLANE_STRIPE_WEBHOOK_SECRET` (`whsec_...` —
required for the Stripe webhook ingress),
`PLANE_SMTP_HOST`/`PLANE_SMTP_PORT` (default 587)/`PLANE_SMTP_FROM`/
`PLANE_SMTP_USER`/`PLANE_SMTP_PASSWORD`/`PLANE_SMTP_STARTTLS` (default
true) — the SMTP relay for `mailto:` alert destinations (§7.8
notification path; absent host disables the channel).

## Operator sessions (ADR-013, spec §3 D36)

`POST /v1/auth/bootstrap` creates the first Owner (single-use,
`X-Admin-Token`-guarded, only while zero operators exist) and returns a
copy-once `ans_op_` secret. `POST /v1/auth/login` issues a server-side
session — `ans_session` HttpOnly+SameSite=Lax cookie, SHA-256-salted at
rest, idle 12h / absolute 7d. Roles: `owner` (user administration under
`/v1/auth/users*` — mint/disable/enable/role/logout-all), `operator`
(mutation surfaces), `auditor` (read-only — `INSUFFICIENT_ROLE` on
mutations). Minted and bootstrap credentials are `must_rotate`-gated
until `POST /v1/auth/rotate`; five failed logins lock the account for
15m. Sessions authenticate every read+admin surface alongside
`X-Admin-Token` (the machine path); privilege changes revoke sessions.
`POST /v1/auth/logout-all` revokes all but the caller's session.

## Console (ADR-014)

`GET /console` serves the zero-build operator console — a
self-contained HTML page that drives the session-authed JSON API
(`default-src 'none'` CSP, no external assets). Covers login +
session-expired + lockout interstitials, forced rotation, fleet
grid/org rollup, records drill with `since_seq` paging + server-side
`cluster_id`/`org_id` filters, org-key mint/list, pull topology
(suspend/resume), actuate grants + invoke, the operator audit trail,
quarantined-event inspection, owner-only operator management, and an
owner-only Billing view; auditors see read views only. The
Approvals view (expiry-ordered TTL countdowns, amber under 120 s,
pending/consumed/expired pills) sits under Govern after Fleet.

## Status surface (§7.8)

`GET /status` serves an operator-facing status page and `GET /v1/status`
its JSON feed — unauthenticated and coarse by design: component states
(store / ingest / pull federation) plus affected counts, no org or
cluster identifiers. `ingest` reports `degraded` when any cluster has
been quiet past the 15-minute `ingest_outage` threshold; the same
derivation fires the `ingest_outage` alert condition that `mailto:`
destinations deliver as customer notification email.

## Read path

Session-authed reads are tenant-wide; `ingest-read` org keys pin to
their binding. `GET /v1/clusters`, `GET /v1/orgs`,
`GET /v1/records?org_id=&cluster_id=&since_seq=` (org required for
sessions, `since_seq` paging), `GET /v1/quarantine?org_id=` — PENDING
events past the quarantine bound, invisible to `/v1/records` —
`GET /v1/audit?org_id=` — the `operator_audit` trail —
`GET /v1/events?org_id=&cluster_id=&kind=` — the raw egress stream
(all kinds/states + `gap_markers`/`quarantined_pending` counters,
spec §4.8) — and `GET /v1/actuate/actions` — the actuate action
contract.

## Approval ledger (ADR-016, spec §4.4)

`GET /v1/approvals?org_id=&state=` derives the dry-run approval queue
from `ingest_events` — the SDK emits `approval.granted` (settled
`COMMIT_CONFIRMED`) on every dry-run grant and threads
`request_fingerprint` into `record.committed` payloads; the plane
joins them into expiry-ordered pending/consumed/expired rows with
`ttl_remaining_seconds` rendered at read time. `consumed` is a
historical fact and wins over `expired`.

## Dual-track billing (ADR-015, spec §4.9/§4.10/§7.7)

**Flat track (primary, TD-3a):** an offline Ed25519-signed license key
(`ans_lic_<b64url-payload>.<b64url-sig>`; payload carries
`license_id`, `org_scope`, `seats`, `clusters`, `issued_at`,
`expires_at`). `POST /v1/billing/license` verifies against
`PLANE_LICENSE_PUBLIC_KEY` — fully offline, no phone-home — and
installs the single active license (409 on duplicate);
`GET /v1/billing/license` reports `none|active|grace|expired` plus
seats/clusters *used* vs. entitled (14-day grace window);
`DELETE` revokes. License state is reported, never enforced — billing
is commercial telemetry, not a kill switch. Issuance is a separate
operator-side tool; the plane cannot mint entitlement.

**Metered track:** `GET /v1/billing/usage?month=YYYY-MM` aggregates
`ingest_events` per org (`events_total`, `committed_records`) — usage
is derived from the dedupe table, no separate metering pipeline.
`POST /v1/billing/stripe-webhook` authenticates on
`Stripe-Signature` alone (`t=,v1=` HMAC-SHA256 over `t.payload`, 300 s
timestamp tolerance — the caller is Stripe, not a session), persists
verified events to `billing_events`, and dedupes replays by
`event_id`. Payloads stay server-side.

All billing routes require an owner session or `X-Admin-Token`
(`403 INSUFFICIENT_ROLE` for operator/auditor); the Stripe webhook is
signature-authed instead. `license.install`/`license.revoke` and every
webhook event are audit-logged.

## Pull topology (ADR-011)

`POST /v1/pull/clusters` registers a customer endpoint + pull credential;
the plane polls its `/v1/records` with a forward-only `since_seq`
watermark and re-ingests through the push dedupe path. Admin surface
(also bootstrap-token guarded): list, manual `POST .../poll`,
`suspend`/`resume` (kill switch), `DELETE` (deregisters + revokes the
credential). Every mutation writes an `operator_audit` row.

## Control-actuate (ADR-012)

`POST /v1/actuate/clusters/{cluster_id}/grants` issues a per-cluster
invoke grant (`allowed_actions` allowlist over `rollback.preview`,
`rollback.record`, `rollback.transaction_preview`,
`rollback.transaction`, `rollback.all`); the customer SDK API key is
stored AES-256-GCM in `pull_credentials` and presented as Bearer on
invoke. Actuate is pull-gated — a grant requires a registered pull
cluster. `POST /v1/actuate/clusters/{cluster_id}/invoke` runs an
allowlisted action; `suspend`/`resume`/`DELETE` on
`/v1/actuate/grants/{grant_id}` is the kill switch. Every invoke —
allowed or denied — writes a full `operator_audit` row.

## Incident runbooks (`runbooks/`)

Spec §7.8 — self-host incidents are customer-managed; `runbooks/` ships
pre-written templates: master incident record, ingest-outage runbook
(>15 min customer notification), security-incident runbook (72h DPA
disclosure), and customer-facing email templates. All referenced plane
endpoints exist on this API surface.

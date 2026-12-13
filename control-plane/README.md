# agent-native-control-plane

Control-plane service for AgentNativeSDK — ingestion API for the
`agent-sdk-egress/1` wire contract, org ingestion keys, the
Fleet → Cluster → Org → Records read path, pull-topology
federation of customer-reachable plane instances, and
control-actuate grants over the SDK `/mcp` reversibility surface.

Landed: ingestion spine (T11b.1, ADR-010) + pull leg (T11b.2, ADR-011)
+ control-actuate (T11b.3, ADR-012) + operator sessions & RBAC
(T11b.4, ADR-013) + console shell (T11b.5, ADR-014).
Billing and packaging follow.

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

Env: `PLANE_DSN` (Postgres; default local SQLite file),
`PLANE_BOOTSTRAP_TOKEN` (required to mint org keys),
`PLANE_QUARANTINE_SECONDS` (default 300),
`PLANE_PULL_MASTER_KEY` (urlsafe-b64 32-byte key — required to register
pull clusters; generate with `python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`),
`PLANE_PULL_INTERVAL_SECONDS` (>0 enables the background pull loop).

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
grid/org rollup, records drill with `since_seq` paging, and org-key
mint/list; auditors see read views only. Approvals, egress, and
billing views land with their backing surfaces.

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

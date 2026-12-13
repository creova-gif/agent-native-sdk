# agent-native-control-plane

Control-plane service for AgentNativeSDK — ingestion API for the
`agent-sdk-egress/1` wire contract, org ingestion keys, the
Fleet → Cluster → Org → Records read path, pull-topology
federation of customer-reachable plane instances, and
control-actuate grants over the SDK `/mcp` reversibility surface.

Landed: ingestion spine (T11b.1, ADR-010) + pull leg (T11b.2, ADR-011)
+ control-actuate (T11b.3, ADR-012).
UI, operator sessions, billing, and packaging follow.

## Run

```bash
uvicorn agent_native_control_plane.app:create_app --factory
# Postgres: PLANE_DSN=postgresql://... python -m agent_native_control_plane
```

Env: `PLANE_DSN` (Postgres; default local SQLite file),
`PLANE_BOOTSTRAP_TOKEN` (required to mint org keys),
`PLANE_QUARANTINE_SECONDS` (default 300),
`PLANE_PULL_MASTER_KEY` (urlsafe-b64 32-byte key — required to register
pull clusters; generate with `python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`),
`PLANE_PULL_INTERVAL_SECONDS` (>0 enables the background pull loop).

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

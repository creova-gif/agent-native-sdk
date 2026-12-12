# agent-native-control-plane

Control-plane service for AgentNativeSDK — ingestion API for the
`agent-sdk-egress/1` wire contract, org ingestion keys, and the
Fleet → Cluster → Org → Records read path.

MVP slice (T11b.1, ADR-010): ingestion spine only. UI, operator
sessions, pull path, billing, and packaging follow.

## Run

```bash
uvicorn agent_native_control_plane.app:create_app --factory
# Postgres: PLANE_DSN=postgresql://... python -m agent_native_control_plane
```

Env: `PLANE_DSN` (Postgres; default local SQLite file),
`PLANE_BOOTSTRAP_TOKEN` (required to mint org keys),
`PLANE_QUARANTINE_SECONDS` (default 300).

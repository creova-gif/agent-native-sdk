# ADR-010: Control-plane package layout and T11b MVP slice

- **Status:** Accepted
- **Owner:** Justin Mafie

## Context

EXP-A (T11b) is the hosted control plane — ingestion API + Next.js UI +
Postgres + dual-track billing + self-host packaging per
`docs/designs/control-plane-ui-spec.md` (D20: separate ingestion API,
D21: `control-plane/` in-repo). It was demand-gated under TD-2a, which
explicitly permits starting on "a narrower MVP slice." The owner
directed product work to proceed, so the slice question is which part
delivers the spine every other component hangs on.

The T8 egress sidecar already emits `EgressFlushPayload` batches on the
`agent-sdk-egress/1` envelope — the ingestion API is the missing
counterparty. Nothing else in EXP-A works until it exists: the UI
renders ingested records, billing meters ingested events, the connect
ceremony mints keys the ingest path validates.

PLANE-LAYOUT was pending in the review plan: `control_plane/` package
in this repo vs a sibling repository.

## Decision

**Layout:** `control-plane/` top-level directory in this repo
(D21) containing a separate distribution `agent-native-control-plane`
with its own `pyproject.toml`, deps (`fastapi`, `pydantic`, `httpx`;
optional `[pg]` = `psycopg`), tests, and lint/type config. It depends
on `agent-native-sdk` for shared wire constants
(`EGRESS_SCHEMA_VERSION`) rather than re-declaring them.

**MVP slice (T11b.1):** the ingestion spine, no UI:

- `PlaneStore` protocol with `SQLitePlaneStore` (dev/test/self-host-lite)
  and `PostgresPlaneStore` (production; `[pg]` extra) — mirrors the
  SDK's own multi-backend store pattern.
- Org ingestion keys: `POST /v1/keys` mint (copy-once secret,
  SHA-256+salt hashed at rest, scopes), `DELETE` revoke.
- `POST /v1/ingest/events`: Bearer key auth with org binding
  (`ORG_SCOPE_MISMATCH` typed 403), `schema_version` major gate
  (`SCHEMA_VERSION_UNSUPPORTED` typed 415), `event_uuid` dedupe with
  forward-only state machine (PENDING → COMMIT_CONFIRMED | ABORTED,
  never regress; re-delivery idempotent), batch cap ≤500 events.
- Read path for the Fleet→Cluster→Org→Records IA:
  `GET /v1/clusters`, `GET /v1/orgs`,
  `GET /v1/records?org_id&since_seq&limit` — quarantine-aware
  (PENDING older than `PLANE_QUARANTINE_SECONDS` surfaces as
  `quarantined`, never inferred as absent or committed).

**Explicitly deferred within EXP-A:** Next.js UI (D17), operator
session/OIDC authn (D36 — keys endpoint is bootstrap-token-guarded
meanwhile), pull path + control-actuate, billing both tracks, alert
webhooks, self-host packaging, rate limiting beyond batch/body caps.

## Alternatives Considered

- **UI-first:** rejected — a UI over an empty store demos nothing; the
  spine is the dependency of every other component.
- **Sibling repo:** rejected for the MVP — wire-contract drift risk
  (two repos could let `agent-sdk-egress/1` fork silently); a shared
  repo keeps the constant single-sourced. Revisit when the plane has
  independent release cadence needs.
- **Postgres-only store:** rejected — a deterministic SQLite lane keeps
  the contract testable without live services, matching the SDK's own
  store-family convention.

## Consequences & Failure Modes

- Plane package carries its own mypy/ruff config — the repo's strict
  standards apply but the SDK wheel is unchanged (zero-dep posture
  intact; the wheel audit continues to prove it).
- Ingest auth is per-org key only in this slice — no operator sessions;
  the keys endpoint is guarded by a bootstrap admin token env var and is
  explicitly not the D36 surface.
- PENDING-quarantine is a derived read-time view, not a stored flag —
  a quarantined event that later confirms resolves itself with no
  migration or sweeper job.

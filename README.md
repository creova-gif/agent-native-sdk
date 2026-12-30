# AgentNativeSDK

[![CI](https://github.com/creova-gif/agent-native-sdk/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version 0.3.0](https://img.shields.io/badge/Version-0.3.0-10B981.svg)](pyproject.toml)
[![Coverage 93%](https://img.shields.io/badge/Coverage-93%25-10B981.svg)](.github/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](pyproject.toml)
[![Node 22+ / TypeScript](https://img.shields.io/badge/Node_22%2B-TypeScript-3178C6.svg)](typescript/package.json)
[![MCP 2025-03-26](https://img.shields.io/badge/MCP-2025--03--26-38BDF8.svg)](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md)

`AgentNativeSDK` turns FastAPI and TypeScript (Next.js, Hono, Cloudflare Workers, Bun, Deno) applications into multi-tenant, agent-safe interfaces with `/llms.txt`, `/mcp/tools.json`, Streamable HTTP `POST /mcp/rpc` (JSON-RPC 2.0), zero-decorator OpenAPI route onboarding, single-use `X-Dry-Run` previews, pluggable `IdempotencyStore` backends (`SQLite` WAL, `PostgreSQL`, `Redis` & `InMemory`), redacted field-level `409` payload diffs, non-destructive rollback previews, per-tenant token-bucket rate limiting (`429`), OpenMetrics (`GET /mcp/metrics`), zero-trust `api_keys`/JWT tenant auth (HS256 + JWKS RS256/ES256), and an embedded WCAG 2.1 AA Governance Console (`/mcp/console`).

> **Package scope.** The Python package (`agent-native-sdk`) is the governed gateway — it mounts middleware into your FastAPI app. The TypeScript package (`@agent-native-sdk/typescript`) is a **client/registry** (`AgentNativeTSRegistry`): you register actions and mount `createFetchHandler()` inside your own Fetch-based server (Next.js, Hono, Cloudflare Workers). It is not a standalone gateway transport — a hosted TS transport is on the roadmap.

![AgentNativeSDK Gateway Architecture](docs/assets/gateway-flow.svg)

## Overview

Standard REST APIs fail autonomous AI agents in four predictable ways: terse `400`/`409`/`422` errors force multi-turn guessing, mutating endpoints write immediately without state-diff previews, mid-workflow failures leave partial state behind without safe rollback inspection, and runaway agent loops can starve co-hosted tenants.

`AgentNativeSDK` wraps existing routes at the ASGI or Web `Request`/`Response` Fetch boundary so agents discover tools in a single read, preview mutations and rollbacks safely before committing, recover from validation or payload-mismatch errors in one turn, respect deterministic `Retry-After` tenant rate limits, and undo multi-step transactions cleanly.

## Core Capabilities

- **Dual Agent Discovery (`/llms.txt` & `/mcp/tools.json`):** Generates token-compact Markdown instructions at `GET /llms.txt` and MCP `2025-03-26` tool schemas with `readOnlyHint`, `destructiveHint`, `idempotentHint`, `supportsDryRun`, and `supportsRollback` annotations at `GET /mcp/tools.json`.
- **Streamable HTTP MCP JSON-RPC 2.0 (`POST /mcp/rpc`):** Executes `ping`, `initialize`, `notifications/*` (`202`), `tools/list`, and `tools/call` over FastAPI `ASGITransport` or TypeScript `createFetchHandler()`, splitting declared query parameters from JSON bodies and URL-encoding path parameters.
- **Pluggable `IdempotencyStore` Protocol (`SQLite` WAL & `InMemory`):** Ships a runtime-checkable 19-method `IdempotencyStore` protocol ([ADR-004](docs/adr/004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md)) with two production implementations: single-host persistent `SQLiteIdempotencyStore` (`WAL` mode, `BEGIN IMMEDIATE`, `uuid4` `lease_token` fencing) and zero-disk `InMemoryIdempotencyStore` (bounded FIFO `max_records=5000`, `lease_token` fencing) for stateless edge deployments.
- **Redacted Field-Level `409` Diffs & Non-Destructive Rollback Previews:** Computes `{added, removed, changed, changed_fields}` on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` with recursive secret masking on both `constraints.diff` and `retry_example`, and exposes read-only `GET /mcp/rollback/{idempotency_key}/preview` and `GET /mcp/transactions/{transaction_id}/preview-rollback` (`RollbackPreview`) before executing LIFO rollbacks.
- **Embedded WCAG 2.1 AA Governance Console (`GET /mcp/console`):** Zero-build operator UI (backed by redacted `GET /mcp/records` and `GET /mcp/approvals`) featuring strict `Content-Security-Policy`, live `<dialog>` rollback impact previews, WCAG 2.4.3 focus trapping and trigger restoration, `>= 40px` touch targets, timeline status/transaction filters, and one-click JSON-RPC `curl` export ([ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md)).
- **Zero-Trust Tenant Auth, Payload Guard & Rate Limiting:** Verifies `Authorization: Bearer` / `X-API-Key` credentials in constant time (`hmac.compare_digest` in Python, SHA-256 `timingSafeEqual` in TypeScript -> `401` / `403 TENANT_MISMATCH`), rejects oversized bodies (`max_body_bytes=1_048_576` -> `413 PAYLOAD_TOO_LARGE`), and enforces per-tenant token-bucket limits (`rate_limit_rps`, `rate_limit_burst` -> `429 RATE_LIMIT_EXCEEDED` with `Retry-After` and `X-RateLimit-*` headers).
- **Progressive Rollout (`AGENT_SDK_MODE`) & OpenMetrics (`GET /mcp/metrics`):** Supports `enforcing` (default), `shadow` (observation-only rollout), and `disabled` (instant incident kill-switch) across Python and TypeScript, plus W3C `traceparent` `4xx -> 2xx` self-healing diagnostics (`GET /mcp/diagnostics`) and Prometheus `0.0.4` text exposition (`GET /mcp/metrics`).

## Installation & Container Runtime

### Python (3.12+)

Using [`uv`](https://docs.astral.sh/uv/):

```bash
uv pip install -e ".[dev]"
```

Using `pip`:

```bash
pip install -e ".[dev]"
```

### TypeScript (Node 22+)

Requires **Node.js 22+**. The package ships TypeScript source and runs via Node's type stripping — invoke tests/scripts with `node --experimental-strip-types`, or compile to your target first. `package.json` declares `"engines": { "node": ">=22.0.0" }`; a prebuilt dist fallback is tracked on the roadmap.

```bash
cd typescript
npm test   # node --experimental-strip-types test/sdk.test.ts
```

### Docker (Non-Root `python:3.12-slim` Container)

Build and run the reference Demo CRM gateway + `/mcp/console` on port `8000` (runs as UID `10001` `agentuser` with persistent SQLite WAL volume `/data`):

```bash
cp .env.example .env
docker build -t agent-native-sdk:0.3.0 .
docker run --rm -p 8000:8000 -v agent_sdk_data:/data agent-native-sdk:0.3.0
```

Then open `http://localhost:8000/mcp/console`, `http://localhost:8000/mcp/metrics`, `http://localhost:8000/llms.txt`, or `http://localhost:8000/mcp/tools.json`.

## Quickstart

**Target: first governed action in ≤ 10 minutes** (TTHW, DX-1). The loop below — install, mount, dry-run, live call, rollback — is the product's signature: an agent previews a mutation, commits it, and undoes it without guessing.

```bash
pip install -e ".[dev]"
PYTHONPATH=src uvicorn examples.quickstart.app:app --port 8000
```

`examples/quickstart/app.py` is a complete governed gateway: one `PATCH /crm/deals/{deal_id}/stage` action with dry-run enforcement, snapshot/rollback, rate limiting, and tenant auth. Then:

```bash
# 1. Discovery — the agent-facing surface
curl -s http://localhost:8000/llms.txt
curl -s http://localhost:8000/mcp/tools.json -H "Authorization: Bearer ansdk_live_quickstart"

# 2. Dry-run preview — validates + returns a state diff, mutates nothing
curl -s -X PATCH http://localhost:8000/crm/deals/deal_1/stage \
  -H "Authorization: Bearer ansdk_live_quickstart" \
  -H "X-Dry-Run: true" -H "Content-Type: application/json" \
  -d '{"stage": "proposal"}'

# 3. Live call — Idempotency-Key + transaction grouping
curl -s -X PATCH http://localhost:8000/crm/deals/deal_1/stage \
  -H "Authorization: Bearer ansdk_live_quickstart" \
  -H "Idempotency-Key: deal-1-stage-1" \
  -H "X-Agent-Transaction-Id: tx_demo_1" \
  -H "Content-Type: application/json" \
  -d '{"stage": "proposal"}'

# 4. Roll back the whole transaction (LIFO)
curl -s -X POST http://localhost:8000/mcp/transactions/tx_demo_1/rollback \
  -H "Authorization: Bearer ansdk_live_quickstart"
```

Every `4xx`/`5xx` response carries `fix`, `hint`, `retryable`, `sideEffects`, and (on `5xx`) `traceId`/`requestId` — agents self-heal from the error body alone. Operator UI at `http://localhost:8000/mcp/console`, metrics at `/mcp/metrics`, diagnostics at `/mcp/diagnostics`.

### 1. FastAPI Gateway with Zero-Trust `api_keys` & Per-Tenant Rate Limiting

```python
from fastapi import FastAPI
from pydantic import BaseModel, Field
from agent_native_sdk import AgentNativeSDK, agent_action

app = FastAPI()
sdk = AgentNativeSDK(
    app_name="AcmeCRM",
    base_url="https://api.acmecrm.io",
    db_path="acmecrm_agent.db",
    api_keys={"ansdk_live_acme_token": "org_acme"},
    rate_limit_rps=25.0,
    rate_limit_burst=50,
    max_body_bytes=1_048_576,
    mode="enforcing",
)


class DealStageUpdate(BaseModel):
    stage: str = Field(..., pattern="^(qualified|proposal|closed_won)$")


@app.patch("/crm/deals/{deal_id}/stage")
@agent_action(
    name="advance_deal_stage",
    description="Transition a deal to a valid pipeline stage.",
    require_dry_run=True,
    snapshot_fn=lambda payload: {"previous_stage": "qualified"},
    rollback_fn=lambda payload, snap, resp: {"restored_stage": snap["previous_stage"]},
    side_effects=["updates_deal_stage"],
)
async def advance_deal_stage(deal_id: str, body: DealStageUpdate) -> dict[str, str]:
    return {"deal_id": deal_id, "stage": body.stage}


sdk.mount(app)
```

### 2. Zero-Decorator Onboarding & Stateless Edge Store (`InMemoryIdempotencyStore`)

```python
from fastapi import FastAPI, Response
from agent_native_sdk import AgentNativeSDK, InMemoryIdempotencyStore

app = FastAPI()


@app.get("/items/{item_id:int}", tags=["inventory"])
async def get_item(item_id: int) -> dict[str, int]:
    return {"item_id": item_id}


@app.delete("/items/{item_id:int}", status_code=204, tags=["inventory"])
async def delete_item(item_id: int) -> Response:
    return Response(status_code=204)


sdk = AgentNativeSDK(
    app_name="InventoryEdgeAPI",
    store=InMemoryIdempotencyStore(max_records=5000, max_approvals=5000),
    mode="shadow",
)
sdk.import_openapi_routes(app, include_tags=["inventory"])
sdk.mount(app)
```

`import_openapi_routes` is intentionally conservative: undecorated routes get HTTP-verb safety defaults (GET/HEAD/OPTIONS → read-only, everything else → mutating with snapshot requirements documented in [docs/API_REFERENCE.md](docs/API_REFERENCE.md)). The documented primary entry point is the bound method `sdk.import_openapi_routes(app, ...)`; the module-level `import_openapi_routes(sdk, app, ...)` function is the same implementation and remains exported for advanced composition.

### 3. TypeScript Web Fetch Gateway (`Next.js App Router` / `Hono` / `Cloudflare Workers`)

```typescript
import { AgentNativeTSRegistry } from "@agent-native-sdk/typescript";

const registry = new AgentNativeTSRegistry({
  appName: "AcmeCRM-Edge",
  apiKeys: { ansdk_live_acme_token: "org_acme" },
  rateLimitRps: 25,
  rateLimitBurst: 50,
  mode: "enforcing",
});

registry.registerAction({
  name: "archive_contact",
  description: "Archive a CRM contact after preview.",
  method: "DELETE",
  path: "/crm/contacts/{contactId}",
  destructive: true,
  requireDryRun: true,
  inputSchema: { type: "object", required: ["contactId"] },
  snapshot: (input) => ({ contactId: input.contactId, active: true }),
  rollback: (_input, snap) => ({ restoredContact: snap.contactId }),
  handler: (input) => ({ archived: input.contactId }),
});

const fetchHandler = registry.createFetchHandler();

export const GET = fetchHandler;
export const POST = fetchHandler;
export const DELETE = fetchHandler;
```

### 4. Distributed Stores (PostgreSQL / Redis)

For multi-pod deployments swap the default SQLite store for a shared backend — the `IdempotencyStore` protocol is identical across implementations:

```python
from agent_native_sdk import PostgresIdempotencyStore, RedisIdempotencyStore

# PostgreSQL (psycopg connection or factory)
store = PostgresIdempotencyStore(conn_or_factory="postgresql://user:pass@host/db")

# Redis
store = RedisIdempotencyStore(client=redis_client)  # redis-py client

sdk = AgentNativeSDK(app_name="AcmeCRM", store=store)
```

Both enforce the same `lease_token` fencing and in-flight TTL semantics as SQLite WAL; expired Redis sequence gaps surface as explicit markers, never silent skips.

#### Record sequence & audit export (`iter_records_range`)

Every record carries a monotonic `record_seq` allocated by the store when the record is first persisted (at reservation on Python backends, at commit on the TypeScript in-memory registry). `iter_records_range(org_id, seq_lo, seq_hi, *, limit=500)` returns a `RecordRangePage(records, next_since_seq, gaps)` for pull-based audit export — pass `next_since_seq` back as `seq_lo` to continue paging. Sequence semantics are **store-global allocation order**, not a dense per-org counter: on SQLite/PostgreSQL/InMemory the sequence is shared across orgs, so missing numbers inside a range belong to other tenants and are *not* reported as gaps; on Redis the sequence is per-org, so `gaps` explicitly lists sequence numbers whose records expired via TTL. Keyless mutations (`Idempotency-Key` absent) never create records — audit export therefore covers keyed mutations only; wire `X-Transaction-Id` for cross-request grouping.

#### Versioned manifests & audit export (EXP-E)

Two governance surfaces ride on the same org-scoped auth as every `/mcp/*` route — there is deliberately no org query parameter, so a caller can only ever see its own tenant:

- **Versioned tool manifests** — `POST /mcp/manifests/{name}` publishes a semver snapshot (`{"version": "1.2.3"}` with optional `spec`; omitted spec snapshots the live tools manifest), superseding the prior `PUBLISHED` version (`DRAFT → PUBLISHED → SUPERSEDED`). `GET /mcp/manifests/{name}`, `GET .../versions/{version}`, `GET .../diff?base=&target=`, and `POST .../rollback` cover inspection and restore. Conflicts (`409 MANIFEST_VERSION_CONFLICT`) and unknown-version rollbacks (`404`) fail loudly.
- **Audit export** — `GET /mcp/audit/export?from_seq=&to_seq=` streams canonical JSONL of the caller org's records (bounded by `EXPORT_MAX_RANGE`) with `X-Export-Id`/`X-Export-Schema` headers. The export is **unsigned by design (D11)**: integrity is a recomputable SHA-256 checksum manifest recorded only when the stream completes — `GET /mcp/audit/exports` lists exports and `GET /mcp/audit/exports/{export_id}` returns the manifest. Verify offline with `verify_export_files(jsonl, manifest)` or `python -m agent_native_sdk.manifest verify <file>.jsonl`.

Programmatic access uses the same stores: `ManifestRegistry`/`InMemoryManifestStore`/`SQLiteManifestStore` for manifests, and `AuditExporter` + `write_export_files` for file exports.

#### Async store face (`wrap_async_store`)

Synchronous stores block the event loop while they wait on store I/O. `wrap_async_store(store, *, max_workers=8, max_pending=None)` wraps any `IdempotencyStore` in a dual-face adapter: the sync face delegates unchanged, and `store.aio` exposes an `AsyncIdempotencyStore` whose calls are dispatched onto a dedicated bounded `ThreadPoolExecutor`. `AgentNativeSDK` automatically prefers the `.aio` face on its async store call sites (reservations, commits, aborts, rollback claims, previews, health ping), so async handlers never block on store I/O — no `asyncpg`/`redis.asyncio` required. Backpressure is bounded by a per-loop semaphore (`max_pending`, default `max_workers`): a cancelled waiter is never enqueued, while a call cancelled *after* dispatch is shielded to completion so a worker never races a compensating abort. Call `await sdk.aclose()` (or `store.aclose()`) on shutdown to drain the executor.

#### Egress outbox sidecar (EXP-A)

Set `egress_db_path` to enable the durable egress outbox (`sdk_egress_queue.db`, SQLite WAL). Every committed keyed mutation emits a `record.committed` event through the `PENDING → COMMIT_CONFIRMED → FLUSHED` state machine (plus `ABORTED` tombstones) so a control plane can reconcile gateway state without ever touching the request path:

```python
sdk = AgentNativeSDK(app_name="AcmeCRM", egress_db_path="/var/lib/sdk/egress.db",
                     cluster_id="prod-us-east")
```

The envelope carries an `event_uuid` independent of `Idempotency-Key`, `schema_version`, immutable `cluster_instance_id`, display `cluster_id`, `org_id`, backend-issued `record_seq`, and `occurred_at` — metadata only, never request/response bodies. Delivery is at-least-once via `EgressClient.flush_once()`/`flush_all()` against a plane endpoint with `claim_batch(worker_id, fencing_token)` multi-worker fencing; the plane dedupes on `event_uuid` and quarantines `PENDING` events until the commit marker arrives. Sidecar failures are best-effort: appends that fail increment `append_lost_total` and never block or fail the record commit; a full buffer drops new events (stop-new) and emits a coalesced `gap.marker` so billing can reconcile under-counts. Orphaned `PENDING` rows are resolved against the record store at mount (`reconcile_pending`). Metrics surface on `GET /mcp/metrics` as `agent_egress_buffer_depth`, `agent_egress_flushed_total`, `agent_egress_dropped_total`, and `agent_egress_append_lost_total`. See `docs/adr/007-egress-outbox-sidecar.md`.

### 5. JWT Federation (HS256 kid rotation & JWKS RS256/ES256)

```python
from agent_native_sdk import JWTVerifier, RemoteJWKSFetcher

# HS256 with per-tenant key rotation via kid
verifier = JWTVerifier(
    secrets_by_kid={"k1": "...", "k2": "..."},
    issuer="https://idp.example.com",
    audience="agent-native-sdk",
    org_claim="org_id",
)

# Asymmetric RS256/ES256 via remote JWKS (requires the 'crypto' extra)
fetcher = RemoteJWKSFetcher("https://idp.example.com/.well-known/jwks.json",
                            allowed_hosts={"idp.example.com"})
verifier = JWTVerifier(
    public_keys_by_kid=fetcher.key_view,  # live-rotating view
    issuer="https://idp.example.com",
    allowed_algorithms=frozenset({"RS256", "ES256"}),
)

sdk = AgentNativeSDK(app_name="AcmeCRM", jwt_verifier=verifier)
```

JWKS fetches are streamed under a 256 KB cap, pinned to the resolved IP (DNS-rebinding defense), background-refreshed, and fail closed on unknown `kid`. Install the crypto extra for asymmetric verification: `pip install "agent-native-sdk[crypto]"`.

### 6. Inspect Rollback Impact Before Executing Undo

```bash
curl -sS http://localhost:8000/mcp/transactions/tx_99/preview-rollback \
  -H "Authorization: Bearer ansdk_live_acme_token"
```

## Configuration & Protocol Headers

### `AgentNativeSDK` Options

| Option | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `app_name` | `str` | `"SaaS Agent API"` | Service title emitted in `/llms.txt`, `/mcp/tools.json`, `/mcp/console`, and `initialize`. |
| `app_version` | `str` | `"0.3.0"` | Semantic version advertised in manifests and MCP server info. |
| `base_url` | `str` | `"http://localhost:8000"` | Canonical base URL rendered in `/llms.txt` endpoint instructions (`AGENT_SDK_BASE_URL`). |
| `db_path` | `str` | `":memory:"` | SQLite file path for default `SQLiteIdempotencyStore` WAL storage (`AGENT_SDK_DB_PATH`). |
| `store` | `IdempotencyStore \| None` | `None` | Custom or `InMemoryIdempotencyStore` instance overriding default SQLite store. |
| `api_keys` | `Mapping[str, str] \| None` | `None` | Constant-time API key map (`{"<token>": "<org_id>"}`) enforcing `401` / `403 TENANT_MISMATCH`. |
| `rate_limit_rps` | `float \| None` | `None` | Per-tenant sustained token refill rate in requests/second (`429 RATE_LIMIT_EXCEEDED`). |
| `rate_limit_burst` | `int \| None` | `None` | Per-tenant token-bucket burst capacity (defaults to `ceil(rate_limit_rps)` when set). |
| `max_body_bytes` | `int` | `1_048_576` | Request body byte ceiling (`413 PAYLOAD_TOO_LARGE`, `AGENT_SDK_MAX_BODY_BYTES`). |
| `mode` | `str \| None` | `"enforcing"` | Governance rollout mode: `"enforcing"`, `"shadow"`, or `"disabled"` (`AGENT_SDK_MODE`). |
| `enable_console` | `bool` | `True` | Mounts `GET /mcp/console`, `GET /mcp/records`, and `GET /mcp/approvals`. |
| `dry_run_ttl_seconds` | `float \| str \| timedelta` | `900.0` | Expiration window for single-use `(org_id, fingerprint)` dry-run approvals. Accepts seconds, `timedelta`, or duration strings (`"15m"`, `"2h"`, `"500ms"`). |
| `in_flight_ttl_seconds` | `float \| str \| timedelta` | `60.0` | Lease duration before a stalled `IN_FLIGHT` reservation can be reclaimed. Same duration-string support. |
| `action_timeout_seconds` | `float \| str \| timedelta \| None` | `None` | Per-action handler timeout (`504 ACTION_TIMEOUT` when exceeded). Same duration-string support. |
| `enable_global_rollback` | `bool` | `False` | Gates `POST /mcp/rollback-all` (`403 GLOBAL_ROLLBACK_DISABLED` when `False`). |
| `egress_db_path` | `str \| None` | `None` | SQLite WAL sidecar path enabling the egress outbox (`sdk_egress_queue.db`); `None` disables egress entirely. |
| `egress_max_pending` | `int` | `50_000` | Max unflushed egress events before stop-new drops + `gap.marker` reconciliation. |
| `cluster_id` | `str` | `"default"` | Display cluster identity stamped on every egress event (fleet attribution). |

### HTTP Protocol Headers

| Header | Direction | Scope / Format | Behavior |
| :--- | :--- | :--- | :--- |
| `Authorization` / `X-API-Key` | Request | `Bearer <token>` or `<token>` | Authenticates caller against `api_keys` and binds principal `org_id`. |
| `X-Org-Id` | Request | Tenant ID (`str`, blank -> `"default"`) | Isolates idempotency keys, fingerprints, approvals, rate limits, metrics, and rollbacks. |
| `X-Dry-Run` | Request | `"true"` \| `"false"` | Validates body/query/path inputs and returns a `200 DryRunPreview` without mutating state. |
| `Idempotency-Key` | Request | Client UUID / token | Deduplicates mutating calls via SHA-256 fingerprint, replays `2xx` responses, and binds snapshots. |
| `X-Agent-Transaction-Id` | Request & Response | Workflow ID (`str`) | Groups multiple mutations into one LIFO rollback unit (`POST /mcp/transactions/{tx_id}/rollback`). |
| `traceparent` | Request | W3C Trace Context | Extracts `trace_id` into structured JSON telemetry logs (`telemetry.py`). |
| `X-Agent-Action` | Response | Action name (`str`) | Emitted on every matched `2xx`, `4xx`, and `5xx` action response. |
| `X-Dry-Run-Executed` | Response | `"true"` \| `"false"` | Confirms whether the response executed in preview mode (`"true"`) or live mode (`"false"`). |
| `X-Idempotent-Replay` | Response | `"true"` \| `"false"` | Indicates whether a `2xx` response was replayed from `IdempotencyStore` (`"true"`). |
| `X-RateLimit-Limit` / `Remaining` | Response | Integer string | Reports tenant token-bucket capacity and remaining tokens when rate limiting is enabled. |
| `Retry-After` | Response (`429`) | Seconds (`int >= 1`) | Deterministic backoff window returned on `429 RATE_LIMIT_EXCEEDED`. |

## Control Plane

`control-plane/` is the self-host companion service the egress outbox feeds: ingestion API for the `agent-sdk-egress/1` wire contract, org ingestion keys, operator sessions & RBAC (ADR-013), pull-topology federation, control-actuate grants over the SDK `/mcp` reversibility surface, derived alert triage with `https:`/`mailto:` destinations (`PLANE_SMTP_*` enables the §7.8 customer-notification email channel), a public status surface at `GET /status` + `/v1/status`, and a zero-build operator console at `GET /console` (ADR-014). Run it with `python -m agent_native_control_plane` or the shipped image / `docker compose` — see [control-plane/README.md](control-plane/README.md).

## Reproducible Benchmark Results

Run the deterministic 10-task Demo CRM benchmark, multi-store (`SQLite` WAL vs `InMemory`) profiler, and 100-request multi-tenant burst load gate locally:

```bash
PYTHONPATH=src:. uv run --python 3.12 python -m benchmarks.run_benchmarks --check
```

Measured on Python `3.12.12` (`Darwin arm64`, `n=200` samples after `40` warmup iterations):

| Metric | Raw REST Baseline | AgentNativeSDK v0.3.0 | Target Bar | Delta / Verdict |
| :--- | :---: | :---: | :---: | :---: |
| **10-task CRM completion rate** | `70.0%` (7 / 10) | **`100.0%`** (10 / 10) | `>= 95.0%` | `+30.0 pp` (Pass) |
| **Total agent turns (10 tasks)** | `31` turns | **`21`** turns | `< Baseline` | `-32.26%` (Pass) |
| **Validation & conflict retries** | `33` retries | **`4`** retries | `>= 50.0%` cut | **`-87.88%`** (Pass) |
| **Tokens consumed (10 tasks)** | `10,376` tokens | **`3,900`** tokens | `>= 50.0%` cut | **`-62.41%`** (Pass) |
| **Rollback DB state restoration** | Partial / manual | **`100.0%`** exact match | `100.0%` | Exact restore (Pass) |
| **SQLite WAL commit overhead** | `2.412 ms` p50 | **`+0.000 ms` p50** (`+3.879 ms` p95) | `< 15.0 ms` p95 | Sub-4ms p95 (Pass) |
| **InMemoryStore commit overhead** | `2.412 ms` p50 | **`+0.004 ms` p50** | Stateless edge | Zero disk I/O (Pass) |
| **Idempotent `200` replay latency** | N/A | **`1.059 ms` p50** (`3.638 ms` p95) | Cached hit | `2.3x` faster than live (Pass) |
| **Non-destructive rollback preview** | N/A | **`1.532 ms` p50** (`7.494 ms` p95) | Read-only LIFO | Zero state mutation (Pass) |
| **100-req concurrent burst (10 orgs)** | Unfenced | **`938.0 req/s`** (`20` unique / `80` replays) | `0` errors | `0` errors (Pass) |

To turn benchmark output into a shareable, partner-facing artifact, generate the `EvalReportCard` — quantized dimension scores with Wilson confidence intervals, declared workflow provenance, safety-contract scenarios (irreversibility / partial recovery / external side effects), and an honest `INCOMPLETE` status on mid-run crashes:

```bash
PYTHONPATH=src:. python -m agent_native_sdk.eval_report --html eval-card.html --json eval-card.json --check
```

See [docs/PARTNER_EVAL.md](docs/PARTNER_EVAL.md) for the evaluation contract and [docs/API_REFERENCE.md](docs/API_REFERENCE.md) for the programmatic API.

## Repository Structure

```text
agent-native-sdk/
├── .github/
│   ├── CODEOWNERS
│   ├── ISSUE_TEMPLATE/
│   │   ├── bug_report.yml
│   │   └── feature_request.yml
│   ├── dependabot.yml
│   ├── pull_request_template.md
│   └── workflows/ci.yml
├── benchmarks/
│   ├── __init__.py
│   └── run_benchmarks.py
├── control-plane/
│   ├── Dockerfile
│   ├── docker-compose.yml
│   ├── README.md
│   ├── src/
│   │   └── agent_native_control_plane/
│   └── tests/
├── docs/
│   ├── API_REFERENCE.md
│   ├── OPERATIONS_RUNBOOK.md
│   ├── THREAT_MODEL.md
│   ├── adr/
│   │   ├── 000-template.md
│   │   ├── 001-dry-run-and-self-correcting-errors.md
│   │   ├── 002-multi-tenant-governance-and-mcp-rpc.md
│   │   ├── 003-zero-build-governance-console-and-zero-trust-tenant-auth.md
│   │   ├── 004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md
│   │   └── 005–014 — distributed stores/JWT, routes extraction, egress
│   │       outbox, PG/Redis atomicity, control-plane layout, pull
│   │       topology, control-actuate, operator sessions, console shell
│   ├── assets/
│   │   └── gateway-flow.svg
│   └── designs/
│       ├── agent-native-sdk-10star-gateway.md
│       ├── ceo-and-eng-review-plan.md
│       └── control-plane-ui-spec.md
├── examples/
│   └── demo-crm/
│       ├── __init__.py
│       └── app.py
├── python/
│   └── agent_native_sdk/
│       └── __init__.py
├── src/
│   └── agent_native_sdk/
│       ├── __init__.py
│       ├── async_stores.py
│       ├── console.py
│       ├── decorators.py
│       ├── demo_crm.py
│       ├── diff.py
│       ├── distributed_stores.py
│       ├── egress.py
│       ├── errors.py
│       ├── eval_harness.py
│       ├── eval_report.py
│       ├── jwks.py
│       ├── jwt_auth.py
│       ├── manifest.py
│       ├── models.py
│       ├── openapi.py
│       ├── routes/
│       ├── rpc.py
│       ├── sdk.py
│       ├── security.py
│       ├── store.py
│       └── telemetry.py
├── tests/
│   ├── test_enterprise_security_and_console.py
│   ├── test_gateway_v2.py
│   ├── test_smoke.py
│   └── test_v03_enterprise_evolution.py
├── typescript/
│   ├── package.json
│   ├── tsconfig.json
│   ├── src/
│   │   ├── gateway.ts
│   │   ├── index.ts
│   │   ├── manifest.ts
│   │   ├── security.ts
│   │   └── types.ts
│   └── test/
│       ├── gateway_security.test.ts
│       └── sdk.test.ts
├── .dockerignore
├── .env.example
├── AGENTS.md
├── CHANGELOG.md
├── CONTRIBUTING.md
├── Dockerfile
├── LICENSE
├── PROJECT_SPEC.md
├── SECURITY.md
├── TASKS.md
├── TODOS.md
└── pyproject.toml
```

## Documentation & Governance

- **API reference (Python, HTTP/MCP, Error Catalog, TypeScript):** [docs/API_REFERENCE.md](docs/API_REFERENCE.md)
- **Production operations, Prometheus & incident runbook:** [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md)
- **Security policy & vulnerability disclosure:** [SECURITY.md](SECURITY.md)
- **STRIDE threat model & verification matrix:** [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
- **Contribution workflow & local checks:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Onboarding (SDK + control plane):** [docs/ONBOARDING.md](docs/ONBOARDING.md)
- **10-minute demo workflow:** [docs/DEMO.md](docs/DEMO.md)
- **Design-partner evaluation contract:** [docs/PARTNER_EVAL.md](docs/PARTNER_EVAL.md)
- **Release history:** [CHANGELOG.md](CHANGELOG.md)
- **Phase 2 & Phase 3 roadmap:** [TODOS.md](TODOS.md)
- **Engineering rules (`CC <= 5`, strict typing, ADRs):** [AGENTS.md](AGENTS.md)
- **ADR-001 (Dry-run previews & self-correcting errors):** [docs/adr/001-dry-run-and-self-correcting-errors.md](docs/adr/001-dry-run-and-self-correcting-errors.md)
- **ADR-002 (Multi-tenant WAL fencing & MCP JSON-RPC):** [docs/adr/002-multi-tenant-governance-and-mcp-rpc.md](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md)
- **ADR-003 (Zero-build governance console & zero-trust tenant auth):** [docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md)
- **ADR-004 (Pluggable store protocol, rate limiting & Fetch gateway):** [docs/adr/004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md](docs/adr/004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md)
- **Hosted Control Plane UI specification:** [docs/designs/control-plane-ui-spec.md](docs/designs/control-plane-ui-spec.md)
- **License:** [MIT](LICENSE)

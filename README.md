# AgentNativeSDK

[![CI](https://github.com/justinmafie/agent-native-sdk/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version 0.2.0](https://img.shields.io/badge/Version-0.2.0-10B981.svg)](pyproject.toml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](pyproject.toml)
[![Node 22+ / TypeScript](https://img.shields.io/badge/Node_22%2B-TypeScript-3178C6.svg)](typescript/package.json)
[![MCP 2025-03-26](https://img.shields.io/badge/MCP-2025--03--26-38BDF8.svg)](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md)

`AgentNativeSDK` turns FastAPI and TypeScript SaaS applications into multi-tenant, agent-safe interfaces with `/llms.txt`, `/mcp/tools.json`, Streamable HTTP `POST /mcp/rpc` (JSON-RPC 2.0), zero-decorator OpenAPI route onboarding, single-use `X-Dry-Run` previews, fenced SQLite WAL idempotency, self-correcting `4xx` hints, LIFO compensating rollbacks, zero-trust `api_keys` tenant auth, and an embedded WCAG 2.1 AA Governance Console (`/mcp/console`).

![AgentNativeSDK Gateway Architecture](docs/assets/gateway-flow.svg)

## Overview

Standard REST APIs fail autonomous AI agents in three predictable ways: terse `400`/`422` errors force multi-turn guessing, mutating endpoints write immediately without state-diff previews, and mid-workflow failures leave partial state behind.

`AgentNativeSDK` wraps existing routes at the ASGI or registry boundary so agents discover tools in a single read, preview mutations safely before committing, recover from validation or business-rule errors in one turn, and undo multi-step transactions cleanly.

## Core Capabilities

- **Dual Agent Discovery (`/llms.txt` & `/mcp/tools.json`):** Generates token-compact Markdown instructions at `GET /llms.txt` and MCP `2025-03-26` tool schemas with `readOnlyHint`, `destructiveHint`, `idempotentHint`, `supportsDryRun`, and `supportsRollback` annotations at `GET /mcp/tools.json`.
- **Streamable HTTP MCP JSON-RPC 2.0 (`POST /mcp/rpc`):** Executes `ping`, `initialize`, `notifications/*` (`202`), `tools/list`, and `tools/call` in-process over a shared `httpx.ASGITransport` client, splitting declared query parameters from JSON bodies and URL-encoding path parameters.
- **Embedded Governance Console (`GET /mcp/console`):** Ships a zero-build, dark-slate WCAG 2.1 AA operator UI (backed by `GET /mcp/records`, `GET /mcp/approvals`, and `GET /mcp/diagnostics`) with strict `Content-Security-Policy` and recursive `redact_sensitive_data` secret masking ([ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md)).
- **Zero-Trust Tenant Auth & Payload Guard:** Verifies `Authorization: Bearer` / `X-API-Key` credentials in constant time via `hmac.compare_digest` (`api_keys={"<secret>": "org_acme"}`), rejecting missing keys with `401 AUTHENTICATION_REQUIRED`, cross-tenant `X-Org-Id` spoofing with `403 TENANT_MISMATCH`, and oversized payloads (`max_body_bytes=1_048_576`) with `413 PAYLOAD_TOO_LARGE`.
- **Progressive Rollout (`AGENT_SDK_MODE`):** Supports `enforcing` (default), `shadow` (observation-only telemetry for staged onboarding), and `disabled` (instant incident kill-switch).
- **Zero-Decorator OpenAPI Onboarding (`sdk.import_openapi_routes()`):** Imports existing FastAPI routes without per-endpoint decorators, mapping `GET`/`HEAD` to `read_only=True` and `DELETE` to `destructive=True, require_dry_run=True` (including Starlette `{id:int}` and `{p:path}` converters).
- **Self-Correcting Error Hints (`400` / `409` / `422` -> `200`):** Intercepts Pydantic v2 validation errors and `AgentActionError` exceptions, returning `FieldErrorHint` constraints, allowed values, and a ready-to-send `retry_example`.
- **Single-Use `X-Dry-Run: true` Previews:** Runs `dry_run_fn` or `snapshot_fn` without database writes, returning `DryRunPreview` and recording a tenant-scoped `(org_id, fingerprint)` approval (`dry_run_ttl_seconds=900.0`). Routes with `require_dry_run=True` return HTTP `428` if called live without an unconsumed preview.
- **Multi-Tenant Fenced SQLite WAL Idempotency:** Scopes records by `(org_id, idempotency_key)` in `SQLiteIdempotencyStore` (`WAL` mode, `BEGIN IMMEDIATE`, `in_flight_ttl_seconds=60.0`, `uuid4` `lease_token` fencing), replaying `starlette.responses.Response` (`200`/`204`, `raw_headers`, and `background` tasks) while blocking payload mismatches and rolled-back key reuse with `409`.
- **Tenant LIFO Compensating Rollbacks:** Groups multi-step workflows by `X-Agent-Transaction-Id` and executes `rollback_fn` callbacks in reverse sequence order over `COMMITTED` records, committing completed prefix steps if a downstream callback fails (`500 partial_failure`).
- **Self-Healing Telemetry (`GET /mcp/diagnostics`):** Emits redacted structured JSON logs with W3C `traceparent` correlation, tracks `4xx -> 2xx` `self_healed_count` recoveries per tenant in bounded FIFO memory, and attaches `X-Agent-Action`, `X-Dry-Run-Executed`, and `X-Agent-Transaction-Id` headers.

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

```bash
cd typescript
npm test
```

### Docker (Non-Root `python:3.12-slim` Container)

Build and run the reference Demo CRM gateway + `/mcp/console` on port `8000` (runs as UID `10001` `agentuser` with persistent SQLite WAL volume `/data`):

```bash
cp .env.example .env
docker build -t agent-native-sdk:0.2.0 .
docker run --rm -p 8000:8000 -v agent_sdk_data:/data agent-native-sdk:0.2.0
```

Then open `http://localhost:8000/mcp/console`, `http://localhost:8000/llms.txt`, or `http://localhost:8000/mcp/tools.json`.

## Quickstart

### 1. Decorate FastAPI Actions & Configure Zero-Trust `api_keys`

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

### 2. Zero-Decorator Onboarding with `sdk.import_openapi_routes()`

Import existing FastAPI endpoints directly: `GET`/`HEAD` routes become `read_only=True`, and `DELETE` routes automatically enforce `destructive=True` and `require_dry_run=True`.

```python
from fastapi import FastAPI, Response
from agent_native_sdk import AgentNativeSDK

app = FastAPI()


@app.get("/items/{item_id:int}", tags=["inventory"])
async def get_item(item_id: int) -> dict[str, int]:
    return {"item_id": item_id}


@app.delete("/items/{item_id:int}", status_code=204, tags=["inventory"])
async def delete_item(item_id: int) -> Response:
    return Response(status_code=204)


sdk = AgentNativeSDK(app_name="InventoryAPI", mode="shadow")
sdk.import_openapi_routes(app, include_tags=["inventory"])
sdk.mount(app)
```

### 3. Call Tools over `POST /mcp/rpc` (JSON-RPC 2.0)

MCP clients can list tools and execute dry-run or live calls over Streamable HTTP JSON-RPC 2.0 while passing tenant credentials and governance headers:

```bash
curl -sS -X POST http://localhost:8000/mcp/rpc \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ansdk_live_acme_token" \
  -H "X-Org-Id: org_acme" \
  -H "X-Dry-Run: true" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "advance_deal_stage",
      "arguments": {
        "deal_id": "deal_42",
        "stage": "proposal"
      }
    }
  }'
```

### 4. TypeScript Parity with `AgentNativeTSRegistry`

```typescript
import { AgentNativeTSRegistry } from "@agent-native-sdk/typescript";

const registry = new AgentNativeTSRegistry({
  appName: "AcmeCRM-TS",
  maxRecords: 1000,
  maxApprovals: 1000,
  dryRunTtlMs: 900_000,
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

await registry.execute(
  "archive_contact",
  { contactId: "c_101" },
  { orgId: "org_acme", dryRun: true },
);

const live = await registry.execute(
  "archive_contact",
  { contactId: "c_101" },
  { orgId: "org_acme", idempotencyKey: "idem_01", transactionId: "tx_99" },
);

await registry.rollbackTransaction("tx_99", "org_acme");
```

## Configuration & Protocol Headers

### `AgentNativeSDK` Options

| Option | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `app_name` | `str` | `"SaaS Agent API"` | Service title emitted in `/llms.txt`, `/mcp/tools.json`, `/mcp/console`, and `initialize`. |
| `app_version` | `str` | `"0.2.0"` | Semantic version advertised in manifests and MCP server info. |
| `base_url` | `str` | `"http://localhost:8000"` | Canonical base URL rendered in `/llms.txt` endpoint instructions (`AGENT_SDK_BASE_URL`). |
| `db_path` | `str` | `":memory:"` | SQLite file path (or `:memory:`) for `SQLiteIdempotencyStore` v2 WAL storage (`AGENT_SDK_DB_PATH`). |
| `api_keys` | `Mapping[str, str] \| None` | `None` | Constant-time API key map (`{"<token>": "<org_id>"}`) enforcing `401` / `403 TENANT_MISMATCH`. |
| `max_body_bytes` | `int` | `1_048_576` | Request body byte ceiling (`413 PAYLOAD_TOO_LARGE`, `AGENT_SDK_MAX_BODY_BYTES`). |
| `mode` | `str \| None` | `"enforcing"` | Governance rollout mode: `"enforcing"`, `"shadow"`, or `"disabled"` (`AGENT_SDK_MODE`). |
| `enable_console` | `bool` | `True` | Mounts `GET /mcp/console`, `GET /mcp/records`, and `GET /mcp/approvals`. |
| `dry_run_ttl_seconds` | `float` | `900.0` | Expiration window in seconds for single-use `(org_id, fingerprint)` dry-run approvals. |
| `in_flight_ttl_seconds` | `float` | `60.0` | Lease duration in seconds before a stalled `IN_FLIGHT` reservation can be reclaimed. |
| `enable_global_rollback` | `bool` | `False` | Gates `POST /mcp/rollback-all` (`403 GLOBAL_ROLLBACK_DISABLED` when `False`). |

### HTTP Protocol Headers

| Header | Direction | Scope / Format | Behavior |
| :--- | :--- | :--- | :--- |
| `Authorization` / `X-API-Key` | Request | `Bearer <token>` or `<token>` | Authenticates caller against `api_keys` (`hmac.compare_digest`) and binds principal `org_id`. |
| `X-Org-Id` | Request | Tenant ID (`str`, blank -> `"default"`) | Isolates idempotency keys, fingerprints, dry-run approvals, diagnostics, and rollbacks per organization. |
| `X-Dry-Run` | Request | `"true"` \| `"false"` | Validates body/query/path inputs and returns a `200 DryRunPreview` without mutating state. |
| `Idempotency-Key` | Request | Client UUID / token | Deduplicates mutating calls via SHA-256 fingerprint, replays committed `2xx` responses, and binds snapshots for rollback. |
| `X-Agent-Transaction-Id` | Request & Response | Workflow ID (`str`) | Groups multiple mutating actions into one LIFO rollback unit (`POST /mcp/transactions/{tx_id}/rollback`). |
| `traceparent` | Request | W3C Trace Context | Extracts `trace_id` into redacted structured JSON telemetry logs (`telemetry.py`). |
| `X-Agent-Action` | Response | Action name (`str`) | Emitted on every matched `2xx`, `4xx`, and `5xx` action response. |
| `X-Dry-Run-Executed` | Response | `"true"` \| `"false"` | Confirms whether the response executed in preview mode (`"true"`) or live mode (`"false"`). |
| `X-Idempotent-Replay` | Response | `"true"` \| `"false"` | Indicates whether a `2xx` response was replayed from `SQLiteIdempotencyStore` (`"true"`). |

## Reproducible Benchmark Results

Run the deterministic 10-task Demo CRM benchmark, latency profiler, and 100-request multi-tenant burst load gate locally:

```bash
PYTHONPATH=src:. uv run --python 3.12 python -m benchmarks.run_benchmarks --check
```

Measured on Python `3.12.12` (`Darwin arm64`, SQLite `:memory:`, `n=200` samples after `40` warmup iterations):

| Metric | Raw REST Baseline | AgentNativeSDK v0.2.0 | Target Bar | Delta / Verdict |
| :--- | :---: | :---: | :---: | :---: |
| **10-task CRM completion rate** | `70.0%` (7 / 10) | **`100.0%`** (10 / 10) | `>= 95.0%` | `+30.0 pp` (Pass) |
| **Total agent turns (10 tasks)** | `31` turns | **`21`** turns | `< Baseline` | `-32.26%` (Pass) |
| **Validation & conflict retries** | `33` retries | **`4`** retries | `>= 50.0%` cut | **`-87.88%`** (Pass) |
| **Tokens consumed (10 tasks)** | `10,193` tokens | **`3,839`** tokens | `>= 50.0%` cut | **`-62.34%`** (Pass) |
| **Rollback DB state restoration** | Partial / manual | **`100.0%`** exact match | `100.0%` | Exact restore (Pass) |
| **Gateway live commit overhead** | `0.695 ms` p50 | **`+0.100 ms` p50** (`+1.407 ms` p95) | `< 15.0 ms` p95 | `0.795 ms` total p50 (Pass) |
| **Idempotent `200` replay latency** | N/A | **`0.304 ms` p50** (`1.541 ms` p95) | Sub-2ms p95 | Cached SQLite hit (Pass) |
| **Streamable `POST /mcp/rpc` call** | N/A | **`1.538 ms` p50** (`6.398 ms` p95) | In-process ASGI | Zero TCP hop (Pass) |
| **100-req concurrent burst (10 orgs)** | Unfenced | **`464.3 req/s`** (`20` unique / `80` replays) | `0` errors | `0` errors (Pass) |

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
├── docs/
│   ├── API_REFERENCE.md
│   ├── OPERATIONS_RUNBOOK.md
│   ├── THREAT_MODEL.md
│   ├── adr/
│   │   ├── 000-template.md
│   │   ├── 001-dry-run-and-self-correcting-errors.md
│   │   ├── 002-multi-tenant-governance-and-mcp-rpc.md
│   │   └── 003-zero-build-governance-console-and-zero-trust-tenant-auth.md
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
│       ├── console.py
│       ├── decorators.py
│       ├── demo_crm.py
│       ├── errors.py
│       ├── eval_harness.py
│       ├── models.py
│       ├── openapi.py
│       ├── rpc.py
│       ├── sdk.py
│       ├── security.py
│       ├── store.py
│       └── telemetry.py
├── tests/
│   ├── test_enterprise_security_and_console.py
│   ├── test_gateway_v2.py
│   └── test_smoke.py
├── typescript/
│   ├── package.json
│   ├── src/index.ts
│   └── test/sdk.test.ts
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
- **Production operations & incident runbook:** [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md)
- **Security policy & vulnerability disclosure:** [SECURITY.md](SECURITY.md)
- **STRIDE threat model & verification matrix:** [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
- **Contribution workflow & local checks:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Release history:** [CHANGELOG.md](CHANGELOG.md)
- **Phase 2 & Phase 3 roadmap:** [TODOS.md](TODOS.md)
- **Engineering rules (`CC <= 5`, strict typing, ADRs):** [AGENTS.md](AGENTS.md)
- **ADR-001 (Dry-run previews & self-correcting errors):** [docs/adr/001-dry-run-and-self-correcting-errors.md](docs/adr/001-dry-run-and-self-correcting-errors.md)
- **ADR-002 (Multi-tenant WAL fencing & MCP JSON-RPC):** [docs/adr/002-multi-tenant-governance-and-mcp-rpc.md](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md)
- **ADR-003 (Zero-build governance console & zero-trust tenant auth):** [docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md)
- **Hosted Control Plane UI specification:** [docs/designs/control-plane-ui-spec.md](docs/designs/control-plane-ui-spec.md)
- **License:** [MIT](LICENSE)

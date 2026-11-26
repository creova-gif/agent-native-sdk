# API Reference: AgentNativeSDK v0.2.0

Complete reference for the Python FastAPI gateway (`agent_native_sdk`) and TypeScript registry (`@agent-native-sdk/typescript`).

---

## 1. Python Gateway: `AgentNativeSDK`

```python
from agent_native_sdk import AgentNativeSDK
```

### Constructor Signature

```python
AgentNativeSDK(
    app: FastAPI | None = None,
    *,
    app_name: str = "SaaS Agent API",
    app_version: str = "0.2.0",
    base_url: str = "http://localhost:8000",
    description: str = (
        "Agent-First API surface with /llms.txt, MCP tools, X-Dry-Run previews, "
        "idempotency, and compensating rollbacks."
    ),
    db_path: str = ":memory:",
    store: SQLiteIdempotencyStore | None = None,
    enable_global_rollback: bool = False,
    dry_run_ttl_seconds: float = 900.0,
    in_flight_ttl_seconds: float = 60.0,
    api_keys: Mapping[str, str] | None = None,
    max_body_bytes: int = 1_048_576,
    mode: Literal["enforcing", "shadow", "disabled"] | None = None,
    enable_console: bool = True,
)
```

### Constructor Parameters

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `app` | `FastAPI \| None` | `None` | Optional FastAPI application to mount immediately during initialization. If omitted, call `sdk.mount(app)` after route registration. |
| `app_name` | `str` | `"SaaS Agent API"` | Human-readable application name emitted in `/llms.txt`, `/mcp/tools.json`, `/mcp/console`, and MCP `initialize`. |
| `app_version` | `str` | `"0.2.0"` | Semantic version string advertised in discovery manifests and JSON-RPC server info. |
| `base_url` | `str` | `"http://localhost:8000"` | Canonical public origin (trailing `/` stripped) rendered in `/llms.txt` instructions and `MCPToolsManifest`. Also configurable via `AGENT_SDK_BASE_URL`. |
| `description` | `str` | `"Agent-First API surface..."` | Summary block rendered at the top of `/llms.txt`. |
| `db_path` | `str` | `":memory:"` | SQLite database file path (or `":memory:"`) passed to `SQLiteIdempotencyStore` when `store` is not provided. Also configurable via `AGENT_SDK_DB_PATH`. |
| `store` | `SQLiteIdempotencyStore \| None` | `None` | Pre-configured `SQLiteIdempotencyStore` instance. Overrides `db_path`, `dry_run_ttl_seconds`, and `in_flight_ttl_seconds` when supplied. |
| `enable_global_rollback` | `bool` | `False` | Controls whether `POST /mcp/rollback-all` is enabled (`200`) or rejected with `403 GLOBAL_ROLLBACK_DISABLED`. Keep `False` in multi-tenant production. |
| `dry_run_ttl_seconds` | `float` | `900.0` | Validity window in seconds (`15` minutes) for single-use `(org_id, request_fingerprint)` approvals created by `X-Dry-Run: true`. |
| `in_flight_ttl_seconds` | `float` | `60.0` | Lease duration in seconds for `IN_FLIGHT` SQLite records fenced by `uuid4` `lease_token` before stalled reservations become eligible for reclamation. |
| `api_keys` | `Mapping[str, str] \| None` | `None` | Zero-trust credential map (`{"<secret_token>": "<org_id>"}`). Verified via constant-time `hmac.compare_digest` from `Authorization: Bearer <token>` or `X-API-Key: <token>`. Missing/invalid keys return `401 AUTHENTICATION_REQUIRED`; mismatched `X-Org-Id` headers return `403 TENANT_MISMATCH`. |
| `max_body_bytes` | `int` | `1_048_576` | Maximum allowed request body size in bytes (`1 MiB` default, configurable via `AGENT_SDK_MAX_BODY_BYTES`). Payloads exceeding this limit fail with `413 PAYLOAD_TOO_LARGE`. |
| `mode` | `Literal["enforcing", "shadow", "disabled"] \| None` | `None` | Runtime governance mode. When `None`, resolves `AGENT_SDK_MODE` environment variable (default `"enforcing"`). `"shadow"` logs telemetry without blocking live calls; `"disabled"` bypasses action interception. |
| `enable_console` | `bool` | `True` | Mounts the zero-build WCAG 2.1 AA Governance Console (`GET /mcp/console`) and redacted inspection endpoints (`GET /mcp/records`, `GET /mcp/approvals`). Set `False` to disable inspector routes. |

### Instance Methods

| Method | Signature | Description |
| :--- | :--- | :--- |
| `mount` | `mount(app: FastAPI) -> None` | Attaches HTTP middleware, `RequestValidationError` and `AgentActionError` handlers, `/llms.txt`, and all `/mcp/*` endpoints to `app`. |
| `import_openapi_routes` | `import_openapi_routes(app: FastAPI \| None = None, *, include_tags: list[str] \| None = None, exclude_paths: list[str] \| None = None) -> int` | Imports undecorated FastAPI `APIRoute` endpoints into the SDK action registry and returns the number of imported actions. |
| `refresh_routes` | `refresh_routes() -> None` | Rebuilds O(1) static and compiled regex route tables from `@agent_action` decorators and `imported_specs`. |
| `get_action` | `get_action(name: str) -> ActionSpec \| None` | Returns the registered `ActionSpec` for `name`, or `None` if unregistered. |
| `rollback` | `async rollback(idempotency_key: str, org_id: str = "default") -> RollbackResult` | Executes the compensating `rollback_fn` for a single `COMMITTED` mutation scoped to `org_id`. |
| `rollback_transaction` | `async rollback_transaction(transaction_id: str, org_id: str = "default") -> RollbackResult` | Rolls back all `COMMITTED` mutations matching `(org_id, transaction_id)` in reverse `seq DESC` (LIFO) order. |
| `rollback_all` | `async rollback_all(org_id: str = "default") -> RollbackResult` | Rolls back all active `COMMITTED` mutations for `org_id` when `enable_global_rollback=True`; raises `AgentActionError(status_code=403)` otherwise. |
| `generate_mcp_manifest` | `generate_mcp_manifest() -> MCPToolsManifest` | Builds the MCP `2025-03-26` manifest model returned by `GET /mcp/tools.json`. |
| `generate_llms_txt` | `generate_llms_txt() -> str` | Builds the Markdown discovery document returned by `GET /llms.txt`. |
| `aclose` / `close` | `async aclose() -> None` / `close() -> None` | Closes the shared `httpx.AsyncClient` loopback transport and SQLite connection. |

---

## 2. Action Registration: `@agent_action` & `import_openapi_routes`

### `@agent_action(...)` Decorator

```python
from agent_native_sdk import agent_action

@app.post("/crm/contacts/{contact_id}/archive")
@agent_action(
    name="archive_contact",
    description="Archive a CRM contact after dry-run preview.",
    read_only=False,
    destructive=True,
    idempotent=True,
    require_dry_run=True,
    tags=["contacts"],
    snapshot_fn=capture_contact_state,
    rollback_fn=restore_contact_state,
    dry_run_fn=preview_archive_impact,
    side_effects=["archives_contact", "reassigns_open_deals"],
    example_payload={"reason": "Customer churned", "reassign_open_deals_to": "c_101"},
)
async def archive_contact(contact_id: str, body: ArchiveRequest) -> dict[str, Any]:
    ...
```

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `name` | `str \| None` | `func.__name__` | Unique tool name exposed in `/llms.txt`, `/mcp/tools.json`, and `POST /mcp/rpc`. |
| `description` | `str \| None` | `func.__doc__` | Concise instruction explaining when and how an AI agent should invoke the tool. |
| `read_only` | `bool` | `False` | Marks the action as non-mutating (`readOnlyHint=True`), bypassing idempotency locking. |
| `destructive` | `bool` | `False` | Marks the action as destructive (`destructiveHint=True`) and emits rollback warnings in default dry-run previews. |
| `idempotent` | `bool` | `True` | Sets `idempotentHint` in MCP tool annotations. |
| `require_dry_run` | `bool` | `False` | Enforces HTTP `428 DRY_RUN_REQUIRED` if called live without an unconsumed `X-Dry-Run: true` preview for `(org_id, request_fingerprint)`. |
| `tags` | `list[str] \| None` | `None` | Logical grouping tags preserved on `ActionSpec`. |
| `snapshot_fn` | `(payload: dict) -> dict \| Awaitable[dict]` | `None` | Sync or async hook executed prior to live mutation (and in default dry-runs) to capture `pre_state_snapshot`. |
| `rollback_fn` | `(payload: dict, snapshot: dict, response_body: Any) -> dict \| None \| Awaitable[...]` | `None` | Sync or async compensating hook invoked during single-key or LIFO transaction rollback. |
| `dry_run_fn` | `(payload: dict) -> DryRunPreview \| dict \| Awaitable[...]` | `None` | Custom preview hook invoked when `X-Dry-Run: true` is sent. |
| `side_effects` | `list[str] \| None` | `None` | Declared side-effect identifiers surfaced in `/llms.txt` and `DryRunPreview`. |
| `example_payload` | `dict[str, Any] \| None` | Auto-synthesized | Valid request payload used in `/llms.txt` and `AgentErrorResponse.retry_example`. |

### `sdk.import_openapi_routes(...)`

Imports existing FastAPI routes without adding `@agent_action` decorators:

- **Verb Mapping:** `GET` and `HEAD` map to `read_only=True`; `DELETE` maps to `destructive=True, require_dry_run=True`; `GET`, `HEAD`, `PUT`, and `DELETE` map to `idempotent=True`.
- **Automatic Filtering:** Skips `/llms.txt`, `/mcp/*`, routes with `include_in_schema=False`, routes already decorated with `@agent_action`, `Depends()` / `Security()` parameters, and multipart `File` / `Form` / `UploadFile` endpoints.
- **Filtering Arguments:** Pass `include_tags=["inventory"]` to restrict onboarding to matching OpenAPI route tags, or `exclude_paths=["/internal/metrics"]` to skip specific paths.

---

## 3. HTTP & MCP Endpoints

All endpoints respect `api_keys` authentication (`Authorization: Bearer <token>` or `X-API-Key: <token>`) and `X-Org-Id` tenant scoping.

| Method & Path | Response Model / Type | Description |
| :--- | :--- | :--- |
| `GET /llms.txt` | `text/plain; charset=utf-8` | Token-compact Markdown discovery guide listing protocol headers, error recovery rules, and every registered action. |
| `GET /mcp/tools.json` | `MCPToolsManifest` (`200`) | MCP `2025-03-26` tool catalog including JSON Schemas, `MCPToolAnnotations`, `requiredHeaders`, `optionalHeaders`, and governance endpoint URLs. |
| `POST /mcp/rpc` | JSON-RPC 2.0 (`200` / `202`) | Streamable HTTP MCP endpoint supporting `ping`, `initialize`, `notifications/*` (`202` empty body), `tools/list`, and `tools/call` (`CallToolResult`). |
| `GET /mcp/diagnostics` | `MCPDiagnosticsResponse` (`200`) | Read-only tenant telemetry counters (`total_requests`, `dry_runs`, `idempotent_replays`, `validation_errors`, `self_healed_count`, `rollbacks`). |
| `GET /mcp/console` | `text/html` (`200` / `404` if disabled) | Zero-build WCAG 2.1 AA operator console with strict CSP for inspecting dry-run approvals, redacted records, diagnostics, and LIFO rollbacks. |
| `GET /mcp/records` | `application/json` (`200`) | Tenant-scoped list of stored idempotency records (`limit` query param, default `50`, max `200`) with sensitive fields masked via `redact_sensitive_data`. |
| `GET /mcp/approvals` | `application/json` (`200`) | Tenant-scoped list of active, unconsumed `agent_dry_run_approvals` and remaining TTL seconds. |
| `POST /mcp/rollback/{idempotency_key}` | `RollbackResult` (`200` / `409` / `500`) | Executes compensating `rollback_fn` for a single committed mutation in the caller's `org_id`. Returns `status="noop"` if not found or already rolled back. |
| `POST /mcp/transactions/{transaction_id}/rollback` | `RollbackResult` (`200` / `500`) | Executes LIFO (`seq DESC`) compensating rollbacks across all `COMMITTED` actions in `transaction_id` for the caller's `org_id`. |
| `POST /mcp/rollback-all` | `RollbackResult` (`200` / `403` / `500`) | Rolls back all active mutations for `org_id` when `enable_global_rollback=True`; returns `403 GLOBAL_ROLLBACK_DISABLED` by default. |

---

## 4. Error Code Catalog

Every `4xx` and `5xx` action error (except `500 partial_failure`, which returns `RollbackResult`) serializes as `AgentErrorResponse`:

```json
{
  "status": "error",
  "error_code": "SCHEMA_VALIDATION_FAILED",
  "message": "Validation failed for action 'create_contact' on 1 field(s). Review field_hints and retry_example to self-correct immediately.",
  "action_name": "create_contact",
  "field_hints": [
    {
      "field": "tier",
      "issue": "Input should be 'free', 'pro' or 'enterprise'",
      "expected_type": "literal_error",
      "allowed_values": ["free", "pro", "enterprise"],
      "constraints": {},
      "suggested_fix": "Set 'tier' to one of ['free', 'pro', 'enterprise'] (e.g., 'free').",
      "example_value": "free"
    }
  ],
  "retry_example": {
    "contact_id": "c_999",
    "name": "Test User",
    "email": "test@acme.io",
    "company": "Acme",
    "tier": "free",
    "status": "lead"
  },
  "recovery_suggestion": "Copy retry_example or apply each field_hints[i].suggested_fix and resubmit the request."
}
```

### HTTP Error Codes

| HTTP Status | `error_code` / `status` | Cause | Agent / Operator Recovery |
| :---: | :--- | :--- | :--- |
| `400` | `INVALID_JSON_BODY` | Malformed JSON syntax, invalid UTF-8 bytes, or non-object JSON root (`[]`, string, primitive). | Send a valid UTF-8 JSON object (`{...}`) matching `inputSchema`. |
| `400` / `409` | `<DOMAIN_ERROR_CODE>` | Route handler or `dry_run_fn` raised `AgentActionError` (for example `OPEN_DEALS_REQUIRE_REASSIGNMENT`). | Apply `field_hints` and resubmit using `retry_example`. |
| `401` | `AUTHENTICATION_REQUIRED` | `api_keys` is configured on the SDK and `Authorization: Bearer` / `X-API-Key` is missing or unrecognized. | Supply a valid tenant API key in `Authorization: Bearer <key>` or `X-API-Key: <key>`. |
| `403` | `TENANT_MISMATCH` | Authenticated API key is bound to `org_a`, but request passed `X-Org-Id: org_b` (or `_meta.orgId: "org_b"`). | Omit `X-Org-Id` or match the `org_id` bound to the credential. |
| `403` | `GLOBAL_ROLLBACK_DISABLED` | Caller invoked `POST /mcp/rollback-all` while `enable_global_rollback=False`. | Roll back by key (`/mcp/rollback/{key}`) or transaction (`/mcp/transactions/{tx_id}/rollback`). |
| `404` | `UNKNOWN_AGENT_ACTION` | `AgentNativeTSRegistry.execute()` called with an unregistered `actionName`. | Check `allowedValues` in `fieldHints` or inspect `/mcp/tools.json`. |
| `409` | `IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` | `Idempotency-Key` reused with a different method, path, or canonical payload fingerprint. | Generate a fresh `Idempotency-Key` for new parameters or resend the original payload. |
| `409` | `IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` | `Idempotency-Key` belongs to a mutation already marked `rolled_back=1`. | Generate a brand-new `Idempotency-Key` before re-executing the mutation. |
| `409` | `IDEMPOTENCY_KEY_IN_FLIGHT` | Another worker currently holds an active `IN_FLIGHT` lease (`< in_flight_ttl_seconds`) for `(org_id, key)`. | Back off briefly and retry with the same `Idempotency-Key` to receive the cached `2xx` replay. |
| `413` | `PAYLOAD_TOO_LARGE` | Request body exceeds `max_body_bytes` (default `1_048_576` bytes). | Reduce request payload size below `max_body_bytes` or split into smaller batch items. |
| `422` | `SCHEMA_VALIDATION_FAILED` | Pydantic body model or `TypeAdapter` path/query parameter failed validation. | Apply `field_hints[i].suggested_fix` or adapt `retry_example` in a single retry. |
| `428` | `DRY_RUN_REQUIRED` | Live call hit an action with `require_dry_run=True` without an active single-use dry-run approval. | Call the identical endpoint with `X-Dry-Run: true` first, inspect `DryRunPreview`, then resend live. |
| `500` | `DRY_RUN_FAILED` | Unhandled exception raised inside `dry_run_fn` or `snapshot_fn` during `X-Dry-Run: true`. | Inspect server logs via `trace_id` and fix downstream read dependency. |
| `500` | `SNAPSHOT_FAILED` | Unhandled exception raised inside `snapshot_fn` prior to live handler execution (reservation aborted safely). | Inspect server logs; dry-run approval is preserved for retry once snapshot storage recovers. |
| `500` | `INTERNAL_ACTION_ERROR` | Unhandled exception raised inside the live FastAPI route handler (reservation aborted; dry-run approval restored). | Inspect server logs via `trace_id` and retry once downstream fault clears. |
| `500` | `partial_failure` (`RollbackResult`) | Step `k` of a rollback raised an exception after steps `1..k-1` succeeded and were committed as `rolled_back=1`. | Resolve the error listed in `RollbackResult.errors` and re-call the same rollback endpoint to finish steps `k..N`. |

### JSON-RPC 2.0 Error Codes (`POST /mcp/rpc`)

| Code | Message | Cause |
| :---: | :--- | :--- |
| `-32700` | `Parse error` | Request body is not valid UTF-8 JSON. |
| `-32600` | `Invalid Request` | JSON root is not an object, `jsonrpc != "2.0"`, or `method` is missing/empty. |
| `-32601` | `Method not found` | Method is not `ping`, `initialize`, `notifications/*`, `tools/list`, or `tools/call`. |
| `-32602` | `Invalid params` | Unknown tool name, non-object `arguments`, or missing required `{path_param}`. |

---

## 5. TypeScript SDK: `AgentNativeTSRegistry`

```typescript
import {
  AgentNativeTSRegistry,
  computeRequestFingerprint,
  normalizeOrgId,
} from "@agent-native-sdk/typescript";
```

### `RegistryOptions`

| Option | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `appName` | `string` | Required | Application title rendered in `generateLlmsTxt()` and `generateMcpManifest()`. |
| `appVersion` | `string` | `"0.2.0"` | Semantic version string. |
| `baseUrl` | `string` | `"http://localhost:3000"` | Canonical base URL without trailing slash. |
| `description` | `string` | `"Agent-First API surface..."` | Summary text rendered in `generateLlmsTxt()`. |
| `maxRecords` | `number` | `1000` | Renewal-safe FIFO bound on stored idempotency records. |
| `maxApprovals` | `number` | `1000` | Renewal-safe FIFO bound on single-use dry-run approvals. |
| `dryRunTtlMs` | `number` | `900_000` | Expiration window in milliseconds (`15` minutes) for dry-run approvals. |
| `enableGlobalRollback` | `boolean` | `false` | Enables `rollbackAll(orgId)`; returns `{ status: 403, body: AgentErrorResponse }` when `false`. |

### Core Methods

- `registerAction(def: ActionDefinition<TInput, TOutput>): void`: Registers a typed action with `inputSchema`, optional `validate`, `dryRun`, `snapshot`, `rollback`, and `handler`.
- `execute(actionName: string, rawInput: Record<string, unknown>, headers?: ExecuteHeaders): Promise<ExecuteResult>`: Runs validation (`422`), tenant SHA-256 fingerprinting, `dryRun` preview (`200`), idempotency replay/conflict check (`200` / `409`), single-use `requireDryRun` enforcement (`428`), `snapshot` (`500 SNAPSHOT_FAILED`), and `handler` (`200` / `500 INTERNAL_ACTION_ERROR`).
- `rollback(idempotencyKey: string, orgId?: string): Promise<RollbackResult>`: Compensates a single committed record for `orgId`.
- `rollbackTransaction(transactionId: string, orgId?: string): Promise<RollbackResult>`: Compensates all active records for `(orgId, transactionId)` in LIFO order, stopping with `status: "partial_failure"` if a callback throws.
- `rollbackAll(orgId?: string): Promise<RollbackResult | { status: 403; body: AgentErrorResponse }>`: Compensates all active records for `orgId` when `enableGlobalRollback: true`.
- `generateMcpManifest(): MCPToolsManifest` & `generateLlmsTxt(): string`: Emit discovery artifacts matching the Python gateway contract.

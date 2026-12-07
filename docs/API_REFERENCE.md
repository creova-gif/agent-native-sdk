# API Reference: AgentNativeSDK v0.4.0

Complete reference for the Python FastAPI gateway (`agent_native_sdk`) and TypeScript Web Fetch gateway (`@agent-native-sdk/typescript`).

---

## 1. Python Gateway: `AgentNativeSDK`

```python
from agent_native_sdk import (
    AgentNativeSDK,
    IdempotencyStore,
    InMemoryIdempotencyStore,
    JWTClaims,
    JWTVerifier,
    MCPHealthResponse,
    PostgresIdempotencyStore,
    RateLimitDecision,
    RedisIdempotencyStore,
    RollbackPreview,
    RollbackPreviewStep,
    SQLiteIdempotencyStore,
    TenantRateLimiter,
    build_rollback_preview,
    compute_payload_diff,
)
```

### Constructor Signature

```python
AgentNativeSDK(
    app: FastAPI | None = None,
    *,
    app_name: str = "SaaS Agent API",
    app_version: str = "0.4.0",
    base_url: str = "http://localhost:8000",
    description: str = (
        "Agent-First API surface with /llms.txt, MCP tools, X-Dry-Run previews, "
        "idempotency, and compensating rollbacks."
    ),
    db_path: str = ":memory:",
    store: IdempotencyStore | None = None,
    enable_global_rollback: bool = False,
    dry_run_ttl_seconds: float = 900.0,
    in_flight_ttl_seconds: float = 60.0,
    api_keys: Mapping[str, str] | None = None,
    jwt_verifier: JWTVerifier | None = None,
    max_body_bytes: int = 1_048_576,
    mode: Literal["enforcing", "shadow", "disabled"] | None = None,
    enable_console: bool = True,
    rate_limit_rps: float | None = None,
    rate_limit_burst: int | None = None,
    action_timeout_seconds: float | None = None,
    egress_db_path: str | None = None,
    egress_max_pending: int = 50_000,
    cluster_id: str = "default",
)
```

### Constructor Parameters

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `app` | `FastAPI \| None` | `None` | Optional FastAPI application to mount immediately during initialization. If omitted, call `sdk.mount(app)` after route registration. |
| `app_name` | `str` | `"SaaS Agent API"` | Human-readable application name emitted in `/llms.txt`, `/mcp/tools.json`, `/mcp/console`, and MCP `initialize`. |
| `app_version` | `str` | `"0.4.0"` | Semantic version string advertised in discovery manifests, `/mcp/health`, and JSON-RPC server info. |
| `base_url` | `str` | `"http://localhost:8000"` | Canonical public origin (trailing `/` stripped) rendered in `/llms.txt` instructions and `MCPToolsManifest`. Also configurable via `AGENT_SDK_BASE_URL`. |
| `description` | `str` | `"Agent-First API surface..."` | Summary block rendered at the top of `/llms.txt`. |
| `db_path` | `str` | `":memory:"` | SQLite database file path (or `":memory:"`) passed to `SQLiteIdempotencyStore` when `store` is not provided. Also configurable via `AGENT_SDK_DB_PATH`. |
| `store` | `IdempotencyStore \| None` | `None` | Pluggable storage backend satisfying `@runtime_checkable IdempotencyStore` (`SQLiteIdempotencyStore`, `InMemoryIdempotencyStore`, `PostgresIdempotencyStore`, `RedisIdempotencyStore`, or custom store). Overrides `db_path`, `dry_run_ttl_seconds`, and `in_flight_ttl_seconds` when supplied. |
| `enable_global_rollback` | `bool` | `False` | Controls whether `POST /mcp/rollback-all` is enabled (`200`) or rejected with `403 GLOBAL_ROLLBACK_DISABLED`. Keep `False` in multi-tenant production. |
| `dry_run_ttl_seconds` | `float` | `900.0` | Validity window in seconds (`15` minutes) for single-use `(org_id, request_fingerprint)` approvals created by `X-Dry-Run: true`. |
| `in_flight_ttl_seconds` | `float` | `60.0` | Lease duration in seconds for `IN_FLIGHT` records fenced by `uuid4` `lease_token` before stalled reservations become eligible for reclamation. |
| `api_keys` | `Mapping[str, str] \| None` | `None` | Zero-trust static credential map (`{"<secret_token>": "<org_id>"}`). Verified via constant-time `hmac.compare_digest` from `Authorization: Bearer <token>` or `X-API-Key: <token>`. Coexists alongside `jwt_verifier`. |
| `jwt_verifier` | `JWTVerifier \| None` | `None` | Optional zero-dependency bearer JWT verifier (`HS256`, `kid` rotation maps, `RS256` / custom asymmetric verifiers, `exp`/`nbf`/`iss`/`aud`, and `org_claim` tenant binding). |
| `max_body_bytes` | `int` | `1_048_576` | Maximum allowed request body size in bytes (`1 MiB` default, configurable via `AGENT_SDK_MAX_BODY_BYTES`). Payloads exceeding this limit fail with `413 PAYLOAD_TOO_LARGE`. |
| `mode` | `Literal["enforcing", "shadow", "disabled"] \| None` | `None` | Runtime governance mode. When `None`, resolves `AGENT_SDK_MODE` environment variable (default `"enforcing"`). `"shadow"` logs telemetry without blocking live calls; `"disabled"` bypasses action interception. |
| `enable_console` | `bool` | `True` | Mounts the zero-build WCAG 2.1 AA Governance Console (`GET /mcp/console`) and redacted inspection endpoints (`GET /mcp/records`, `GET /mcp/approvals`). Set `False` to disable inspector routes. |
| `rate_limit_rps` | `float \| None` | `None` | Sustained per-tenant token-bucket refill rate in requests/second (also configurable via `AGENT_SDK_RATE_LIMIT_RPS`). When positive, excess requests return `429 RATE_LIMIT_EXCEEDED`. |
| `rate_limit_burst` | `int \| None` | `None` | Maximum per-tenant token-bucket burst capacity (also configurable via `AGENT_SDK_RATE_LIMIT_BURST`; defaults to `max(1, ceil(rate_limit_rps))` when `rate_limit_rps` is set). |
| `action_timeout_seconds` | `float \| None` | `None` | Optional live handler execution timeout in seconds (also configurable via `AGENT_SDK_ACTION_TIMEOUT_SECONDS`). Exceeding this budget returns `504 ACTION_TIMEOUT`, aborts the `IN_FLIGHT` lease, and restores any claimed single-use `X-Dry-Run` approval. |
| `egress_db_path` | `str \| None` | `None` | SQLite WAL sidecar path enabling the durable egress outbox (`sdk_egress_queue.db`; `None` disables egress entirely). See "Egress Outbox" below. |
| `egress_max_pending` | `int` | `50_000` | Maximum unflushed egress events before stop-new drops and coalesced `gap.marker` emission. |
| `cluster_id` | `str` | `"default"` | Display cluster identity stamped on every egress event (fleet attribution; `cluster_instance_id` remains the immutable per-sidecar UUID). |

### Instance Methods

| Method | Signature | Description |
| :--- | :--- | :--- |
| `mount` | `mount(app: FastAPI) -> None` | Attaches HTTP middleware, `RequestValidationError` and `AgentActionError` handlers, `/llms.txt`, and all `/mcp/*` endpoints to `app`. |
| `import_openapi_routes` | `import_openapi_routes(app: FastAPI \| None = None, *, include_tags: list[str] \| None = None, exclude_paths: list[str] \| None = None) -> int` | Imports undecorated FastAPI `APIRoute` endpoints into the SDK action registry and returns the number of imported actions. |
| `refresh_routes` | `refresh_routes() -> None` | Rebuilds O(1) static and compiled regex route tables from `@agent_action` decorators and `imported_specs`. |
| `get_action` | `get_action(name: str) -> ActionSpec \| None` | Returns the registered `ActionSpec` for `name`, or `None` if unregistered. |
| `check_health` | `check_health() -> MCPHealthResponse` | Probes `store.ping()` and returns an `MCPHealthResponse` (`status="healthy"` when `store_ok=True`, `"degraded"` when `store_ok=False`). |
| `preview_rollback` | `async preview_rollback(idempotency_key: str, org_id: str = "default") -> RollbackPreview` | Builds a read-only `RollbackPreview` for a single `Idempotency-Key` in `org_id` without invoking `rollback_fn` or mutating state. |
| `preview_transaction_rollback` | `async preview_transaction_rollback(transaction_id: str, org_id: str = "default") -> RollbackPreview` | Builds a read-only LIFO (`seq DESC`) `RollbackPreview` for all `COMMITTED` steps in `(org_id, transaction_id)`, listing any `irreversible_actions`. |
| `rollback` | `async rollback(idempotency_key: str, org_id: str = "default") -> RollbackResult` | Executes the compensating `rollback_fn` for a single `COMMITTED` mutation scoped to `org_id`. |
| `rollback_transaction` | `async rollback_transaction(transaction_id: str, org_id: str = "default") -> RollbackResult` | Rolls back all `COMMITTED` mutations matching `(org_id, transaction_id)` in reverse `seq DESC` (LIFO) order. |
| `rollback_all` | `async rollback_all(org_id: str = "default") -> RollbackResult` | Rolls back all active `COMMITTED` mutations for `org_id` when `enable_global_rollback=True`; raises `AgentActionError(status_code=403)` otherwise. |
| `generate_mcp_manifest` | `generate_mcp_manifest() -> MCPToolsManifest` | Builds the MCP `2025-03-26` manifest model returned by `GET /mcp/tools.json`. |
| `generate_llms_txt` | `generate_llms_txt() -> str` | Builds the Markdown discovery document returned by `GET /llms.txt`. |
| `aclose` / `close` | `async aclose() -> None` / `close() -> None` | Closes the shared `httpx.AsyncClient` loopback transport and underlying `IdempotencyStore`. |

### Pluggable & Distributed Stores, JWT Federation, Health, Diffs, Previews & Rate Limiting

- **`IdempotencyStore` (`@runtime_checkable Protocol`):** 15-method tenant-isolated storage contract (`ping`, `get_record`, `list_records`, `reserve_execution`, `commit_execution`, `abort_execution`, `record_dry_run_approval`, `list_dry_run_approvals`, `has_valid_dry_run_approval`, `claim_dry_run_approval`, `consume_dry_run_approval`, `mark_rolled_back`, `get_transaction_records`, `get_all_active_records`, `close`).
- **`PostgresIdempotencyStore(connection, *, dry_run_ttl_seconds=900.0, in_flight_ttl_seconds=60.0, auto_create_schema=True)`:** Multi-pod PostgreSQL store (`src/agent_native_sdk/distributed_stores.py`) typed against PEP-249 connections (`psycopg`, `psycopg2`, `pg8000`) with zero required C driver dependencies at import time. Uses `INSERT ... ON CONFLICT (org_id, idempotency_key) DO UPDATE ... WHERE status = 'IN_FLIGHT' AND expires_at <= %s`, `lease_token` commit/abort predicates, `DELETE ... RETURNING` atomic single-use dry-run claims, `BIGSERIAL seq` LIFO transaction ordering, and `SELECT 1` `ping()` probing.
- **`RedisIdempotencyStore(client, *, key_prefix="ansdk", dry_run_ttl_seconds=900.0, in_flight_ttl_seconds=60.0, record_ttl_seconds=86400.0)`:** Multi-pod Redis store (`src/agent_native_sdk/distributed_stores.py`) compatible with `redis.Redis` (`redis-py`) and structural Redis clients. Uses atomic Lua `eval` scripts for `IN_FLIGHT` reservation/reclamation, `lease_token` commit/abort fencing, single-use dry-run claim/consumption, monotonic `INCR` LIFO `seq` counters, and `PING` readiness checks.
- **`InMemoryIdempotencyStore(dry_run_ttl_seconds=900.0, in_flight_ttl_seconds=60.0, max_records=5000, max_approvals=5000)`:** Zero-disk `IdempotencyStore` with `uuid4` `lease_token` fencing, monotonic LIFO `seq` counters, TTL cleanup, and bounded FIFO eviction for stateless edge runtimes and unit test suites.
- **`JWTVerifier(...)` & `JWTClaims` (`src/agent_native_sdk/jwt_auth.py`):** Zero-dependency JWT authenticator supporting `secret` (`HS256`), `secrets_by_kid` (`Mapping[str, str | bytes]`), `public_keys_by_kid` / `rs256_verifier` (`RS256` / custom asymmetric verification), `issuer` (defaults to `AGENT_SDK_JWT_ISSUER` if set), `audience` (defaults to `AGENT_SDK_JWT_AUDIENCE` if set), `org_claim="org_id"`, `leeway_seconds=0.0`, and `allowed_algorithms` (rejecting `"none"` unconditionally). Coexists alongside `api_keys` so Bearer JWTs and static `X-API-Key` / opaque Bearer tokens work side by side.
- **`MCPHealthResponse`:** Pydantic v2 model returned by `GET /mcp/health` and `sdk.check_health()` containing `status` (`"healthy"` | `"degraded"`), `version`, `mode`, `store_backend`, `store_ok: bool`, and optional `detail`.
- **`RollbackPreview` & `RollbackPreviewStep`:** Pydantic v2 models returned by preview methods and endpoints. `RollbackPreview` exposes `status` (`"ready"` | `"noop"`), `org_id`, `idempotency_key`, `transaction_id`, `total_steps`, `reversible_steps`, `irreversible_actions: list[str]`, and `steps: list[RollbackPreviewStep]` (each step carrying `idempotency_key`, `action_name`, `method`, `path`, `has_rollback_handler`, `pre_state_snapshot` redacted via `redact_sensitive_data`, and `created_at`).
- **`compute_payload_diff(expected_payload, actual_payload) -> dict[str, Any]`:** Computes a redacted field-level delta (`{"added": ..., "removed": ..., "changed": ..., "changed_fields": [...]}`) included in `field_hints[0].constraints["diff"]` on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`.
- **`build_rollback_preview(records, actions_by_name, *, org_id, idempotency_key=None, transaction_id=None) -> RollbackPreview`:** Pure helper assembling a non-destructive `RollbackPreview` from `StoredIdempotencyRecord` rows.
- **`TenantRateLimiter(rps, burst=None, max_orgs=2000)` & `RateLimitDecision`:** Bounded-FIFO token-bucket limiter returning `RateLimitDecision(allowed: bool, limit: int, remaining: int, retry_after_seconds: float)`.

### Egress Outbox (`src/agent_native_sdk/egress.py`)

When `egress_db_path` is set, every committed keyed mutation appends a `record.committed` event to a SQLite WAL sidecar queue (`sdk_egress_queue.db`) — a first outbound data path for control-plane ingestion, audit, and metered billing. Egress is strictly best-effort: sidecar append failures increment `append_lost_total` and never block or fail the record commit.

- **`EgressQueue(path, *, max_pending=50_000, cluster_id="default")`:** Durable outbox with envelope fields `event_uuid` (independent of `Idempotency-Key`), `schema_version` (`agent-sdk-egress/1`), immutable `cluster_instance_id`, display `cluster_id`, `org_id`, `idempotency_key`, `record_seq`, `occurred_at`, `kind`, `state`, and metadata-only `payload`. State machine `PENDING → COMMIT_CONFIRMED → FLUSHED` plus `ABORTED` tombstones; bounded capacity drops new events at `max_pending` and emits a coalesced `gap.marker`.
- **`claim_batch(worker_id, fencing_token, *, limit, lease_seconds)` / `ack_batch` / `release_batch`:** Multi-worker leasing with fencing tokens so a stalled worker cannot mutate rows a newer claim owns.
- **`reconcile_pending(record_lookup, *, min_age_seconds, limit)`:** Resolves crash-orphaned `PENDING` rows at mount — `COMMITTED` records promote to `COMMIT_CONFIRMED` with `record_seq`; missing/`IN_FLIGHT` records become `ABORTED` tombstones.
- **`EgressClient(queue, endpoint, *, headers=None, batch_size=500, worker_id=None, lease_seconds=60.0, transport=None)`:** Claims batches and POSTs `EgressFlushPayload` (`{schema_version, cluster_instance_id, batch_id, events}`) to a plane endpoint; 2xx acks, anything else releases for retry.
- **Metrics:** `agent_egress_buffer_depth` (gauge), `agent_egress_flushed_total`, `agent_egress_dropped_total`, `agent_egress_append_lost_total` on `GET /mcp/metrics`; `GET /mcp/diagnostics` exposes queue `depth`/`max_pending`. See `docs/adr/007-egress-outbox-sidecar.md`.

### Eval Report Card (`src/agent_native_sdk/eval_report.py`)

EXP-F / T10.5 partner-evaluation artifact honoring the report-card credibility contract (`docs/PARTNER_EVAL.md`): quantized pass/fail per `--check` threshold dimension, bucketed latency/throughput bands (never raw run-varying values), Wilson 95% score intervals for proportions, versioned embedded methodology, declared workflow provenance (`sdk_authored` / `partner_supplied` / `blind`), and dedicated safety scenarios scoring the irreversibility, partial-recovery, and external-side-effect contracts.

- **`EvalReportCard`** — `schema_version="agent-sdk-eval-report/1"` card with `status` (`PASS` | `FAIL` | `INCOMPLETE` | dimension-level `NOT_RUN`), `dimensions: list[EvalDimension]`, `workflow_provenance`, `failure_modes`, `methodology`; `to_dict()`/`to_json()` (canonical, deterministic for identical inputs) and `render_html()` (self-contained artifact, pending the T11a format spec).
- **`build_report_card(benchmark, *, extra_dimensions=None, workflow_suites=None, include_safety_scenarios=True, generated_at=None, sdk_version=None)`** — scores a `FullBenchmarkReport`-shaped object (attribute or mapping) into the card.
- **`run_report_card(benchmark_fn, **kwargs)`** — runs the benchmark callable and emits an `INCOMPLETE` card (never a crash) on mid-run failure; **`incomplete_report_card(error)`** builds that card directly.
- **`run_safety_scenarios()`** — deterministic in-process scenarios for the three safety-contract dimensions.
- **`WorkflowSuite(suite_id, provenance, task_count, description="")`** — declares partner-supplied/blind suite provenance; absent suites surface as an honest `NOT_RUN` `partner_workflow_coverage` dimension.
- CLI: `python -m agent_native_sdk.eval_report --iterations 200 --html card.html --json card.json --check` (repo-only; imports `benchmarks.run_benchmarks` lazily).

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

Protected endpoints enforce `api_keys` and/or `jwt_verifier` authentication (`Authorization: Bearer <token>` or `X-API-Key: <token>`) and `X-Org-Id` tenant scoping. `GET /mcp/health` probes backing-store readiness directly for orchestrator health checks.

| Method & Path | Response Model / Type | Description |
| :--- | :--- | :--- |
| `GET /mcp/health` | `MCPHealthResponse` (`200` / `503`) | Store-aware readiness and liveness probe calling `store.ping()`. Returns `200` (`status="healthy"`, `store_ok=true`) when the backing store responds, or `503` (`status="degraded"`, `store_ok=false`) when store connectivity fails. |
| `GET /llms.txt` | `text/plain; charset=utf-8` | Token-compact Markdown discovery guide listing protocol headers, error recovery rules, and every registered action. |
| `GET /mcp/tools.json` | `MCPToolsManifest` (`200`) | MCP `2025-03-26` tool catalog including JSON Schemas, `MCPToolAnnotations`, `requiredHeaders`, `optionalHeaders`, and governance endpoint URLs. |
| `POST /mcp/rpc` | JSON-RPC 2.0 (`200` / `202`) | Streamable HTTP MCP endpoint supporting `ping`, `initialize`, `notifications/*` (`202` empty body), `tools/list`, and `tools/call` (`CallToolResult`). |
| `GET /mcp/diagnostics` | `MCPDiagnosticsResponse` (`200`) | Read-only tenant telemetry counters (`total_requests`, `dry_runs`, `idempotent_replays`, `validation_errors`, `self_healed_count`, `rollbacks`). |
| `GET /mcp/metrics` | `text/plain; version=0.0.4; charset=utf-8` (`200`) | Zero-dependency OpenMetrics / Prometheus exposition of gateway and per-tenant request, dry-run, replay, validation error, self-healed, rate-limit, and rollback counters. |
| `GET /mcp/console` | `text/html` (`200` / `404` if disabled) | Zero-build WCAG 2.1 AA operator console (mounted in both Python and TypeScript) with strict CSP, WCAG 2.4.3 modal focus restoration, and live rollback preview `<dialog>`. |
| `GET /mcp/records` | `application/json` (`200`) | Tenant-scoped list of stored idempotency records (`limit` query param, default `50`, max `200`) with sensitive fields masked via `redact_sensitive_data`. |
| `GET /mcp/approvals` | `application/json` (`200`) | Tenant-scoped list of active, unconsumed `agent_dry_run_approvals` and remaining TTL seconds. |
| `GET /mcp/rollback/{idempotency_key}/preview` | `RollbackPreview` (`200`) | Non-destructive rollback preview for a single `Idempotency-Key` in the caller's `org_id`, returning `reversible_steps`, `irreversible_actions`, and redacted `pre_state_snapshot`. |
| `POST /mcp/rollback/{idempotency_key}` | `RollbackResult` (`200` / `409` / `500`) | Executes compensating `rollback_fn` for a single committed mutation in the caller's `org_id`. Returns `status="noop"` if not found or already rolled back. |
| `GET /mcp/transactions/{transaction_id}/preview-rollback` | `RollbackPreview` (`200`) | Non-destructive LIFO (`seq DESC`) preview of all `COMMITTED` mutations in `transaction_id` for the caller's `org_id` without invoking `rollback_fn`. |
| `POST /mcp/transactions/{transaction_id}/rollback` | `RollbackResult` (`200` / `500`) | Executes LIFO (`seq DESC`) compensating rollbacks across all `COMMITTED` actions in `transaction_id` for the caller's `org_id`. |
| `POST /mcp/rollback-all` | `RollbackResult` (`200` / `403` / `500`) | Rolls back all active mutations for `org_id` when `enable_global_rollback=True`; returns `403 GLOBAL_ROLLBACK_DISABLED` by default. |
| `GET /mcp/manifests/{name}` | `application/json` (`200`) | Current + all versions of a versioned tool manifest for the caller's `org_id`. |
| `POST /mcp/manifests/{name}` | `201` (`409` on version conflict, `422` on invalid semver) | Publishes a new manifest version (`{"version": "1.2.3", "spec"?: {...}}`); omitting `spec` snapshots the current tools manifest. Supersedes the prior `PUBLISHED` version. |
| `GET /mcp/manifests/{name}/versions/{version}` | `application/json` (`200` / `404`) | Returns one manifest version including its full spec snapshot. |
| `GET /mcp/manifests/{name}/diff?base=&target=` | `application/json` (`200` / `400` / `404`) | Tool-level diff between two versions: `{added, removed, changed}` name lists. |
| `POST /mcp/manifests/{name}/rollback` | `200` (`404` unknown version, `409` already current) | Restores a prior version to `PUBLISHED`; the previously current version becomes `SUPERSEDED`. |
| `GET /mcp/audit/export?from_seq=&to_seq=` | `application/x-ndjson` (`200` / `400`) | Streams canonical JSONL of the caller-org's idempotency records in `record_seq` range (bounded by `EXPORT_MAX_RANGE`). Single-pass: per-entry + chained SHA-256 manifest is recorded only on complete delivery. Headers: `X-Export-Id`, `X-Export-Schema`, `Content-Disposition`. |
| `GET /mcp/audit/exports` | `application/json` (`200`) | Lists recorded audit exports for the caller's `org_id` (`export_id`, `actor`, `count`, `chain_sha256`). |
| `GET /mcp/audit/exports/{export_id}` | `application/json` (`200` / `404`) | Returns the full checksum manifest for a recorded export — recompute offline with `verify_export_files` / `python -m agent_native_sdk.manifest verify`. |

---

## 4. Error Code Catalog

Every `4xx` and `5xx` action error (except `500 partial_failure`, which returns `RollbackResult`, and `503` on `/mcp/health`, which returns `MCPHealthResponse`) serializes as `AgentErrorResponse`:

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

### `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` Field-Level Diff Wire Example

When an `Idempotency-Key` is reused with a modified payload, `field_hints[0].constraints.diff` reports `{added, removed, changed, changed_fields}` and both `constraints.diff` and `retry_example` are scrubbed through `redact_sensitive_data`:

```json
{
  "status": "error",
  "error_code": "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH",
  "message": "Idempotency-Key 'idem_contact_01' was already used with a different request payload on field(s): tier.",
  "action_name": "create_contact",
  "field_hints": [
    {
      "field": "Idempotency-Key",
      "issue": "Payload fingerprint does not match original execution for this Idempotency-Key.",
      "expected_type": "string (UUIDv4)",
      "allowed_values": null,
      "constraints": {
        "diff": {
          "added": {},
          "removed": {},
          "changed": {
            "tier": {
              "expected": "pro",
              "actual": "enterprise"
            }
          },
          "changed_fields": ["tier"]
        }
      },
      "suggested_fix": "Generate a new Idempotency-Key for modified fields ['tier'] or resend the original payload.",
      "example_value": "idem_fresh_uuid_v4"
    }
  ],
  "retry_example": {
    "contact_id": "c_999",
    "name": "Test User",
    "email": "test@acme.io",
    "company": "Acme",
    "tier": "pro",
    "api_key": "[REDACTED]"
  },
  "recovery_suggestion": "Use a fresh Idempotency-Key when changing request parameters, or restore the original payload."
}
```

### HTTP Error Codes

| HTTP Status | `error_code` / `status` | Cause | Agent / Operator Recovery |
| :---: | :--- | :--- | :--- |
| `400` | `INVALID_JSON_BODY` | Malformed JSON syntax, invalid UTF-8 bytes, or non-object JSON root (`[]`, string, primitive). | Send a valid UTF-8 JSON object (`{...}`) matching `inputSchema`. |
| `400` / `409` | `<DOMAIN_ERROR_CODE>` | Route handler or `dry_run_fn` raised `AgentActionError` (for example `OPEN_DEALS_REQUIRE_REASSIGNMENT`). | Apply `field_hints` and resubmit using `retry_example`. |
| `401` | `AUTHENTICATION_REQUIRED` | `api_keys` or `jwt_verifier` is configured on the SDK and `Authorization: Bearer` / `X-API-Key` is missing or unrecognized. | Supply a valid tenant API key or Bearer JWT in `Authorization: Bearer <token>` or `X-API-Key: <key>`. |
| `401` | `TOKEN_EXPIRED` | Bearer JWT `exp` claim has expired (accounting for configured clock-skew leeway). | Mint or refresh a fresh Bearer JWT and retry with the identical `Idempotency-Key`. |
| `401` | `INVALID_AUTH_TOKEN` | Malformed JWT, disallowed `"alg"` (such as `"none"`), unknown `kid`, invalid signature, premature `nbf`, or mismatched `iss` / `aud`. | Present a valid JWT signed with an allowed algorithm and matching `issuer` and `audience`. |
| `403` | `MISSING_TENANT_CLAIM` | Verified JWT omits the configured `org_claim` (default `"org_id"`) or carries a blank/non-string tenant claim. | Include a non-empty string `org_id` claim when minting tenant JWTs. |
| `403` | `TENANT_MISMATCH` | Authenticated API key or JWT is bound to `org_a`, but request passed `X-Org-Id: org_b` (or `_meta.orgId: "org_b"`). | Omit `X-Org-Id` or match the `org_id` bound to the credential. |
| `403` | `GLOBAL_ROLLBACK_DISABLED` | Caller invoked `POST /mcp/rollback-all` while `enable_global_rollback=False`. | Roll back by key (`/mcp/rollback/{key}`) or transaction (`/mcp/transactions/{tx_id}/rollback`). |
| `404` | `UNKNOWN_AGENT_ACTION` | `AgentNativeTSRegistry.execute()` called with an unregistered `actionName`. | Check `allowedValues` in `fieldHints` or inspect `/mcp/tools.json`. |
| `409` | `IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` | `Idempotency-Key` reused with a different method, path, or canonical payload fingerprint. | Inspect `field_hints[0].constraints.diff` (`added`, `removed`, `changed`, `changed_fields`), then generate a fresh `Idempotency-Key` or resend the original payload. |
| `409` | `IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` | `Idempotency-Key` belongs to a mutation already marked `rolled_back=1`. | Generate a brand-new `Idempotency-Key` before re-executing the mutation. |
| `409` | `IDEMPOTENCY_KEY_IN_FLIGHT` | Another worker currently holds an active `IN_FLIGHT` lease (`< in_flight_ttl_seconds`) for `(org_id, key)`. | Back off briefly and retry with the same `Idempotency-Key` to receive the cached `2xx` replay. |
| `413` | `PAYLOAD_TOO_LARGE` | Request body exceeds `max_body_bytes` (default `1_048_576` bytes). | Reduce request payload size below `max_body_bytes` or split into smaller batch items. |
| `422` | `SCHEMA_VALIDATION_FAILED` | Pydantic body model or `TypeAdapter` path/query parameter failed validation. | Apply `field_hints[i].suggested_fix` or adapt `retry_example` in a single retry. |
| `428` | `DRY_RUN_REQUIRED` | Live call hit an action with `require_dry_run=True` without an active single-use dry-run approval. | Call the identical endpoint with `X-Dry-Run: true` first, inspect `DryRunPreview`, then resend live. |
| `429` | `RATE_LIMIT_EXCEEDED` | Tenant exhausted its token bucket (`rate_limit_rps` / `rate_limit_burst`). Response includes `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining`. | Sleep for `Retry-After` seconds and retry with the identical `Idempotency-Key`. |
| `500` | `DRY_RUN_FAILED` | Unhandled exception raised inside `dry_run_fn` or `snapshot_fn` during `X-Dry-Run: true`. | Inspect server logs via `trace_id` and fix downstream read dependency. |
| `500` | `SNAPSHOT_FAILED` | Unhandled exception raised inside `snapshot_fn` prior to live handler execution (reservation aborted safely). | Inspect server logs; dry-run approval is preserved for retry once snapshot storage recovers. |
| `500` | `INTERNAL_ACTION_ERROR` | Unhandled exception raised inside the live FastAPI route handler (reservation aborted; dry-run approval restored). | Inspect server logs via `trace_id` and retry once downstream fault clears. |
| `500` | `partial_failure` (`RollbackResult`) | Step `k` of a rollback raised an exception after steps `1..k-1` succeeded and were committed as `rolled_back=1`. | Resolve the error listed in `RollbackResult.errors` and re-call the same rollback endpoint to finish steps `k..N`. |
| `503` | `degraded` (`MCPHealthResponse`) | `GET /mcp/health` observed `store.ping() == False` or a backing-store connectivity error. | Remove pod from load balancer readiness rotation and restore SQLite, PostgreSQL, or Redis availability. |
| `504` | `ACTION_TIMEOUT` | Live handler exceeded `action_timeout_seconds` / `actionTimeoutMs` (`IN_FLIGHT` lease aborted; claimed single-use `X-Dry-Run` approval restored). | Inspect downstream dependency latency via `trace_id` and retry with the identical `Idempotency-Key`. |

### JSON-RPC 2.0 Error Codes (`POST /mcp/rpc`)

| Code | Message | Cause |
| :---: | :--- | :--- |
| `-32700` | `Parse error` | Request body is not valid UTF-8 JSON. |
| `-32600` | `Invalid Request` | JSON root is not an object, `jsonrpc != "2.0"`, or `method` is missing/empty. |
| `-32601` | `Method not found` | Method is not `ping`, `initialize`, `notifications/*`, `tools/list`, or `tools/call`. |
| `-32602` | `Invalid params` | Unknown tool name, non-object `arguments`, or missing required `{path_param}`. |

---

## 5. TypeScript SDK: `AgentNativeTSRegistry` (`@agent-native-sdk/typescript` v0.4.0)

```typescript
import {
  AgentNativeTSRegistry,
  computeRequestFingerprint,
  normalizeOrgId,
  verifyJwtToken,
  type GatewayMode,
  type JWTAuthOptions,
  type MCPHealthResponse,
} from "@agent-native-sdk/typescript";
```

### `RegistryOptions` & `JWTAuthOptions`

| Option | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `appName` | `string` | Required | Application title rendered in `generateLlmsTxt()`, `generateMcpManifest()`, `/mcp/console`, and JSON-RPC `initialize`. |
| `appVersion` | `string` | `"0.4.0"` | Semantic version string. |
| `baseUrl` | `string` | `"http://localhost:3000"` | Canonical base URL without trailing slash. |
| `description` | `string` | `"Agent-First API surface..."` | Summary text rendered in `generateLlmsTxt()`. |
| `maxRecords` | `number` | `1000` | Renewal-safe FIFO bound on stored idempotency records. |
| `maxApprovals` | `number` | `1000` | Renewal-safe FIFO bound on single-use dry-run approvals. |
| `dryRunTtlMs` | `number` | `900_000` | Expiration window in milliseconds (`15` minutes) for dry-run approvals. |
| `enableGlobalRollback` | `boolean` | `false` | Enables `rollbackAll(orgId)`; returns `{ status: 403, body: AgentErrorResponse }` when `false`. |
| `enableConsole` | `boolean` | `true` | Mounts `GET /mcp/console`, `GET /mcp/records`, and `GET /mcp/approvals` on `createFetchHandler()`. |
| `apiKeys` | `Record<string, string>` | `undefined` | Static credential map (`{"<secret_token>": "<org_id>"}`) verified via SHA-256 + `crypto.timingSafeEqual` on `Authorization: Bearer` and `X-API-Key`. Coexists with `jwt`. |
| `jwt` | `JWTAuthOptions` | `undefined` | Zero-dependency JWT verification config (`secret`, `secretsByKid`, `publicKey`, `publicKeysByKid`, `issuer`, `audience`, `orgClaim`, `clockSkewSeconds`, `allowedAlgorithms`). Rejects `"alg": "none"`, enforces `exp`/`nbf`/`iss`/`aud`, and binds `orgClaim` (default `"org_id"`). |
| `mode` | `GatewayMode` (`"enforcing" \| "shadow" \| "disabled"`) | `process.env.AGENT_SDK_MODE ?? "enforcing"` | Runtime governance mode matching Python `AgentNativeSDK`. |
| `rateLimitRps` | `number` | `undefined` | Sustained per-tenant token-bucket rate in requests/second (`429 RATE_LIMIT_EXCEEDED` when exceeded). |
| `rateLimitBurst` | `number` | `Math.ceil(rateLimitRps)` | Per-tenant token-bucket burst capacity when `rateLimitRps` is enabled. |
| `maxBodyBytes` | `number` | `1_048_576` | Maximum HTTP request body size enforced by `createFetchHandler()` (`413 PAYLOAD_TOO_LARGE`). |
| `actionTimeoutMs` | `number` | `undefined` | Optional handler execution timeout in milliseconds. Exceeding this budget returns `504 ACTION_TIMEOUT` and restores any claimed single-use `requireDryRun` approval. |

### Core & Fetch Gateway Methods

- `registerAction(def: ActionDefinition<TInput, TOutput>): void`: Registers a typed action with `inputSchema`, optional `validate`, `dryRun`, `snapshot`, `rollback`, and `handler`.
- `createFetchHandler(): (request: Request) => Promise<Response>`: Returns a Web Standard Fetch handler mounting `GET /mcp/health` (`200` / `503`), `GET /llms.txt`, `GET /mcp/tools.json`, `POST /mcp/rpc` (MCP `2025-03-26` JSON-RPC 2.0), `GET /mcp/diagnostics`, `GET /mcp/metrics`, `GET /mcp/console`, `GET /mcp/records`, `GET /mcp/approvals`, `GET /mcp/rollback/:key/preview`, `POST /mcp/rollback/:key`, `GET /mcp/transactions/:txId/preview-rollback`, `POST /mcp/transactions/:txId/rollback`, `POST /mcp/rollback-all`, and all registered action routes.
- `execute(actionName: string, rawInput: Record<string, unknown>, headers?: ExecuteHeaders): Promise<ExecuteResult>`: Runs governance mode checks (`enforcing` | `shadow` | `disabled`), rate limiting (`429`), validation (`422`), tenant SHA-256 fingerprinting, `dryRun` preview (`200`), idempotency replay and redacted diff check (`200` / `409`), single-use `requireDryRun` enforcement (`428`), `snapshot` (`500 SNAPSHOT_FAILED`), and `handler` bounded by `actionTimeoutMs` (`200` / `500 INTERNAL_ACTION_ERROR` / `504 ACTION_TIMEOUT`).
- `checkHealth(): MCPHealthResponse`: Returns gateway and store readiness status (`status: "healthy" | "degraded"`).
- `previewRollback(idempotencyKey: string, orgId?: string): RollbackPreview` & `previewTransactionRollback(transactionId: string, orgId?: string): RollbackPreview`: Return non-destructive rollback previews with redacted snapshots.
- `rollback(idempotencyKey: string, orgId?: string): Promise<RollbackResult>` & `rollbackTransaction(transactionId: string, orgId?: string): Promise<RollbackResult>`: Compensate committed records in single-key or LIFO order, stopping with `status: "partial_failure"` if a callback throws.
- `rollbackAll(orgId?: string): Promise<RollbackResult | { status: 403; body: AgentErrorResponse }>`: Compensates all active records for `orgId` when `enableGlobalRollback: true`.
- `getDiagnostics(orgId?: string): MCPDiagnosticsResponse` & `renderPrometheusMetrics(): string`: Return read-only tenant telemetry counters and OpenMetrics `0.0.4` text exposition.
- `generateMcpManifest(): MCPToolsManifest` & `generateLlmsTxt(): string`: Emit discovery artifacts matching the Python gateway contract.

### Next.js App Router & Cloudflare Workers Fetch Example

```typescript
import { AgentNativeTSRegistry } from "@agent-native-sdk/typescript";

export const registry = new AgentNativeTSRegistry({
  appName: "Acme Billing Agent API",
  appVersion: "0.4.0",
  baseUrl: "https://api.acme.io",
  apiKeys: process.env.ACME_AGENT_KEY ? { [process.env.ACME_AGENT_KEY]: "org_acme" } : undefined,
  jwt: process.env.JWT_HS256_SECRET
    ? {
        secret: process.env.JWT_HS256_SECRET,
        issuer: "https://auth.acme.io",
        audience: "agent-native-sdk",
        orgClaim: "org_id",
      }
    : undefined,
  mode: "enforcing",
  rateLimitRps: 10,
  rateLimitBurst: 20,
  actionTimeoutMs: 30_000,
  enableConsole: true,
});

const handleAgentRequest = registry.createFetchHandler();

// Next.js App Router (app/api/[...slug]/route.ts)
export const GET = handleAgentRequest;
export const POST = handleAgentRequest;
export const PUT = handleAgentRequest;
export const DELETE = handleAgentRequest;

// Cloudflare Workers / Bun / Deno default export
export default { fetch: handleAgentRequest };
```

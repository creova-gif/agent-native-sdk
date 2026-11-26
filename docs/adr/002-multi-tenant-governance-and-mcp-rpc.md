# ADR-002: Multi-Tenant Governance, Fenced SQLite WAL Leases, and In-Process MCP JSON-RPC
- **Status:** Accepted
- **Owner:** Justin Mafie

## Context
Version `0.1.0` of `AgentNativeSDK` proved the `@agent_action` error-hint, `X-Dry-Run`, and LIFO rollback model ([ADR-001](001-dry-run-and-self-correcting-errors.md)), reaching `100.0%` completion (`-62.29%` tokens, `-87.88%` retries) on the 10-task Demo CRM benchmark. Preparing the gateway for multi-tenant B2B SaaS production exposed four architectural gaps:

1. **Tenant Isolation (`THREAT_MODEL.md`):** Unscoped `idempotency_key` rows, dry-run approvals, and `POST /mcp/rollback-all` allowed cross-tenant key collisions or accidental multi-tenant rollbacks when two organizations sent the same `Idempotency-Key` or `X-Agent-Transaction-Id`.
2. **Multi-Worker Concurrency & Single-Use Dry-Run Races:** In-memory `_dry_run_approvals` leaked RAM and did not coordinate across Uvicorn workers. Without a fenced `IN_FLIGHT` reservation inside SQLite, two concurrent retries with the same `(org_id, idempotency_key)` could both execute the handler, a worker stalled past its lease timeout could overwrite a reclaimed record on wakeup, and concurrent keyless calls could double-spend a single dry-run preview.
3. **Live Replay vs `require_dry_run` Ordering:** Checking `require_dry_run` (`428`) before `Idempotency-Key` caused legitimate network retries of an already committed mutation (whose single-use dry-run approval had been consumed on commit) to fail with HTTP `428` instead of replaying the stored `2xx` response.
4. **Protocol Execution & Telemetry:** Serving `GET /mcp/tools.json` without a live MCP JSON-RPC 2.0 transport forced clients to build custom HTTP bridges, and operators lacked tenant-scoped `4xx -> 2xx` self-healing metrics (`GET /mcp/diagnostics`) or zero-decorator onboarding for existing FastAPI routes.

## Decision
`AgentNativeSDK` v0.2.0 enforces five architectural contracts across `store.py`, `sdk.py`, `rpc.py`, `openapi.py`, `telemetry.py`, and `typescript/src/index.ts`:

1. **Composite `(org_id, idempotency_key)` Isolation & v2 Table Rebuild:**
   - Every HTTP entrypoint normalizes `X-Org-Id` via `normalize_org_id` (missing or whitespace-only values resolve to `"default"`).
   - `SQLiteIdempotencyStore` opens connections with `isolation_level=None`, `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, and `PRAGMA busy_timeout=1000`.
   - Schema v2 (`PRAGMA user_version = 2`) enforces `UNIQUE(org_id, idempotency_key)` on `agent_idempotency_records`, adds `idx_agent_org_tx_seq(org_id, status, rolled_back, transaction_id, seq DESC)`, and stores persistent TTL dry-run approvals in `agent_dry_run_approvals(org_id, fingerprint, expires_at)`. Legacy `user_version = 0` databases migrate inside a `BEGIN IMMEDIATE` boot lock while preserving `seq` ordering.
   - Reusing an already rolled-back key returns `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK`. `POST /mcp/rollback-all` is disabled by default (`enable_global_rollback: bool = False`, returning `403 GLOBAL_ROLLBACK_DISABLED`).

2. **`uuid4` `lease_token` Fencing & Prefix-Safe Rollbacks:**
   - Mutating calls reserve an `IN_FLIGHT` row (`in_flight_ttl_seconds=60.0`) with a fresh `uuid4` `lease_token` inside `BEGIN IMMEDIATE` (serialized in-process per `(org_id, key)` via a ref-counted `asyncio.Lock`).
   - Only a matching `WHERE lease_token = ?` clause can promote `IN_FLIGHT -> COMMITTED` on `2xx` or delete the `IN_FLIGHT` row on `>= 400`/exception abort, preventing stalled workers (`> 60s`) from clobbering a reclaimed record.
   - Rollback endpoints acquire a per-`org_id` `asyncio.Lock`, query `status = 'COMMITTED' AND rolled_back = 0`, commit completed steps in `500`-key chunks, and return HTTP `500` `RollbackResult(status="partial_failure", errors=[...])` if step `k` raises an exception after steps `1..k-1` succeeded.

3. **Idempotency-Before-Dry-Run Gate Ordering & `204` Replay Fidelity:**
   - Middleware executes in strict sequence: (a) UTF-8/JSON object check + Pydantic body and `TypeAdapter` query/path validation (enforcing URL `path_params` precedence over body fields and matching Starlette `{id:int}`/`{p:path}` converters), (b) `X-Dry-Run: true` preview saving `(org_id, fingerprint, expires_at)`, (c) live `Idempotency-Key` lookup (`200`/`204` replay via `starlette.responses.Response` preserving `media_type`, `raw_headers`, and `background`, or `409` on mismatch/rolled-back/active `IN_FLIGHT`), (d) atomic single-use `DELETE FROM agent_dry_run_approvals WHERE expires_at > ? RETURNING 1` inside `BEGIN IMMEDIATE` when `require_dry_run=True` (`428` if absent; restored if the live handler returns `>= 400` or raises).

4. **In-Process `POST /mcp/rpc` via Shared `httpx.ASGITransport` & OpenAPI Importer:**
   - `rpc.py` mounts `POST /mcp/rpc` (JSON-RPC 2.0: `initialize`, `notifications/*` -> HTTP `202` empty body, `tools/list`, `tools/call`) backed by one shared `httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False), base_url="http://agent-rpc.internal")` closed in `sdk.close()`.
   - `tools/call` validates non-empty `{path_params}`, URL-encodes path segments (`urllib.parse.quote(str(val), safe="")`), routes only declared `ActionSpec.query_params` to the query string (leaving unknown fields in the JSON body so `extra="forbid"` models trigger `422`), gives HTTP headers precedence over `params._meta`, and returns `CallToolResult(content=[...], structuredContent=..., isError=status >= 400)`.
   - `openapi.py` (`sdk.import_openapi_routes()`) inspects existing `APIRoute` entries (`GET`/`HEAD` -> `read_only=True`; `DELETE` -> `destructive=True, require_dry_run=True`) and persists imported specs across `refresh_routes()`.

5. **Bounded Read-Safe Telemetry (`GET /mcp/diagnostics`):**
   - `telemetry.py` emits structured JSON logs with W3C `traceparent` correlation, sets `X-Agent-Action`, `X-Dry-Run-Executed`, and `X-Agent-Transaction-Id` on all matched `2xx`/`4xx`/`5xx` responses, tracks `4xx -> 2xx` `self_healed_count` in bounded FIFO structures (`max_orgs=1000`, `max_pending_correlations=4096`), and serves read-only `GET /mcp/diagnostics` without evicting active tenants when unseen `X-Org-Id` values are queried.

## Alternatives Considered
1. **Call Python route functions directly from `rpc.py` instead of `httpx.ASGITransport`:** Bypassing the ASGI stack would duplicate FastAPI dependency injection, `RequestValidationError` formatting, `_agent_native_middleware` dry-run/idempotency locking, and telemetry headers. Shared `ASGITransport` adds `0.67 ms` p50 per call (`N=50` measured) while guaranteeing single-pipeline parity between REST and MCP JSON-RPC.
2. **Check `require_dry_run` before `Idempotency-Key` on live mutations:** Simpler on paper, but breaks idempotent retries whenever a client retries a timed-out `2xx` response after its single-use dry-run approval was consumed. Checking `Idempotency-Key` first lets committed retries replay `2xx` while still blocking unpreviewed fresh mutations with `428`.
3. **Run `DELETE FROM agent_dry_run_approvals WHERE expires_at <= now` on every read:** Acquires a SQLite single-writer WAL lock during read paths and degrades linearly with row count. Checking `expires_at > now` inline on reads via `idx_dry_run_expires` and throttling background `DELETE` cleanup to once every `60.0s` on writes keeps read paths lock-free.
4. **Require Redis or PostgreSQL in v0.2.0:** External network daemons break the zero-service 60-second setup bar. SQLite WAL with `lease_token` fencing covers single-host multi-worker deployments; distributed Redis/PostgreSQL adapters are tracked in `TODOS.md` for Phase 2 multi-pod deployments.

## Consequences & Failure Modes
- **Single-Host Multi-Worker Scope:** `SQLiteIdempotencyStore` coordinates workers sharing a local filesystem volume. Multi-pod deployments without a shared POSIX lock require the Phase 2 PostgreSQL/Redis store adapter (`TODOS.md`).
- **Handler Stalls Past `in_flight_ttl_seconds` (`60.0s`):** If Worker A stalls longer than `60.0s`, Worker B can reclaim the expired `IN_FLIGHT` row with a new `lease_token`. Worker A's late commit or abort is safely ignored by the `WHERE lease_token = ?` predicate, though the application handler itself must remain idempotent or check downstream constraints if external I/O ran twice.
- **Partial Rollback Recovery:** When step `k` of a multi-step rollback fails, steps `1..k-1` are persisted as `rolled_back = 1` and HTTP `500` `RollbackResult(status="partial_failure")` is returned so an operator or agent can fix the downstream dependency and re-run `POST /mcp/transactions/{tx_id}/rollback` for remaining `COMMITTED` steps `k..N` without double-undoing steps `1..k-1`.

# ADR-003: Zero-Build Embedded Governance Console and Zero-Trust Tenant Authentication
- **Status:** Accepted
- **Owner:** Justin Mafie

## Context
`AgentNativeSDK` v0.2.0 introduced multi-tenant `(org_id, idempotency_key)` SQLite WAL isolation, `uuid4` `lease_token` fencing, `POST /mcp/rpc` JSON-RPC 2.0 execution, and `GET /mcp/diagnostics` ([ADR-002](002-multi-tenant-governance-and-mcp-rpc.md)). Deploying the gateway into security-reviewed enterprise SaaS environments exposed four operational requirements before Phase 2's multi-cluster SaaS control plane ships:

1. **Unauthenticated `X-Org-Id` Header Spoofing:** Relying solely on a caller-supplied `X-Org-Id` header works behind an internal Envoy or Kong auth proxy, but fails zero-trust requirements when agents connect directly to the FastAPI gateway. Operators need built-in, constant-time API key authentication that binds each credential directly to an authorized `org_id`.
2. **Unbounded Payload Memory Exhaustion:** Reading `await request.body()` without an upper byte limit allows a misconfigured or malicious agent to send multi-hundred-megabyte JSON bodies to `@agent_action` routes or `POST /mcp/rpc`, exhausting worker memory.
3. **Single-Host Visual Inspection Without Frontend Build Chains:** While [docs/designs/control-plane-ui-spec.md](../designs/control-plane-ui-spec.md) defines the hosted Next.js 15 multi-cluster SaaS control plane, self-hosted operators running a single FastAPI service or Docker container need an immediate, zero-dependency operator UI to inspect `X-Dry-Run` approvals, audit redacted idempotency records, monitor `self_healed_count` telemetry, and trigger LIFO transaction rollbacks.
4. **Progressive Rollout & Incident Bypass:** Teams onboarding existing routes via `sdk.import_openapi_routes()` need a runtime `shadow` observation mode and an instant `disabled` bypass switch (`AGENT_SDK_MODE`) without redeploying application code.

## Decision
`AgentNativeSDK` implements four enterprise governance controls directly inside the Python core package (`security.py`, `console.py`, `sdk.py`, `store.py`, and `telemetry.py`):

1. **Constant-Time `api_keys` Principal-to-`org_id` Binding:**
   - `AgentNativeSDK` accepts `api_keys: Mapping[str, str] | None = None` (mapping `<secret_token>` -> `<authorized_org_id>`, also configurable via `AGENT_SDK_API_KEYS`).
   - When `api_keys` is non-empty, `authenticate_request` extracts credentials from `Authorization: Bearer <token>` or `X-API-Key: <token>` and evaluates every configured key using `hmac.compare_digest` so execution time does not leak token prefixes.
   - Missing or invalid credentials return HTTP `401` (`AgentErrorResponse(error_code="AUTHENTICATION_REQUIRED")`).
   - If the caller also supplies `X-Org-Id` (or JSON-RPC `params._meta.orgId`) and its normalized value differs from the principal's bound `org_id`, the gateway rejects the request with HTTP `403` (`error_code="TENANT_MISMATCH"`). When `X-Org-Id` is omitted, the gateway assigns the authenticated principal's `org_id` automatically.

2. **Request Size Cap (`max_body_bytes`) & Hardened Security Headers:**
   - `AgentNativeSDK` enforces `max_body_bytes: int = 1_048_576` (`1 MiB` default, configurable via `AGENT_SDK_MAX_BODY_BYTES`) across matched `@agent_action` routes and `POST /mcp/rpc`, returning HTTP `413` (`error_code="PAYLOAD_TOO_LARGE"`) whenever `Content-Length` or buffered body bytes exceed the limit.
   - All governance endpoints and matched action responses attach `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store`.

3. **Zero-Build WCAG 2.1 AA Governance Console (`/mcp/console`, `/mcp/records`, `/mcp/approvals`):**
   - When `enable_console: bool = True` (default), `sdk.mount(app)` exposes `GET /mcp/console` alongside tenant-scoped JSON inspection endpoints `GET /mcp/records` and `GET /mcp/approvals`, advertising `console_endpoint="/mcp/console"` in `MCPToolsManifest`.
   - `GET /mcp/console` serves a self-contained HTML5 dark-slate console meeting WCAG 2.1 AA contrast ratios, semantic `<main>`/`<nav>`/tab ARIA roles, keyboard focus management, and strict `Content-Security-Policy` (`default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`).
   - `GET /mcp/records` passes stored `request_payload`, `pre_state_snapshot`, and `response_body` objects through `redact_sensitive_data` before returning JSON, ensuring secrets, tokens, passwords, cookies, and card numbers never leave the server in cleartext. Structured telemetry logs apply the same `redact_sensitive_data` filter.

4. **Progressive Rollout Flag (`mode` / `AGENT_SDK_MODE`):**
   - `AgentNativeSDK` supports `mode: Literal["enforcing", "shadow", "disabled"]` (resolved from constructor `mode` or `AGENT_SDK_MODE`, defaulting to `"enforcing"`).
   - `enforcing` runs the full validation, dry-run, idempotency, snapshot, and rollback pipeline.
   - `shadow` records telemetry and logs policy observations while forwarding live requests directly to downstream FastAPI handlers without blocking on `428` or `409`.
   - `disabled` bypasses action interception immediately as an operational kill-switch while keeping `/llms.txt` and `/mcp/diagnostics` reachable.

## Alternatives Considered
1. **Bundle a compiled React/Vite SPA inside the Python wheel for `/mcp/console`:** Shipping compiled JavaScript bundles inside `src/agent_native_sdk/` adds a Node.js build prerequisite to Python wheel packaging, bloats wheel size, and complicates CSP auditing. A zero-build self-contained HTML/CSS/JS module in `console.py` keeps wheel builds pure Python while Phase 2's multi-cluster SaaS product uses Next.js 15 (`docs/designs/control-plane-ui-spec.md`).
2. **Compare API keys via standard dictionary lookup (`api_keys.get(token)`):** Hash-table lookups and early-exit string comparisons can leak timing differences under high-sample local network probing. Iterating configured keys with `hmac.compare_digest` guarantees constant-time comparison across the active tenant keyset.
3. **Store pre-redacted payloads inside `SQLiteIdempotencyStore`:** Redacting fields before writing `request_payload_json` or `pre_state_snapshot_json` to SQLite would corrupt SHA-256 request equivalence checks and break `rollback_fn` callbacks that depend on exact pre-mutation fields. Redacting at the egress boundary (`GET /mcp/records` and telemetry logs) preserves lossless state restoration while protecting operator consoles and log sinks.

## Consequences & Failure Modes
- **Zero-Dependency Operator Visibility:** Every FastAPI service or Docker container mounting `AgentNativeSDK` gains an instant browser governance console at `/mcp/console` with tenant-isolated rollback triggers (`POST /mcp/rollback/{key}` and `POST /mcp/transactions/{tx_id}/rollback`). Regulated deployments that prohibit embedded admin UIs can set `enable_console=False`.
- **Key Rotation Semantics:** In-process `api_keys` dictionaries support multiple simultaneous keys mapped to the same `org_id` (`{"old_key": "org_acme", "new_key": "org_acme"}`), allowing zero-downtime rolling secret rotation via environment reload before revoking old credentials.
- **Large File Uploads:** Endpoints accepting payloads larger than `1 MiB` must either raise `max_body_bytes` explicitly or use multipart `UploadFile` routes (which `import_openapi_routes()` automatically excludes from JSON buffering).

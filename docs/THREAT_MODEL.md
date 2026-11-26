# STRIDE Threat Model: AgentNativeSDK v0.3.0

- **Scope:** Python FastAPI Gateway (`src/agent_native_sdk/`), Pluggable Idempotency Stores (`SQLiteIdempotencyStore`, `InMemoryIdempotencyStore`), Embedded Governance Console (`/mcp/console`), Reference Demo CRM (`demo_crm.py`), and TypeScript Fetch Gateway (`@agent-native-sdk/typescript`)
- **Related Records:** [SECURITY.md](../SECURITY.md), [ADR-001](adr/001-dry-run-and-self-correcting-errors.md), [ADR-002](adr/002-multi-tenant-governance-and-mcp-rpc.md), [ADR-003](adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md), [ADR-004](adr/004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md)

## 1. Protected Assets

| Asset ID | Asset | Sensitivity | Security Objective |
| :--- | :--- | :--- | :--- |
| **A-01** | Tenant API Keys (`api_keys`) & Principal Bindings | Critical | Confidentiality & Integrity: prevent timing leaks, credential exposure, and cross-tenant impersonation. |
| **A-02** | Tenant Idempotency Records (`IdempotencyStore`) | High | Integrity & Isolation: guarantee composite `(org_id, idempotency_key)` uniqueness, `lease_token` fencing, and lossless `pre_state_snapshot` storage. |
| **A-03** | Single-Use Dry-Run Approvals (`agent_dry_run_approvals`) | High | Integrity: enforce `(org_id, request_fingerprint)` binding, TTL expiration (`900s`), and atomic single-use consumption on `require_dry_run=True` routes. |
| **A-04** | Downstream Host Application State & Databases | Critical | Integrity & Availability: prevent unpreviewed destructive writes, noisy-neighbor loop starvation, cross-tenant rollbacks, path traversal, and SQL identifier injection. |
| **A-05** | Telemetry, Diffs, Previews & Governance Console (`GET /mcp/*`) | High | Confidentiality & Integrity: redact secrets across logs, `409` conflict diffs, `retry_example` payloads, and rollback previews; prevent XSS/clickjacking; bound memory against scanner floods. |

## 2. Trust Boundaries & Data-Flow Architecture

```text
+------------------------+
| Untrusted AI Agent /   |  HTTP REST or POST /mcp/rpc (JSON-RPC 2.0)
| MCP Client / Browser   |  Headers: Authorization / X-API-Key, X-Org-Id, X-Dry-Run, Idempotency-Key
+-----------+------------+
            |
============|======================== [TB-1: Network & ASGI / Fetch Ingress Boundary] ================
            v
+------------------------+
| Auth, Rate & Size      |  1. Constant-time key verify (401 / 403 TENANT_MISMATCH)
| Guard (security.py)    |  2. Per-tenant TenantRateLimiter (429 RATE_LIMIT_EXCEEDED + Retry-After)
+-----------+------------+  3. Payload cap max_body_bytes=1048576 (413) & hardened CSP/security headers
            |
============|======================== [TB-2: Protocol & Schema Validation Boundary] ==================
            v
+------------------------+
| Dry-Run & Idempotency  |  4. URL path_params precedence over JSON body; urllib.parse.quote on RPC
| Engine (sdk.py / rpc)  |  5. Pydantic v2 + TypeAdapter validation (400 / 422 FieldErrorHint)
+-----------+------------+  6. Ref-counted per-(org_id, key) asyncio.Lock + redacted 409 payload diff
            |
============|======================== [TB-3: Persistence & Host Execution Boundary] ==================
            v
+------------------------+
| Host Route Handler &   |  7. IN_FLIGHT uuid4 lease_token fencing (in_flight_ttl_seconds=60.0)
| IdempotencyStore       |  8. Single-use dry-run claim / abort restore (428 DRY_RUN_REQUIRED)
| (store.py / demo_crm)  |  9. Tenant-scoped LIFO rollback & preview (enable_global_rollback=False -> 403)
+-----------+------------+
            |
============|======================== [TB-4: Observability & Operator Egress Boundary] ===============
            v
+------------------------+
| Inspector & Telemetry  | 10. redact_sensitive_data on /mcp/records, rollback previews, 409 & JSON logs
| (console/metrics/diff) | 11. Read-only GET /mcp/diagnostics & OpenMetrics GET /mcp/metrics
+------------------------+
```

## 3. STRIDE Threat Matrix

| ID | Threat Title | STRIDE Category | Attack Vector | Concrete Mitigation | Verification Test(s) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **T-01** | **Tenant Spoofing & API Key Timing Leak** | Spoofing / Elevation of Privilege | Caller omits credentials, brute-forces key prefixes via response timing, or presents a valid key for `org_a` while passing `X-Org-Id: org_b` (or JSON-RPC `params._meta.orgId: "org_b"`) to read/rollback `org_b` state. | `security.py` verifies `Authorization: Bearer` / `X-API-Key` across all configured `api_keys` using constant-time `hmac.compare_digest` (and SHA-256 `crypto.timingSafeEqual` in TypeScript `createFetchHandler()`), returning `401 AUTHENTICATION_REQUIRED` on invalid keys, rejecting mismatched `X-Org-Id` headers with `403 TENANT_MISMATCH`, and giving HTTP headers strict precedence over `params._meta` in `rpc.py`. All store tables enforce composite `(org_id, ...)` keys. | `tests/test_enterprise_security_and_console.py::test_api_key_auth_and_tenant_mismatch_protection`, `tests/test_gateway_v2.py::test_tenant_isolation_and_v2_migration`, `tests/test_gateway_v2.py::test_mcp_rpc_jsonrpc_lifecycle_and_security` |
| **T-02** | **Global Rollback Wipe** | Tampering / Denial of Service | Compromised or hallucinating agent invokes `POST /mcp/rollback-all` to undo every committed mutation across an organization's production history. | `enable_global_rollback` defaults to `False` on `AgentNativeSDK` and `AgentNativeTSRegistry`, returning HTTP `403 GLOBAL_ROLLBACK_DISABLED` and omitting `global_rollback_endpoint` from `MCPToolsManifest`. Operators must use `POST /mcp/rollback/{idempotency_key}` or `POST /mcp/transactions/{transaction_id}/rollback`. | `tests/test_smoke.py::test_idempotency_replay_and_conflict_detection`, `tests/test_gateway_v2.py::test_transaction_lifo_ordering_and_noop_rollbacks` |
| **T-03** | **Memory / Payload Denial of Service** | Denial of Service | Attacker streams oversized JSON bodies (`> 1 MiB`) or malformed non-UTF-8 byte sequences to `@agent_action` endpoints or `POST /mcp/rpc` to trigger OOM kills. | `sdk.py`, `rpc.py`, and TypeScript `createFetchHandler()` enforce `max_body_bytes=1_048_576` (`AGENT_SDK_MAX_BODY_BYTES`), rejecting oversized payloads with HTTP `413 PAYLOAD_TOO_LARGE` and non-UTF-8 / non-object bodies with HTTP `400 INVALID_JSON_BODY`. | `tests/test_enterprise_security_and_console.py::test_max_body_bytes_payload_too_large_413`, `tests/test_gateway_v2.py::test_non_utf8_and_non_dict_json_rejected_400` |
| **T-04** | **Dry-Run Replay & TOCTOU Double-Spend** | Tampering / Repudiation | Agent previews a destructive action once (`X-Dry-Run: true`) and attempts to execute it multiple times live, or reuses an already rolled-back `Idempotency-Key` to bypass `require_dry_run=True`. | `IdempotencyStore` implementations claim single-use `(org_id, request_fingerprint)` approvals atomically (`dry_run_ttl_seconds=900.0`), delete approvals on every live `2xx` commit (keyed or keyless), restore approvals only if execution aborts (`>= 400`), and block rolled-back keys with `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK`. | `tests/test_gateway_v2.py::test_dry_run_single_use_and_replay_ordering`, `tests/test_gateway_v2.py::test_idempotency_rolled_back_key_reuse_409` |
| **T-05** | **Stale Worker Lease Clobber** | Tampering | Worker A stalls past `in_flight_ttl_seconds` (`60.0s`); Worker B reclaims the expired `IN_FLIGHT` row and commits fresh state; Worker A wakes up and overwrites Worker B's committed record. | Every `IN_FLIGHT` reservation generates a `uuid4` `lease_token`. `commit_execution` and `abort_execution` validate `(org_id, idempotency_key, lease_token)`, causing stale worker writes to return `False` without mutating state while active concurrent callers receive `409 IDEMPOTENCY_KEY_IN_FLIGHT`. | `tests/test_gateway_v2.py::test_concurrent_idempotency_and_in_flight_lease` |
| **T-06** | **URL Path/Body Parameter Confusion & RPC Traversal** | Tampering / Elevation of Privilege | Caller sends `POST /items/real_id` with JSON body `{"item_id": "victim_id"}` to poison `snapshot_fn` / request fingerprints, or sends `{"contact_id": "../admin"}` over `POST /mcp/rpc` `tools/call` to traverse onto undecorated admin routes. | `_validate_request_inputs` merges `{**validated_query, **validated_body, **validated_path}` so URL `path_params` unconditionally overwrite body keys. `rpc.py` encodes every path parameter via `urllib.parse.quote(str(val), safe="")` and routes only declared `query_params` to the query string. | `tests/test_gateway_v2.py::test_path_params_precedence_over_body_spoofing`, `tests/test_gateway_v2.py::test_mcp_rpc_jsonrpc_lifecycle_and_security` |
| **T-07** | **Secret Leakage in Logs, 409 Conflicts & Inspector Console** | Information Disclosure | Action payloads, snapshots, or responses containing `api_key`, `password`, `token`, `authorization`, `cookie`, or `secret` fields are written to stdout logs, exposed via `GET /mcp/records` or rollback previews, or exfiltrated by probing an existing `Idempotency-Key` with a modified body to trigger `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`. | `redact_sensitive_data` in `security.py` recursively scrubs sensitive keys (`"[REDACTED]"`) across nested dicts, lists, and header pairs before `GET /mcp/records` serialization, rollback preview steps, and telemetry event emission. In `diff.py` and `sdk.py`, both `retry_example` and `constraints.diff` are redacted on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` so secrets in prior committed payloads cannot be exfiltrated via `Idempotency-Key` conflict probing, while raw store snapshots remain intact for internal `rollback_fn` execution. | `tests/test_enterprise_security_and_console.py::test_sensitive_field_redaction_in_records_and_telemetry` |
| **T-08** | **Scanner FIFO Eviction on Diagnostics** | Denial of Service | Unauthenticated or multi-tenant polling loops send thousands of random `X-Org-Id` values to `GET /mcp/diagnostics` to evict legitimate tenant telemetry counters from memory. | `AgentTelemetry` bounds memory via FIFO caps (`max_orgs=1000`, `max_pending_correlations=4096`), and `get_diagnostics()` performs a pure read-only lookup that returns zeroed `MCPDiagnosticsResponse` objects for unseen orgs without inserting into or evicting `_org_metrics`. | `tests/test_gateway_v2.py::test_diagnostics_headers_and_self_healed_telemetry` |
| **T-09** | **SQL Identifier Injection in Reference CRM** | Tampering / Information Disclosure | Malicious table or column names passed into `CRMDatabase.get_row` or `restore_table_row` attempt stacked queries or `OR 1=1` injection during snapshot/rollback hooks. | `_validate_sql_identifier` enforces `^[a-zA-Z_][a-zA-Z0-9_]*$` on every table and column identifier in `demo_crm.py`, raising `ValueError` on non-matching inputs while binding all values with SQLite `?` parameters. | `tests/test_gateway_v2.py::test_nested_field_hints_zero_action_cache_and_sql_allowlist` |
| **T-10** | **Governance Console XSS & Clickjacking** | Tampering / Elevation of Privilege | Attacker injects `<script>` payloads inside action parameters or embeds `/mcp/console` in a cross-origin `<iframe>` to trick an operator into triggering a tenant rollback. | `GET /mcp/console` sets `Content-Security-Policy` (`default-src 'none'; ... frame-ancestors 'none'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`, and escapes HTML entities / renders untrusted JSON via `textContent`. Deployments can also set `enable_console=False`. | `tests/test_enterprise_security_and_console.py::test_governance_console_csp_wcag_and_endpoints` |
| **T-11** | **Runaway Agent Loop & Noisy-Neighbor Tenant Exhaustion** | Denial of Service | Misconfigured or hallucinating autonomous agent enters a tight retry/tool-call loop under one `org_id`, starving event-loop CPU, store write locks, or downstream quotas for co-hosted tenants. | `TenantRateLimiter` enforces per-tenant token-bucket rate limiting (`rate_limit_rps`, `rate_limit_burst`, bounded FIFO `max_orgs=2000`) across Python `AgentNativeSDK` and TypeScript `createFetchHandler()`, rejecting excess traffic with HTTP `429 RATE_LIMIT_EXCEEDED` and `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining` headers. | `tests/test_v03_enterprise_evolution.py::test_per_tenant_rate_limiting_429_and_headers` |

## 4. Residual Risks & Operational Boundaries

1. **Single-Host vs. Multi-Pod Store Topology:** `SQLiteIdempotencyStore` coordinates multi-worker Uvicorn processes sharing a local POSIX volume, and `InMemoryIdempotencyStore` bounds memory within a single stateless worker. Horizontally scaled multi-pod deployments require implementing the `@runtime_checkable IdempotencyStore` protocol over PostgreSQL or Redis ([TODOS.md](../TODOS.md)).
2. **External Non-Transactional Side Effects:** If a route handler dispatches an irreversible external side effect (such as sending an outbound email or webhook) without checking `request.state.is_dry_run` or registering a compensating `rollback_fn`, SDK rollback restores database state but cannot recall the external transmission (`RollbackPreview.irreversible_actions` flags any committed step lacking `rollback_fn`).
3. **Production Secret Storage:** Never commit `.env` files or static API keys into source control; inject `AGENT_SDK_API_KEYS` from a secret manager (AWS Secrets Manager, GCP Secret Manager, or Kubernetes Secrets) at container startup.

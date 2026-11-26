# Security Policy

## Supported Versions

Security patches are published for the `0.3.x` and `0.2.x` minor release series of `agent-native-sdk` (Python) and `@agent-native-sdk/typescript` (Node.js and Web Fetch runtimes).

| Version | Supported | Notes |
| :--- | :---: | :--- |
| `0.3.x` | Yes | Pluggable `IdempotencyStore`, redacted `409` `retry_example` & payload diffs, per-tenant `429` rate limiting, OpenMetrics, TypeScript Fetch gateway |
| `0.2.x` | Yes | Multi-tenant WAL fencing, constant-time `api_keys` auth, `max_body_bytes` cap, hardened `/mcp/console` |
| `< 0.2.0` | No | Single-tenant prototype; upgrade to `0.3.0` or newer immediately |

## Reporting a Vulnerability

Do not open public GitHub issues or pull requests for undisclosed security vulnerabilities.

1. Submit a private report through [GitHub Security Advisories](https://github.com/justinmafie/agent-native-sdk/security/advisories/new).
2. Include the affected version, endpoint or module (`sdk.py`, `security.py`, `store.py`, `diff.py`, `rpc.py`, `console.py`, or `typescript/src/index.ts`), minimal reproduction payload, and impact assessment.
3. **Response SLAs:**
   - **Initial triage and acknowledgment:** within **48 hours**.
   - **Critical / high-severity patch and advisory publication:** within **7 calendar days** of reproduction.
   - **Medium / low-severity remediation:** next scheduled patch release.

## Security-by-Design Controls in v0.3.0

`AgentNativeSDK` enforces defense-in-depth controls at the ASGI / Web Fetch gateway and storage layers:

### 1. Constant-Time Tenant Authentication & Principal Binding
- When `api_keys={"<secret>": "org_acme"}` (or `AGENT_SDK_API_KEYS`) is configured on `AgentNativeSDK` or `AgentNativeTSRegistry`, every request to `/llms.txt`, `/mcp/*`, and registered action endpoints must present a valid credential via `Authorization: Bearer <token>` or `X-API-Key: <token>`.
- Token verification iterates registered credentials using constant-time `hmac.compare_digest` in Python and SHA-256 `crypto.timingSafeEqual` in TypeScript to prevent timing side-channel attacks.
- Missing or unrecognized tokens fail closed with HTTP `401 AUTHENTICATION_REQUIRED`.
- Cross-tenant header spoofing (presenting a token bound to `org_acme` while sending `X-Org-Id: org_other` or JSON-RPC `_meta.orgId: "org_other"`) is rejected with HTTP `403 TENANT_MISMATCH`. When `X-Org-Id` is omitted by an authenticated caller, the gateway binds the request directly to the principal's assigned `org_id`.

### 2. Pluggable Store Tenant Isolation & Lease Fencing
- Both `SQLiteIdempotencyStore` (WAL `BEGIN IMMEDIATE`) and `InMemoryIdempotencyStore` (bounded FIFO `max_records=5000`, `max_approvals=5000`) implement `@runtime_checkable IdempotencyStore`, keying every idempotency record, SHA-256 request fingerprint, dry-run approval, rollback preview, and LIFO rollback query by composite `(org_id, idempotency_key)`.
- Active executions reserve an `IN_FLIGHT` record (`in_flight_ttl_seconds=60.0`) fenced by a `uuid4` `lease_token`. Commits and aborts validate the matching `lease_token`, blocking stalled workers from overwriting reclaimed records.
- Rolled-back keys enter a terminal state and reject replay or mutation attempts with HTTP `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK`.
- `POST /mcp/rollback-all` is disabled by default (`enable_global_rollback=False`), returning HTTP `403 GLOBAL_ROLLBACK_DISABLED` so rollbacks stay scoped to an explicit `Idempotency-Key` or `X-Agent-Transaction-Id`.

### 3. Request Payload Size Guard & Per-Tenant Rate Limiting
- `max_body_bytes` (default `1_048_576` bytes / `1 MiB`, configurable via `AGENT_SDK_MAX_BODY_BYTES`) caps incoming request bodies on action routes and `POST /mcp/rpc` before JSON parsing, returning HTTP `413 PAYLOAD_TOO_LARGE` to prevent memory exhaustion.
- `TenantRateLimiter` (`rate_limit_rps` / `AGENT_SDK_RATE_LIMIT_RPS` and `rate_limit_burst` / `AGENT_SDK_RATE_LIMIT_BURST`, bounded FIFO `max_orgs=2000`) isolates co-hosted tenants from runaway agent loops, returning HTTP `429 RATE_LIMIT_EXCEEDED` with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining` headers.

### 4. Recursive Sensitive-Field Redaction (Logs, Inspector, Previews & `409` Conflicts)
- `redact_sensitive_data` recursively masks secret-bearing keys (`password`, `secret`, `token`, `api_key`, `authorization`, `cookie`, `set-cookie`, `ssn`, `credit_card`, `client_secret`, `private_key`) across structured telemetry logs, `GET /mcp/records` inspector payloads, and read-only `RollbackPreview` endpoints (`GET /mcp/rollback/{key}/preview`, `GET /mcp/transactions/{tx_id}/preview-rollback`).
- On `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`, `diff.py` and `sdk.py` redact both `retry_example` and `constraints.diff` so sensitive values in previously committed payloads cannot be exfiltrated by probing an existing `Idempotency-Key` with an altered request body.

### 5. Parameter Precedence, Path Encoding & SQL Identifier Allowlisting
- URL `path_params` extracted by routing always override colliding keys in JSON bodies (`T-06`), preventing pre-execution snapshot or fingerprint spoofing.
- `POST /mcp/rpc` encodes every substituted path parameter with `urllib.parse.quote(str(val), safe="")` (and `encodeURIComponent` in TypeScript), blocking `../` path traversal across routes, and enforces HTTP header precedence over `params._meta`.
- Reference database helpers in `CRMDatabase` validate table and column identifiers against `^[a-zA-Z_][a-zA-Z0-9_]*$` and bind all row values via parameterized SQLite placeholders.

### 6. Hardened HTTP Security Headers & Strict Console CSP
- SDK governance and action responses attach `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store`.
- The embedded governance console (`GET /mcp/console`) enforces a strict `Content-Security-Policy` (`default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`), escapes dynamic tenant strings prior to DOM rendering, and previews rollback steps inside an accessible modal `<dialog>` before execution.

## Regulatory & Privacy Workflow Alignment

`AgentNativeSDK` is an open-source library distributed under the MIT License and does not carry standalone third-party compliance certifications. Host applications operating under SOC 2, GDPR, or HIPAA programs can map the SDK's technical controls as follows:

- **SOC 2 (CC6 Logical Access & CC7 System Operations):** Configure `api_keys` to enforce principal-to-tenant isolation (`CC6.1`), configure `rate_limit_rps` to bound per-tenant resource consumption, scrape `GET /mcp/metrics` into Prometheus, and ingest structured `agent_native_sdk` JSON logs containing W3C `trace_id`, `org_id`, `transaction_id`, `action_name`, `mode`, `status_code`, and `latency_ms` into your SIEM (`CC7.2`).
- **GDPR (Data Minimization & Storage Limitation):** Ephemeral dry-run approvals (`dry_run_ttl_seconds=900.0`) and expired `IN_FLIGHT` leases (`in_flight_ttl_seconds=60.0`) are pruned automatically, while `redact_sensitive_data` strips credential fields from inspector, preview, `409` diff, and telemetry outputs. Operators should schedule retention pruning on persistent `IdempotencyStore` backends matching their data-processing agreements.
- **HIPAA / Regulated Workloads:** Never store unencrypted PHI or PII in repository test fixtures or static `example_payload` definitions. Place SQLite WAL files (`db_path`) on encrypted volumes, configure per-tenant `api_keys`, and set `enable_console=False` on internet-facing gateways unless fronted by authenticated operator SSO.

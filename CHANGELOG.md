# Changelog

All notable changes to `AgentNativeSDK` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Durable egress outbox sidecar (`src/agent_native_sdk/egress.py`; TypeScript mirror `typescript/src/egress.ts`) enabling the SDK's first outbound data path for control-plane ingestion, audit, and metered billing (EXP-A / T8, [ADR-007](docs/adr/007-egress-outbox-sidecar.md)). Opt-in via `AgentNativeSDK(egress_db_path=..., egress_max_pending=50_000, cluster_id="default")`: committed keyed mutations emit `record.committed` events through a `PENDING → COMMIT_CONFIRMED → FLUSHED` state machine (plus `ABORTED` tombstones) in a SQLite WAL sidecar (`sdk_egress_queue.db`) with an immutable `cluster_instance_id`, `schema_version` (`agent-sdk-egress/1`), display `cluster_id`, `org_id`, backend-issued `record_seq`, and metadata-only payloads. Egress is strictly best-effort — sidecar failures increment `append_lost_total` and never block or fail the record commit; bounded capacity drops new events (stop-new) and emits coalesced `gap.marker` reconciliation signals. `EgressQueue.claim_batch`/`ack_batch`/`release_batch` provide multi-worker fencing-token leasing; `EgressClient.flush_once()`/`flush_all()` POST `EgressFlushPayload` batches to a plane endpoint; `reconcile_pending` resolves crash-orphaned `PENDING` rows against the record store at mount. New `agent_egress_buffer_depth`/`flushed_total`/`dropped_total`/`append_lost_total` metrics on `GET /mcp/metrics` and egress depth on `GET /mcp/diagnostics`.
- Optional remote OIDC JWKS fetcher `RemoteJWKSFetcher` (`src/agent_native_sdk/jwks.py` in Python; `typescript/src/jwt.ts` in TypeScript) with a background-refreshing key-rotation cache: HTTPS-only trust configuration with host allowlist, DNS resolve-check SSRF guard denying loopback/link-local/private/reserved/multicast ranges, no redirect following, bounded TTL refresh with jitter, stale-while-error retention that never poisons the cache on empty or malformed documents, `stale_max_age_seconds` fail-closed expiry, and `jwks_fetch_errors` / `jwks_empty_keys` observable counters. A `kid` miss never triggers a synchronous in-request fetch — the cache is consulted read-only and schedules a throttled background refresh; unknown `kid` values fail closed unless present in `pinned_keys_by_kid`.
- Optional `agent-native-sdk[crypto]` extra (`cryptography>=43.0`) enabling built-in `RS256` and `ES256` verification on Python `JWTVerifier` via `public_keys_by_kid`, including JWK→PEM conversion in the JWKS fetcher, plus `ES256` support in the TypeScript verifier for cross-runtime parity. The zero-dependency stdlib path (HS256 + `custom_signature_verifier`) remains unchanged for installs without the extra.
- Live key-source seams feeding the fetcher into both verifiers: `JWTVerifier(public_keys_by_kid=fetcher.key_view)` on Python and `JWKKeySource` (`keyView`) accepted alongside `Record`/`ReadonlyMap` on TypeScript `publicKeysByKid`, so miss-tracking, pinned-key fallback, and expiry logic stay inside each verifier.

### Security
- Mitigated JWKS endpoint trust-boundary abuse: fetch URL is deploy-time configuration (never per-request input), restricted to HTTPS with an explicit host allowlist, redirects are never followed, and resolved addresses are denied when loopback/link-local/private/reserved/multicast/unspecified (threat rows S-1/S-2).

## [0.4.0] - 2026-11-26

### Added
- Multi-pod distributed storage adapters `PostgresIdempotencyStore` (PEP-249 structural `Protocol` using `INSERT ... ON CONFLICT`, `lease_token` predicates, `DELETE ... RETURNING` atomic single-use dry-run claims, and `BIGSERIAL seq` LIFO ordering) and `RedisIdempotencyStore` (`redis-py` structural `Protocol` using atomic Lua `eval` scripts and `INCR` LIFO `seq` counters) in `src/agent_native_sdk/distributed_stores.py` with zero mandatory C/Rust driver dependencies ([ADR-005](docs/adr/005-distributed-stores-jwt-federation-and-health-timeouts.md)).
- Zero-dependency JWT principal federation (`JWTVerifier` and `JWTClaims` in `src/agent_native_sdk/jwt_auth.py`; `verifyJwtToken` and `JWTAuthOptions` in `typescript/src/jwt.ts`) supporting `HS256`, `kid` rotation maps (`secrets_by_kid`, `public_keys_by_kid`), asymmetric `RS256` / custom verifiers, `exp` (`401 TOKEN_EXPIRED`), `nbf` / `iss` / `aud` (`401 INVALID_AUTH_TOKEN`), `org_claim` binding (`403 MISSING_TENANT_CLAIM`), and dual-credential coexistence alongside static `api_keys`.
- Store-aware readiness and liveness probe (`GET /mcp/health`, `MCPHealthResponse`, and `IdempotencyStore.ping()`) returning HTTP `200` (`status="healthy"`) when the backing store responds or HTTP `503` (`status="degraded"`) when connectivity fails, plus updated `Dockerfile` `HEALTHCHECK` targeting `/mcp/health`.
- Bounded live handler execution timeout (`action_timeout_seconds` / `AGENT_SDK_ACTION_TIMEOUT_SECONDS` in Python; `actionTimeoutMs` in TypeScript) returning HTTP `504 ACTION_TIMEOUT`, releasing the per-`(org_id, key)` lock, aborting the `IN_FLIGHT` reservation, and restoring claimed single-use `X-Dry-Run` approvals.
- TypeScript Governance Console parity (`GET /mcp/console`, `GET /mcp/records`, and `GET /mcp/approvals` gated by `enableConsole: boolean = true` on `AgentNativeTSRegistry.createFetchHandler()`).

### Changed
- Refactored `src/agent_native_sdk/errors.py` into single-purpose field-hint helpers so every module in `src/agent_native_sdk/` satisfies Ruff `C901` (`CC <= 5`) with zero per-file complexity exemptions, and bumped default `app_version` across Python and TypeScript packages to `"0.4.0"`.
- Updated `docs/API_REFERENCE.md`, `docs/OPERATIONS_RUNBOOK.md` (Kubernetes probe YAML, PostgreSQL/Redis multi-pod sizing, Playbook 6), `SECURITY.md`, `docs/THREAT_MODEL.md`, `.env.example`, `TODOS.md`, and `TASKS.md` for `v0.4.0`.

### Security
- Mitigated JWT algorithm confusion (`"alg": "none"`), expired token replay, cross-audience substitution, and forged tenant claims via strict `allowed_algorithms` enforcement, constant-time signature checks, `403 MISSING_TENANT_CLAIM`, and `403 TENANT_MISMATCH` (`T-12`).
- Mitigated hung downstream handler lock and worker exhaustion via `action_timeout_seconds` / `actionTimeoutMs` (`504 ACTION_TIMEOUT`) with atomic `IN_FLIGHT` lease abort and single-use dry-run approval restoration (`T-13`).

## [0.3.0] - 2026-11-26

### Added
- Pluggable `@runtime_checkable class IdempotencyStore(Protocol)` (14-method tenant-isolated storage contract) and zero-disk bounded-FIFO `InMemoryIdempotencyStore` (`max_records=5000`, `max_approvals=5000`, `lease_token` fencing, and monotonic LIFO `seq` ordering) for stateless edge runtimes and custom PostgreSQL/Redis store adapters ([ADR-004](docs/adr/004-pluggable-store-protocol-rate-limiting-and-fetch-transport.md)).
- Field-level `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` diff hints (`compute_payload_diff` in `src/agent_native_sdk/diff.py` emitting `{added, removed, changed, changed_fields}` inside `field_hints[0].constraints.diff`) to accelerate single-turn agent self-correction on accidental key reuse.
- Non-destructive rollback previews (`RollbackPreview`, `RollbackPreviewStep`, `build_rollback_preview`, `sdk.preview_rollback()`, `sdk.preview_transaction_rollback()`, `GET /mcp/rollback/{idempotency_key}/preview`, and `GET /mcp/transactions/{transaction_id}/preview-rollback`) surfacing LIFO step order, redacted `pre_state_snapshot` state, and `irreversible_actions` before live compensation.
- Per-tenant token-bucket rate limiting (`TenantRateLimiter`, `RateLimitDecision`, `rate_limit_rps` / `AGENT_SDK_RATE_LIMIT_RPS`, and `rate_limit_burst` / `AGENT_SDK_RATE_LIMIT_BURST` with bounded FIFO `max_orgs=2000`) returning HTTP `429 RATE_LIMIT_EXCEEDED` with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining` headers.
- Zero-dependency OpenMetrics / Prometheus endpoint (`GET /mcp/metrics`, `text/plain; version=0.0.4; charset=utf-8`) exporting gateway and per-tenant request, dry-run, idempotent replay, validation error, self-healed, rate-limited, and rollback counters.
- TypeScript Web Standard Fetch gateway (`registry.createFetchHandler()` in `@agent-native-sdk/typescript` v0.3.0) bringing `GET /llms.txt`, `GET /mcp/tools.json`, `POST /mcp/rpc` (MCP `2025-03-26` JSON-RPC 2.0), `GET /mcp/diagnostics`, `GET /mcp/metrics`, rollback and rollback-preview routes, `GatewayMode` (`AGENT_SDK_MODE`), SHA-256 `crypto.timingSafeEqual` `apiKeys` auth, per-tenant rate limiting (`rateLimitRps`, `rateLimitBurst`), `maxBodyBytes`, `previewRollback()`, `previewTransactionRollback()`, `getDiagnostics()`, and `renderPrometheusMetrics()` to Next.js App Router, Hono, Bun, Deno, and Cloudflare Workers.

### Changed
- Upgraded `AgentNativeSDK(store=...)` to accept any `IdempotencyStore` implementation and bumped default `app_version` across Python and TypeScript packages to `"0.3.0"`.
- Upgraded the embedded Governance Console (`GET /mcp/console`) confirmation `<dialog>` to fetch and display live `RollbackPreview` step tables (highlighting irreversible steps) before executing rollbacks, and enforced WCAG 2.4.3 focus restoration back to the originating trigger button on close.

### Security
- Redacted both `retry_example` and `constraints.diff` via `redact_sensitive_data` on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` (`diff.py` and `sdk.py`), preventing sensitive values in previously committed payloads from being exfiltrated by probing an existing `Idempotency-Key` with a modified body (`T-07`).
- Mitigated noisy-neighbor runaway agent loops via bounded-FIFO (`max_orgs=2000`) per-tenant token-bucket rate limiting (`429 RATE_LIMIT_EXCEEDED`) across Python and TypeScript gateways (`T-11`).

## [0.2.0] - 2026-11-26

### Added
- Multi-tenant `org_id` isolation (`X-Org-Id` HTTP header, with missing or blank values normalized to `"default"`) across `SQLiteIdempotencyStore`, `compute_request_fingerprint`, single-use dry-run approvals, `MCPToolsManifest`, `/llms.txt`, diagnostics, and all `/mcp/rollback*` routes.
- Embedded zero-build WCAG 2.1 AA Governance Console (`GET /mcp/console` in `src/agent_native_sdk/console.py`) plus tenant-scoped inspection routes (`GET /mcp/records` and `GET /mcp/approvals`, gated by `enable_console: bool = True`) advertised via `console_endpoint` in `MCPToolsManifest` ([ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md)).
- Progressive runtime governance flag `mode` / `AGENT_SDK_MODE` (`enforcing` | `shadow` | `disabled`) enabling staged shadow rollouts and instant bypass without code changes.
- Streamable HTTP MCP JSON-RPC 2.0 endpoint (`POST /mcp/rpc` in `src/agent_native_sdk/rpc.py`) supporting `ping`, `initialize`, `notifications/*` (HTTP `202` empty body), `tools/list`, and `tools/call` via a shared in-process `httpx.AsyncClient` and `ASGITransport`.
- Tenant-scoped observability and self-healing telemetry (`src/agent_native_sdk/telemetry.py` and `GET /mcp/diagnostics`) emitting redacted structured JSON logs with W3C `traceparent` correlation, bounded FIFO tenant maps, `4xx -> 2xx` `self_healed_count` tracking, and `X-Agent-Action`, `X-Dry-Run-Executed`, and `X-Agent-Transaction-Id` response headers.
- Zero-decorator FastAPI onboarding via `sdk.import_openapi_routes()` (`src/agent_native_sdk/openapi.py`), automatically mapping `GET`/`HEAD` routes to `read_only=True` and `DELETE` routes to `destructive=True, require_dry_run=True` while persisting imported specs across `refresh_routes()`.
- Reproducible benchmark CLI (`benchmarks/run_benchmarks.py --check`), multi-stage non-root `Dockerfile` (`python:3.12-slim`, UID `10001` `agentuser`, `/llms.txt` healthcheck), `.dockerignore`, `.env.example`, [SECURITY.md](SECURITY.md), `.github/CODEOWNERS`, `.github/dependabot.yml`, [docs/API_REFERENCE.md](docs/API_REFERENCE.md), [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md), 10-threat STRIDE [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), [ADR-002](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md), [ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md), Phase 2 Control Plane UI specification ([docs/designs/control-plane-ui-spec.md](docs/designs/control-plane-ui-spec.md)), architecture SVG ([docs/assets/gateway-flow.svg](docs/assets/gateway-flow.svg)), [TODOS.md](TODOS.md), [CONTRIBUTING.md](CONTRIBUTING.md), [LICENSE](LICENSE), `.gitignore`, and GitHub issue/PR templates.

### Changed
- Upgraded `SQLiteIdempotencyStore` to schema v2 (`PRAGMA user_version = 2`) with `isolation_level=None`, `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=1000`, `BEGIN IMMEDIATE` `IN_FLIGHT` leases (`in_flight_ttl_seconds=60.0`) fenced by `uuid4` `lease_token`, automatic `v0 -> v2` table-rebuild migration, and SQLite-backed `agent_dry_run_approvals` (`dry_run_ttl_seconds=900.0`).
- Reordered live middleware gates so `Idempotency-Key` lookup runs before `require_dry_run` (`428`), while atomically claiming single-use dry-run approvals inside `BEGIN IMMEDIATE` (restoring the approval on `>= 400` or uncaught exceptions) and consuming approvals on every live mutating `2xx` response.
- Decomposed `sdk.py`, `store.py`, `telemetry.py`, `rpc.py`, `openapi.py`, `security.py`, and `console.py` so every function satisfies `CC <= 5` (`Ruff C90`), added `TypeAdapter` query/path validation during `X-Dry-Run: true`, compiled Starlette `route.path_format` and `param_convertors` (`{id:int}`, `{p:path}`), and switched cached replays to `starlette.responses.Response` to preserve `204 No Content`, multi-value `raw_headers`, and `background` tasks.
- Rescued unhandled exceptions in dry-run (`500 DRY_RUN_FAILED`), snapshot (`500 SNAPSHOT_FAILED`), live handlers (`500 INTERNAL_ACTION_ERROR`), and all rollback endpoints (`500 RollbackResult(status="partial_failure")` with prefix commits for completed steps).
- Upgraded TypeScript `AgentNativeTSRegistry` (`@agent-native-sdk/typescript`) to full core parity: `orgId` scoping, recursive key-sorted `node:crypto` SHA-256 fingerprints, single-use `requireDryRun` consumption on keyed and keyless calls, renewal-safe bounded FIFO `Map` storage (`maxRecords=1000`, `maxApprovals=1000`), and `404`/`409`/`428` error responses.
- Split GitHub Actions CI (`.github/workflows/ci.yml`) into parallel `python-sdk` (Python 3.12, `ruff check`, `mypy --strict`, `pytest --cov-fail-under=90`, shim verification, and `benchmarks/run_benchmarks.py --check`) and `typescript-sdk` (Node 22 `npm test`) jobs.

### Security
- Added zero-trust constant-time `hmac.compare_digest` API key verification (`api_keys` / `AGENT_SDK_API_KEYS` in `src/agent_native_sdk/security.py`), rejecting unauthenticated calls with `401 AUTHENTICATION_REQUIRED` and cross-tenant `X-Org-Id` spoofing with `403 TENANT_MISMATCH`.
- Enforced `max_body_bytes=1_048_576` (`AGENT_SDK_MAX_BODY_BYTES`) across action routes and `POST /mcp/rpc`, returning `413 PAYLOAD_TOO_LARGE` before buffering unbounded payloads.
- Added recursive sensitive-field masking (`redact_sensitive_data`) across `GET /mcp/records` inspector responses and structured telemetry logs, plus hardened HTTP security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`, and strict `Content-Security-Policy` on `/mcp/console`).
- Gated `POST /mcp/rollback-all` behind `enable_global_rollback: bool = False` (`403 GLOBAL_ROLLBACK_DISABLED` by default) and rejected reuse of already rolled-back idempotency keys with `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK`.
- Enforced URL `path_params` precedence over JSON body fields, URL-encoded RPC path parameters (`urllib.parse.quote(val, safe="")`), gave HTTP headers precedence over `params._meta`, and validated SQL table and column identifiers in `demo_crm.py` against `^[a-zA-Z_][a-zA-Z0-9_]*$`.

## [0.1.0] - 2026-11-25

### Added
- `@agent_action` FastAPI decorator and `AgentNativeSDK` middleware generating `/llms.txt` and `/mcp/tools.json` (`2025-03-26` specification).
- Self-correcting `AgentErrorResponse` interception for Pydantic `422` validation failures and domain `AgentActionError` exceptions with `FieldErrorHint` metadata and `retry_example` payloads ([ADR-001](docs/adr/001-dry-run-and-self-correcting-errors.md)).
- `X-Dry-Run: true` preview execution (`DryRunPreview`) and `require_dry_run` HTTP `428` guard.
- SQLite `Idempotency-Key` deduplication and LIFO compensating rollback endpoints (`POST /mcp/rollback/{idempotency_key}`, `POST /mcp/transactions/{transaction_id}/rollback`, `POST /mcp/rollback-all`).
- Initial TypeScript `AgentNativeTSRegistry` package (`typescript/src/index.ts`).
- 10-action Demo CRM (`examples/demo-crm/`) and deterministic 10-task benchmark harness (`src/agent_native_sdk/eval_harness.py`) achieving `100.0%` task completion vs `70.0%` raw REST baseline, `-62.29%` token usage, `-87.88%` retries, and `100.0%` database state restoration.

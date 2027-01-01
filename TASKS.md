# agent-native-sdk: Execution Checklist

## Wave 1: Day 1-5 Setup
- [x] Set up `python/`, `typescript/`, and `examples/demo-crm/` directories
- [x] Implement `@agent_action` decorator for FastAPI generating `/llms.txt` and `/mcp/tools.json`
- [x] Add `X-Dry-Run` and `Idempotency-Key` middleware with compensating rollback hooks
- [x] Verify an agent completes 10 CRM tasks and `rollback()` restores exact initial DB state

## Wave 2: MVP & Eval Gate
- [x] Write ADR-001 in `docs/adr/`
- [x] Implement core pipeline + deterministic unit/eval tests
- [x] Verify CI workflow passes (`ruff`, `mypy --strict`, `pytest`, and TypeScript tests)

## Wave 2.5: v0.2.0 Multi-Tenant Gateway, MCP JSON-RPC, OpenAPI Importer, TS Parity & Repo Polish
- [x] Enforce `X-Org-Id` multi-tenant isolation, SQLite WAL v2 `lease_token` fencing, and `403` global rollback gate (`T1`, `T2`)
- [x] Order live `Idempotency-Key` replay before `require_dry_run` (`428`), consume single-use dry-run approvals atomically, and return `500 partial_failure` on failed rollback steps (`T2`)
- [x] Enforce `CC <= 5` (`Ruff C90`), Starlette path converter matching, `TypeAdapter` dry-run query/path checks, and `204` `starlette.responses.Response` replay fidelity (`T3`)
- [x] Ship `GET /mcp/diagnostics` self-healing telemetry (`telemetry.py`), `POST /mcp/rpc` JSON-RPC 2.0 (`rpc.py`), and zero-decorator `sdk.import_openapi_routes()` (`openapi.py`) (`T5`, `T6`, `T7`)
- [x] Upgrade TypeScript `AgentNativeTSRegistry` to multi-tenant SHA-256 and bounded FIFO parity (`T4`)
- [x] Publish `ADR-002`, `docs/designs/control-plane-ui-spec.md`, `docs/assets/gateway-flow.svg`, `TODOS.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `LICENSE`, `.gitignore`, and GitHub CI/issue/PR templates (`T8`)

## Wave 2.8: Enterprise Zero-Trust Auth, Embedded Governance Console, Container & SRE Readiness
- [x] Enforce constant-time `hmac.compare_digest` `api_keys` tenant authentication (`401 AUTHENTICATION_REQUIRED` / `403 TENANT_MISMATCH`), `max_body_bytes` cap (`413 PAYLOAD_TOO_LARGE`), `AGENT_SDK_MODE` (`enforcing` | `shadow` | `disabled`), and recursive `redact_sensitive_data` masking (`security.py`)
- [x] Ship zero-build WCAG 2.1 AA Governance Console (`GET /mcp/console`, `GET /mcp/records`, `GET /mcp/approvals` in `console.py`) with strict `Content-Security-Policy` and hardened HTTP headers
- [x] Add deterministic benchmark gate CLI (`benchmarks/run_benchmarks.py --check`), `90%` coverage CI gate, `.github/CODEOWNERS`, and `.github/dependabot.yml`
- [x] Publish non-root multi-stage `Dockerfile` (`python:3.12-slim`, UID `10001`), `.dockerignore`, `.env.example`, `SECURITY.md`, 10-threat STRIDE `docs/THREAT_MODEL.md`, `docs/API_REFERENCE.md`, `docs/OPERATIONS_RUNBOOK.md`, and `ADR-003`

## Wave 3: v0.3.0 Pluggable Storage, Redacted Diffs & Rollback Previews, Rate Limiting, OpenMetrics & TypeScript Fetch Gateway
- [x] Extract `@runtime_checkable class IdempotencyStore(Protocol)` (14-method contract) and ship bounded-FIFO `InMemoryIdempotencyStore` (`max_records=5000`, `max_approvals=5000`) (`store.py`)
- [x] Add redacted field-level `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` payload diffs (`compute_payload_diff` + `retry_example` redaction) and non-destructive `RollbackPreview` endpoints (`GET /mcp/rollback/{key}/preview`, `GET /mcp/transactions/{tx_id}/preview-rollback`) (`diff.py`, `sdk.py`)
- [x] Enforce per-tenant token-bucket rate limiting (`TenantRateLimiter`, `429 RATE_LIMIT_EXCEEDED`, `Retry-After`, `X-RateLimit-*`) and expose zero-dependency OpenMetrics (`GET /mcp/metrics`) (`security.py`, `telemetry.py`)
- [x] Upgrade `/mcp/console` confirmation `<dialog>` with live `RollbackPreview` step inspection and WCAG 2.4.3 trigger-focus restoration (`console.py`)
- [x] Ship TypeScript Web Standard Fetch gateway (`registry.createFetchHandler()`) with `GatewayMode` (`AGENT_SDK_MODE`), SHA-256 `crypto.timingSafeEqual` `apiKeys` auth, rate limiting, OpenMetrics, and rollback previews (`typescript/src/index.ts`)
- [x] Publish `ADR-004`, updated `THREAT_MODEL.md` (`T-07`, `T-11`), `SECURITY.md`, `API_REFERENCE.md`, `OPERATIONS_RUNBOOK.md` (Playbooks 4 & 5, Prometheus config), `CHANGELOG.md`, `TODOS.md`, and reproducible `README.md` benchmarks

## Wave 4: v0.4.0 Distributed Stores, Zero-Dependency JWT Federation, Store Health Probes, Action Timeouts & TS Console Parity
- [x] Ship multi-pod `PostgresIdempotencyStore` (PEP-249 `INSERT ... ON CONFLICT` + `DELETE ... RETURNING`) and `RedisIdempotencyStore` (atomic Lua `eval` scripts + `INCR` LIFO `seq`) in `distributed_stores.py` with zero mandatory C/Rust driver dependencies
- [x] Ship zero-dependency `JWTVerifier` (`jwt_auth.py`) and TypeScript `JWTAuthOptions` / `verifyJwtToken` (`typescript/src/jwt.ts`) with strict `"alg"` allowlisting (`"none"` rejected), `kid` rotation maps, `exp`/`nbf`/`iss`/`aud`, `403 MISSING_TENANT_CLAIM`, and `api_keys` coexistence
- [x] Add `IdempotencyStore.ping()`, `GET /mcp/health` (`200` / `503` `MCPHealthResponse`), `Dockerfile` `/mcp/health` `HEALTHCHECK`, and `action_timeout_seconds` / `actionTimeoutMs` (`504 ACTION_TIMEOUT` with lease abort and dry-run approval restore)
- [x] Refactor `errors.py` to remove the final `C901` complexity exemption (`CC <= 5` universal) and mount `GET /mcp/console`, `GET /mcp/records`, and `GET /mcp/approvals` on TypeScript `createFetchHandler()`
- [x] Publish `ADR-005`, updated `THREAT_MODEL.md` (`T-12`, `T-13`), `SECURITY.md`, `API_REFERENCE.md`, `OPERATIONS_RUNBOOK.md` (Kubernetes probes, PostgreSQL/Redis multi-pod guidance, Playbook 6), `.env.example`, `CHANGELOG.md`, `TODOS.md`, and `TASKS.md`

## Wave 4.5: Control Plane (`control-plane/`, `agent-sdk-egress/1`)
- [x] Land the ingestion spine — `POST /v1/ingest/events` with `event_uuid` dedupe, forward-only PENDING→terminal transitions, copy-once org keys, `operator_audit` (`T11b.1`, `ADR-010`)
- [x] Land pull-topology federation — `pull_clusters` + AES-256-GCM `pull_credentials`, forward-only `since_seq` sync, suspend/resume kill switch (`T11b.2`, `ADR-011`)
- [x] Land control-actuate — pull-gated per-cluster grants with action allowlists over the SDK `/mcp` reversibility surface; every invoke audited (`T11b.3`, `ADR-012`)
- [x] Land operator sessions & RBAC — server-side `ans_session` cookie auth (idle 12h / absolute 7d, hashed at rest), single-use bootstrap→Owner, copy-once minted secrets with forced rotation, owner/operator/auditor role gates, login lockout, session revocation on privilege change, idle/absolute/sliding-window expiry tests (`T11b.4`, `ADR-013`)
- [x] Land the plane console shell — zero-build `GET /console` (strict CSP, session-authed JSON client): login/session-expired/lockout views, forced-rotation gate, fleet grid + org rollup, records drill with `since_seq` paging, org-keys mint/list, pull-topology view with suspend/resume, `GET /v1/audit` + audit view, `GET /v1/actuate/actions` + actuate grant/invoke view, owner-only operator management view, `GET /v1/quarantine` + quarantine view, role-aware surfaces (`T11b.5`, `ADR-014`); store-probing `/v1/health` + control-plane CI gate
- [x] Ship the self-host plane image — `control-plane/Dockerfile` (repo-root context, SDK+plane wheels, non-root UID 10001, `/data` volume, `/v1/health` check, `psycopg` for `PLANE_DSN`) + `docker-compose.yml` (plane+Postgres, health-gated) (`T11b.5`)

## Wave 5: External Design-Partner Validation
- [x] Run first external design-partner or open-source release — `v0.4.0` GitHub Release published via tag-triggered publish.yml (SDK + control-plane wheels/sdists); PyPI gated on `PUBLISH_TO_PYPI` + trusted-publisher setup

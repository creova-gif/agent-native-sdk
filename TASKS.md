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

## Wave 3: Launch & Design Partner Validation
- [x] Publish clean `README.md` with architecture diagram and reproducible benchmark numbers
- [ ] Run first external design-partner or open-source release

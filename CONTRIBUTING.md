# Contributing to AgentNativeSDK

This guide covers local setup, engineering rules, verification commands, and pull request requirements for `agent-native-sdk` (Python 3.12+) and `@agent-native-sdk/typescript` (Node 22+).

## Prerequisites

- **Python:** `3.12` or newer
- **Package manager:** [`uv`](https://docs.astral.sh/uv/) (recommended) or `pip`
- **Node.js:** `22` or newer (`node --experimental-strip-types` runs the TypeScript suite directly)

## Local Setup

Install the Python package with development dependencies and verify the TypeScript workspace:

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
cd typescript && npm test
```

If you use standard `pip` instead of `uv`:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

For local environment variables, copy [.env.example](.env.example) to `.env` (never commit `.env` files).

## Engineering Standards

All changes must satisfy the shared standards in [AGENTS.md](AGENTS.md):

1. **Architecture Decision Records:** Record every non-trivial protocol, storage, security, or UI choice in `docs/adr/` using [docs/adr/000-template.md](docs/adr/000-template.md). Review [ADR-001](docs/adr/001-dry-run-and-self-correcting-errors.md), [ADR-002](docs/adr/002-multi-tenant-governance-and-mcp-rpc.md), and [ADR-003](docs/adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md) before modifying middleware gate ordering, authentication, console CSP, or idempotency semantics.
2. **Cyclomatic Complexity & Static Analysis:**
   - Every function in `src/agent_native_sdk/sdk.py`, `store.py`, `telemetry.py`, `rpc.py`, `openapi.py`, `security.py`, and `console.py` must stay at or below McCabe complexity `5` (`Ruff C90`).
   - Run `mypy --strict src tests benchmarks` and `ruff check src tests python examples benchmarks` with zero warnings or errors.
   - Use Pydantic v2 models (`ConfigDict`, `model_validate`, `model_dump`, `TypeAdapter`).
   - Never write bare `except Exception: pass`. Every rescued error must map to a typed `AgentErrorResponse`, `RollbackResult(status="partial_failure")`, or JSON-RPC error object.
3. **Multi-Tenant & Zero-Trust Safety:** Scope all idempotency records, request fingerprints, dry-run approvals, diagnostics counters, console inspection routes (`/mcp/records`, `/mcp/approvals`), and rollback calls by `org_id`. Preserve constant-time `hmac.compare_digest` key checks, `max_body_bytes` caps, and `redact_sensitive_data` masking in accordance with [SECURITY.md](SECURITY.md) and [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).
4. **Deterministic Tests, Coverage & Benchmarks:** Every pull request must include deterministic unit or integration tests in `tests/` or `typescript/test/` maintaining `>= 90%` line coverage on `agent_native_sdk`. Never claim latency, token, or retry improvements without running `benchmarks/run_benchmarks.py --check` and updating [docs/API_REFERENCE.md](docs/API_REFERENCE.md) or [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md) when public contracts change.
5. **Security Hygiene:** Never commit `.env` files, credentials, API keys, SQLite `.db` artifacts, or PII/PHI test fixtures. Report security vulnerabilities privately per [SECURITY.md](SECURITY.md).

## Verification Commands

Run the exact CI verification suite locally before opening a pull request:

```bash
# 1. Lint and McCabe complexity gate (CC <= 5 on core SDK modules)
uv run --python 3.12 ruff check src tests python examples benchmarks

# 2. Strict static type checking
uv run --python 3.12 mypy --strict src tests benchmarks

# 3. Python test suite with >= 90% coverage gate
uv run --python 3.12 pytest -v --cov=agent_native_sdk --cov-report=term-missing --cov-fail-under=90

# 4. Python shim import check
PYTHONPATH=python uv run --python 3.12 python -c "import agent_native_sdk; assert agent_native_sdk.healthcheck() == 'ok'"

# 5. Deterministic 10-task CRM benchmark check
PYTHONPATH=src:. uv run --python 3.12 python -m benchmarks.run_benchmarks --check

# 6. TypeScript registry parity suite
cd typescript && npm test
```

## Pull Request Workflow

- **Title format:** `type(scope): subject` (for example, `feat(security): enforce constant-time api_keys binding` or `fix(store): fence expired IN_FLIGHT leases with uuid4 tokens`).
- **Ready for review:** Open pull requests ready for review rather than draft when verification passes.
- **Body structure:** Keep PR descriptions under 40 lines using the headings in [.github/pull_request_template.md](.github/pull_request_template.md): `Why`, `What changed`, `Scope`, `Tradeoffs`, `Blast Radius`, and `Verification`.

### PR Checklist

- [ ] `ruff check src tests python examples benchmarks` passes (`CC <= 5` enforced).
- [ ] `mypy --strict src tests benchmarks` passes with zero errors.
- [ ] `pytest -v --cov=agent_native_sdk --cov-report=term-missing --cov-fail-under=90` passes.
- [ ] `PYTHONPATH=src:. python -m benchmarks.run_benchmarks --check` and `cd typescript && npm test` pass deterministically.
- [ ] `src/agent_native_sdk/__init__.py` and `python/agent_native_sdk/__init__.py` exports remain in sync.
- [ ] Public API, header, or operational changes are documented in `docs/API_REFERENCE.md` and `docs/OPERATIONS_RUNBOOK.md`.
- [ ] Non-trivial design changes include an ADR in `docs/adr/`.
- [ ] No secrets, `.env` files, or SQLite database files are tracked.

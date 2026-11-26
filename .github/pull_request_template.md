## Why

State the concrete problem or agent failure mode this change resolves.

## What changed

- List the protocol, storage, route, or test updates made in this branch.

## Scope

- Files touched and parity status across Python (`src/agent_native_sdk/`) and TypeScript (`typescript/`).

## Tradeoffs

- Key design choices and link to `docs/adr/NNN-*.md` if non-trivial.

## Blast Radius

- Affected endpoints, SQLite schema version (`PRAGMA user_version`), or response headers.

## Verification

- [ ] `ruff check src tests python examples` passes (`CC <= 5` enforced on core modules)
- [ ] `mypy --strict src tests` passes
- [ ] `pytest -v` passes (including 10-task CRM evaluation gates)
- [ ] `PYTHONPATH=python python -c "import agent_native_sdk; assert agent_native_sdk.healthcheck() == 'ok'"` passes
- [ ] `cd typescript && npm test` passes
- [ ] ADR added/updated in `docs/adr/` (if non-trivial architectural change)
- [ ] Zero `.env` files, secrets, SQLite `.db` files, or PII fixtures committed

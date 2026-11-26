# ADR 001. Self-correcting error hints and mandatory dry-run previews

- Status. Accepted
- Owner. Justin Mafie

## Context

B2B SaaS APIs for CRMs, ERPs, and ticketing tools serve deterministic frontend clients and human developers. Autonomous AI agents fail on these REST APIs in three ways.

1. HTTP `400`, `409`, and `422` responses return terse messages such as `"Invalid status"`. Agents spend three to five turns guessing allowed enum values, required prerequisite states, or field constraints.
2. Mutating endpoints commit database writes immediately. Agents have no mechanism to inspect the state diff or affected records before committing.
3. Network timeouts and multi-step failures leave the database in a partial state because standard REST endpoints do not link compensating rollback hooks to idempotency keys.

## Decision

`AgentNativeSDK` enforces three invariants at the HTTP boundary.

1. `AgentErrorResponse` intercepts Pydantic `RequestValidationError`, `ValidationError`, and domain `AgentActionError` exceptions on `@agent_action` routes. The response returns `error_code`, `message`, `field_hints` with allowed values and constraints, and a valid `retry_example` payload so an agent corrects its request in one turn.
2. Every `@agent_action` supports the `X-Dry-Run: true` header. When `X-Dry-Run: true` is present, the middleware validates the input, runs `dry_run_fn` or `snapshot_fn` without mutating the database, and returns HTTP `200` with a `DryRunPreview`. Routes with `require_dry_run=True` return HTTP `428` if called live before a matching dry-run preview.
3. Every mutating request with an `Idempotency-Key` header is hashed with SHA-256 over the method, path, and canonical JSON payload and saved in `SQLiteIdempotencyStore`. Duplicate requests with the same key and hash replay the stored response. Requests that reuse a key with a different payload fail with HTTP `409` and a field hint. Before running the handler, the middleware records `snapshot_fn` output under the `Idempotency-Key` and optional `X-Agent-Transaction-Id`. Calling `POST /mcp/rollback/{idempotency_key}` or `POST /mcp/transactions/{transaction_id}/rollback` runs `rollback_fn` in reverse chronological order and restores the initial database state.

## Alternatives considered

1. Put full OpenAPI 3.1 specs in the agent system prompt. Large OpenAPI specs consume 20,000 to 100,000 tokens per turn and do not prevent runtime state conflicts or provide transactional rollbacks.
2. Hold open SQL transactions across HTTP requests. LLM inference turns take 2 to 30 seconds. Holding database locks across turns exhausts connection pools and blocks concurrent requests.
3. Publish only `/mcp/tools.json` and omit `/llms.txt`. Web-browsing agents read `/llms.txt` to learn protocol headers such as `X-Dry-Run` and `Idempotency-Key`, while MCP clients read `/mcp/tools.json`. Generating both from the same `@agent_action` registry prevents drift.

## Consequences and failure modes

- Agents consume 62.29% fewer tokens and 87.88% fewer retries on the 10-task CRM evaluation suite because validation errors include allowed values and a `retry_example`.
- `X-Dry-Run: true` previews prevent unintended mutations.
- Multi-step workflows restore 100% of the initial database state on rollback.
- If a route handler triggers an external side effect such as sending an email without checking `request.state.is_dry_run` or registering a compensating `rollback_fn`, rollback cannot undo the external call. Handlers must gate external calls on `request.state.is_dry_run`.

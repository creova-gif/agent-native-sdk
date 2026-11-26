# ADR-004: Pluggable IdempotencyStore Protocol, Redacted 409 Diffs, Per-Tenant Rate Limiting & TypeScript Fetch Gateway
- **Status:** Accepted
- **Owner:** Justin Mafie

## Context
`AgentNativeSDK` v0.2.0 established multi-tenant SQLite WAL idempotency fencing (`lease_token`), single-use `X-Dry-Run` approvals, zero-trust `api_keys` verification, Streamable HTTP MCP JSON-RPC 2.0 (`POST /mcp/rpc`), and an embedded Governance Console (`GET /mcp/console`). As platform teams prepare v0.3.0 for stateless edge runtimes, co-hosted multi-tenant SaaS clusters, and TypeScript full-stack servers, four architectural gaps surfaced:

1. **Storage Coupling:** `AgentNativeSDK.__init__` typed `store` directly against `SQLiteIdempotencyStore`. Multi-pod PostgreSQL or Redis adapters had no structural `Protocol` contract to implement, and serverless/edge workers without writable POSIX volumes lacked a bounded in-memory store with `lease_token` fencing.
2. **409 Secret Probing & Blind Rollbacks:** On `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`, agents lacked field-level delta hints explaining which input key diverged from the original call, while returning unredacted prior inputs inside `retry_example` risked exposing sensitive fields to a caller probing an existing `Idempotency-Key`. Operators and agents also needed a read-only way to inspect the LIFO sequence and reversibility of a transaction before executing a live rollback.
3. **Noisy-Neighbor Agent Loops & Metrics Scraping:** A stuck autonomous agent retrying in a tight loop under one `org_id` could saturate worker CPU and downstream rate quotas for co-hosted tenants, and Prometheus/OpenMetrics scrapers needed a standard text exposition endpoint alongside JSON `/mcp/diagnostics`.
4. **TypeScript HTTP & MCP Wire Gap:** `@agent-native-sdk/typescript` v0.2.0 enforced the full governance state machine in memory (`AgentNativeTSRegistry.execute()`), but TypeScript teams on Next.js App Router, Hono, Bun, Deno, and Cloudflare Workers still had to hand-wire HTTP routing, `POST /mcp/rpc` JSON-RPC 2.0 dispatch, `apiKeys` header checks, and `AGENT_SDK_MODE` handling.

## Decision
1. **`@runtime_checkable class IdempotencyStore(Protocol)` & `InMemoryIdempotencyStore`:**
   - Extract a 14-method `@runtime_checkable` `IdempotencyStore` `Protocol` (`get_record`, `list_records`, `reserve_execution`, `commit_execution`, `abort_execution`, `record_dry_run_approval`, `list_dry_run_approvals`, `has_valid_dry_run_approval`, `claim_dry_run_approval`, `consume_dry_run_approval`, `mark_rolled_back`, `get_transaction_records`, `get_all_active_records`, `close`) accepted by `AgentNativeSDK(store=...)`.
   - Ship `InMemoryIdempotencyStore` (`max_records=5000`, `max_approvals=5000`) implementing the exact `lease_token` fencing, monotonic `seq` LIFO ordering, TTL expiration, and renewal-safe FIFO eviction contract without filesystem dependencies.

2. **Redacted Field-Level `409` Diffs & Non-Destructive `RollbackPreview` (`diff.py`):**
   - Compute `{added, removed, changed, changed_fields}` via `compute_payload_diff` when `Idempotency-Key` reuse collides with a different canonical request payload, attaching the redacted delta to `field_hints[0].constraints["diff"]` and redacting `retry_example` via `redact_sensitive_data` on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`.
   - Expose read-only `sdk.preview_rollback()`, `sdk.preview_transaction_rollback()`, `GET /mcp/rollback/{idempotency_key}/preview`, and `GET /mcp/transactions/{transaction_id}/preview-rollback` returning `RollbackPreview` (`steps`, `reversible_steps`, `irreversible_actions`, and redacted `pre_state_snapshot`), and render this preview inside the `/mcp/console` confirmation `<dialog>` with WCAG 2.4.3 trigger-focus restoration.

3. **Per-Tenant Token-Bucket Rate Limiting (`TenantRateLimiter`) & OpenMetrics (`GET /mcp/metrics`):**
   - Enforce optional per-tenant token-bucket limits (`rate_limit_rps`, `rate_limit_burst`, bounded FIFO `max_orgs=2000`) before route mutation locks, returning HTTP `429 RATE_LIMIT_EXCEEDED` with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining` headers.
   - Expose `GET /mcp/metrics` (`text/plain; version=0.0.4; charset=utf-8`) rendering zero-dependency Prometheus counters (`agent_sdk_requests_total`, `agent_sdk_dry_runs_total`, `agent_sdk_idempotent_replays_total`, `agent_sdk_validation_errors_total`, `agent_sdk_self_healed_total`, `agent_sdk_rate_limited_total`, `agent_sdk_rollbacks_total`).

4. **TypeScript Web Standard Fetch Gateway (`registry.createFetchHandler()`):**
   - Add `createFetchHandler(): (request: Request) => Promise<Response>` to `AgentNativeTSRegistry` in `@agent-native-sdk/typescript`, serving `/llms.txt`, `/mcp/tools.json`, `POST /mcp/rpc` (MCP `2025-03-26` JSON-RPC 2.0), `/mcp/diagnostics`, `/mcp/metrics`, rollback and rollback-preview endpoints, and registered action routes.
   - Bring full parity for `GatewayMode` (`enforcing` | `shadow` | `disabled` via `mode` or `AGENT_SDK_MODE`), SHA-256 `crypto.timingSafeEqual` `apiKeys` tenant authentication, per-tenant token-bucket rate limiting (`rateLimitRps`, `rateLimitBurst`), and `maxBodyBytes` (`413 PAYLOAD_TOO_LARGE`).

## Alternatives Considered
- **Abstract Base Class Inheritance Instead of `typing.Protocol`:** Requiring custom PostgreSQL or Redis stores to subclass an ABC adds nominal coupling without benefit; `@runtime_checkable Protocol` enables both static `mypy --strict` verification and `isinstance()` checks at initialization while keeping third-party adapters independent of SQLite internals.
- **Depending on `prometheus-client` & Framework-Specific TypeScript Adapters:** Adding external metrics dependencies or separate Express/Next.js/Hono wrapper packages increases supply-chain surface and maintenance drift. OpenMetrics 0.0.4 text formatting requires ~40 lines of pure code, and Web Standard `Request`/`Response` runs natively across Node 22+, Next.js App Router, Hono, Bun, Deno, and Cloudflare Workers.
- **Returning Unredacted Field Values in `409` Diffs:** Echoing raw stored values on `Idempotency-Key` collisions would allow a caller who guesses or reuses a key within an org to read unmasked secrets (`api_key`, `password`, `token`) from the original payload. Running `redact_sensitive_data` over both `constraints.diff` and `retry_example` preserves self-correction ergonomics while closing secret exfiltration.

## Consequences & Failure Modes
- **Ephemeral Scope of `InMemoryIdempotencyStore`:** Process restarts clear in-memory records and dry-run approvals; stateful single-host production services should continue using `SQLiteIdempotencyStore` on persistent block storage, while multi-pod clusters should implement `IdempotencyStore` over PostgreSQL or Redis.
- **Bounded Rate-Limiter State (`max_orgs=2000`):** If more than `2000` distinct tenant IDs hit a single worker concurrently, the oldest idle bucket is evicted FIFO and refilled at `burst` capacity on next arrival. Configuring `api_keys` prevents unauthenticated callers from churning tenant buckets with spoofed `X-Org-Id` headers.
- **Irreversible Step Visibility in `RollbackPreview`:** Actions registered without a `rollback_fn` (`rollback` handler in TypeScript) appear in `RollbackPreview.irreversible_actions` with `has_rollback_handler=False`, giving operators and agents deterministic visibility before issuing `POST /mcp/transactions/{transaction_id}/rollback`.

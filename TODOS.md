# TODOS

Deferred Phase 3 engineering items tracked after `v0.4.0` (`ADR-005`).

## Hosted Control Plane & Billing

### Next.js 15 Multi-Cluster Hosted Control Plane & Stripe Billing

- **What:** Build the multi-cluster browser Control Plane (`Next.js 15` App Router, `React 19`, `Turbopack`, `Tailwind CSS v4`, `shadcn/ui`, `lucide-react`, `PostHog`, `Sentry`) and Stripe metered/tiered SaaS billing (`$149-$499/mo`) defined in `docs/designs/control-plane-ui-spec.md`.
- **Why:** Single-cluster operators can inspect redacted records, dry-run approvals, store health, and live `RollbackPreview` modals via the embedded `GET /mcp/console` (in both Python and TypeScript), whereas multi-cluster enterprise SaaS teams want centralized visual diffing, organization RBAC key provisioning, cross-environment policy rollouts, and metered billing.
- **Context:** Deferred to Phase 3 (`EXP-1`). Versions `0.2.0` through `0.4.0` ship all gateway data contracts (`GET /mcp/health`, `GET /mcp/diagnostics`, `GET /mcp/metrics`, `GET /mcp/records`, `GET /mcp/approvals`, `GET /mcp/tools.json`, `POST /mcp/rpc`, `GET /mcp/transactions/{tx_id}/preview-rollback`, and `POST /mcp/transactions/{tx_id}/rollback`), `PostgresIdempotencyStore` / `RedisIdempotencyStore`, `JWTVerifier`, and `@agent-native-sdk/typescript` `createFetchHandler()`.
- **Effort:** XL (human: ~2 weeks / AI: ~4 hours)
- **Priority:** P2
- **Depends on:** `docs/designs/control-plane-ui-spec.md`, `GET /mcp/metrics`, `RollbackPreview` endpoints, and `PostgresIdempotencyStore`.

## Async Native Store Wrappers

### Optional `asyncpg` / `redis.asyncio` Store Wrappers

- **What:** Add optional `AsyncPostgresIdempotencyStore` (`asyncpg`) and `AsyncRedisIdempotencyStore` (`redis.asyncio`) adapters alongside the synchronous PEP-249 `PostgresIdempotencyStore` and `redis-py` `RedisIdempotencyStore` shipped in `v0.4.0`.
- **Why:** `PostgresIdempotencyStore` and `RedisIdempotencyStore` cover standard multi-pod Kubernetes and Cloud Run clusters with zero mandatory C/Rust driver dependencies; dedicated `asyncpg` and `redis.asyncio` wrappers remove synchronous socket waits on ultra-high-concurrency single-process event loops.
- **Context:** Shares the identical SQL schema (`BIGSERIAL seq`, `lease_token` fencing, `DELETE ... RETURNING`) and Redis Lua `eval` scripts introduced in `src/agent_native_sdk/distributed_stores.py` (`ADR-005`).
- **Effort:** S (human: ~1 day / AI: ~25 min)
- **Priority:** P3
- **Depends on:** `src/agent_native_sdk/distributed_stores.py` (`ADR-005`).

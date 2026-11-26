# TODOS

Deferred Phase 2 and Phase 3 engineering items tracked after `v0.3.0` (`ADR-004`).

## Storage & Multi-Pod Scale

### `PostgresIdempotencyStore` and `RedisIdempotencyStore` Adapters

- **What:** Implement distributed `PostgresIdempotencyStore` and `RedisIdempotencyStore` backends satisfying the `@runtime_checkable IdempotencyStore` 14-method `Protocol` shipped in `v0.3.0` (`(org_id, idempotency_key)` composite uniqueness, `uuid4` `lease_token` fencing on `IN_FLIGHT` records, single-use TTL dry-run claims, and chunked LIFO `status='COMMITTED'` batch rollbacks).
- **Why:** `SQLiteIdempotencyStore` with `WAL` mode coordinates multi-worker Uvicorn processes on a single host and `InMemoryIdempotencyStore` serves stateless edge workers, whereas horizontally scaled multi-pod Kubernetes, ECS, or Cloud Run deployments require shared network state so concurrent retries and transaction rollbacks observe one source of truth.
- **Context:** `v0.3.0` decoupled `AgentNativeSDK` from SQLite via `IdempotencyStore` in `src/agent_native_sdk/store.py` (`ADR-004`). PostgreSQL should use `INSERT ... ON CONFLICT` with `lease_token` predicates and `DELETE ... RETURNING` for single-use dry-run claims; Redis should encapsulate lease claim and dry-run consumption in atomic Lua scripts.
- **Effort:** M (human: ~2 days / AI: ~45 min)
- **Priority:** P2
- **Depends on:** `v0.3.0` `@runtime_checkable IdempotencyStore` protocol and `StoredIdempotencyRecord` contract in `src/agent_native_sdk/store.py`.

## Hosted Control Plane & Billing

### Next.js 15 Multi-Cluster Hosted Control Plane & Stripe Billing

- **What:** Build the multi-cluster browser Control Plane (`Next.js 15` App Router, `React 19`, `Turbopack`, `Tailwind CSS v4`, `shadcn/ui`, `lucide-react`, `PostHog`, `Sentry`) and Stripe metered/tiered SaaS billing (`$149-$499/mo`) defined in `docs/designs/control-plane-ui-spec.md`.
- **Why:** Single-cluster operators can inspect redacted records, dry-run approvals, and live `RollbackPreview` modals via the embedded `GET /mcp/console`, whereas multi-cluster enterprise SaaS teams want centralized visual diffing, organization RBAC key provisioning, cross-environment policy rollouts, and metered billing.
- **Context:** Deferred to Phase 2/3 (`EXP-1`). Versions `0.2.0` and `0.3.0` ship all gateway data contracts (`GET /mcp/diagnostics`, `GET /mcp/metrics`, `GET /mcp/records`, `GET /mcp/approvals`, `GET /mcp/tools.json`, `POST /mcp/rpc`, `GET /mcp/transactions/{tx_id}/preview-rollback`, and `POST /mcp/transactions/{tx_id}/rollback`) plus `@agent-native-sdk/typescript` `createFetchHandler()`.
- **Effort:** XL (human: ~2 weeks / AI: ~4 hours)
- **Priority:** P2
- **Depends on:** `docs/designs/control-plane-ui-spec.md`, `GET /mcp/metrics`, `RollbackPreview` endpoints, and `PostgresIdempotencyStore`.

## Enterprise Identity & Access Management

### OIDC/JWKS JWT Tenant Claim Verifier

- **What:** Add an optional OIDC/JWKS bearer JWT verifier (`jwks_url`, `issuer`, `audience`, `org_claim="org_id"`) alongside static `api_keys` in `src/agent_native_sdk/security.py` and `@agent-native-sdk/typescript`, caching rotated public keys with bounded TTL refresh.
- **Why:** Static 256-bit `api_keys` verified via constant-time `hmac.compare_digest` / `crypto.timingSafeEqual` cover service-to-service agent credentials cleanly, while enterprise SaaS platforms delegating short-lived OAuth 2.1 / OIDC tokens from Okta, Auth0, Entra ID, or Google Workspace want cryptographic tenant-claim extraction without per-tenant static key synchronization.
- **Context:** Complements existing zero-trust `X-Org-Id` spoofing checks (`403 TENANT_MISMATCH`) by binding the verified JWT `org_claim` directly to `request.state.org_id`.
- **Effort:** M (human: ~1.5 days / AI: ~35 min)
- **Priority:** P2
- **Depends on:** `src/agent_native_sdk/security.py` principal-binding pipeline and `@agent-native-sdk/typescript` `createFetchHandler()` auth middleware.

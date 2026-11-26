# TODOS

Deferred Phase 2 and Phase 3 engineering items tracked from `docs/designs/ceo-and-eng-review-plan.md` (`REM-2`, `REM-3`, and `EXP-1`).

## Storage & Multi-Pod Scale

### Distributed Redis and PostgreSQL IdempotencyStore Adapter

- **What:** Implement async `PostgresIdempotencyStore` and `RedisIdempotencyStore` backends matching the `SQLiteIdempotencyStore` v2 protocol (`(org_id, idempotency_key)` composite uniqueness, `uuid4` `lease_token` fencing on `IN_FLIGHT` records, single-use TTL dry-run claims, and chunked LIFO `status='COMMITTED'` batch rollbacks).
- **Why:** `SQLiteIdempotencyStore` with `WAL` mode coordinates multi-worker Uvicorn processes on a single host, whereas horizontally scaled multi-pod Kubernetes, ECS, or Cloud Run deployments require shared network state so concurrent retries and transaction rollbacks see a single source of truth.
- **Context:** Deferred from `docs/designs/ceo-and-eng-review-plan.md` (`REM-2` and Section 10) for Phase 2 once multi-pod design partners onboard. PostgreSQL implementation should use `INSERT ... ON CONFLICT` with `lease_token` checks and `DELETE ... RETURNING` for single-use dry-run claims; Redis implementation should encapsulate lease claim and dry-run consumption in atomic Lua scripts.
- **Effort:** M (human: ~2 days / AI: ~45 min)
- **Priority:** P2
- **Depends on:** v0.2.0 `SQLiteIdempotencyStore` v2 `lease_token` and `StoredIdempotencyRecord` contract in `src/agent_native_sdk/store.py`.

## Hosted Control Plane & Billing

### Next.js 15 Hosted Control Plane Web Application and Stripe Billing

- **What:** Build the multi-tenant browser Control Plane (`Next.js 15` App Router, `React 19`, `Turbopack`, `Tailwind CSS v4`, `shadcn/ui`, `lucide-react`, `PostHog`, `Sentry`) and Stripe metered/tiered SaaS billing (`$149-$499/mo`) defined in `docs/designs/control-plane-ui-spec.md`.
- **Why:** Single-host operators can inspect state via the embedded `GET /mcp/console` shipped in v0.2.0 (`ADR-003`), whereas multi-cluster enterprise SaaS teams want centralized visual diffing, organization RBAC key management, and metered billing.
- **Context:** Deferred from `docs/designs/ceo-and-eng-review-plan.md` (`EXP-1` and Section 11) to Phase 2/3. Version `0.2.0` ships all required gateway data contracts (`GET /mcp/diagnostics`, `GET /mcp/records`, `GET /mcp/approvals`, `GET /mcp/tools.json`, `POST /mcp/rpc`, and `POST /mcp/transactions/{tx_id}/rollback`) plus the UI specification in `docs/designs/control-plane-ui-spec.md`.
- **Effort:** XL (human: ~2 weeks / AI: ~4 hours)
- **Priority:** P2
- **Depends on:** `docs/designs/control-plane-ui-spec.md`, `GET /mcp/diagnostics` (`src/agent_native_sdk/telemetry.py`), and `PostgresIdempotencyStore`.

## Runtime Governance & TypeScript Transport

### TypeScript AGENT_SDK_MODE Parity

- **What:** Extend `AGENT_SDK_MODE=enforcing|shadow|disabled` mode resolution (shipped in Python `security.py` / `AgentNativeSDK` in v0.2.0) to `AgentNativeTSRegistry` in `@agent-native-sdk/typescript`.
- **Why:** Keeps progressive rollout (`shadow`) and incident bypass (`disabled`) semantics identical across Python and TypeScript runtimes.
- **Context:** Python `AgentNativeSDK` shipped `mode="enforcing" | "shadow" | "disabled"` in v0.2.0 (`ADR-003`); TypeScript registry mode parity will land alongside the TypeScript HTTP/Fetch transport adapter.
- **Effort:** S (human: ~2 hours / AI: ~10 min)
- **Priority:** P2
- **Depends on:** `src/agent_native_sdk/security.py` and `typescript/src/index.ts`.

### Character-Level 409 Payload Diff and Dry-Run Rollback Preview

- **What:** Include field-by-field and character-level payload diffs in `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` `field_hints` (`Delight 4`), and add `GET /mcp/transactions/{transaction_id}/preview-rollback` (`Delight 5`) returning the LIFO sequence of `COMMITTED` actions and `pre_state_snapshot` payloads without invoking `rollback_fn`.
- **Why:** Explicit payload diffs tell an agent immediately which field changed between retries, and dry-run rollback previews let humans and agents verify the exact records affected by a transaction undo before mutating production rows.
- **Context:** Scoped in `docs/designs/ceo-and-eng-review-plan.md` Step 0G (`Delight 4` and `Delight 5`) and deferred to Phase 2 so v0.2.0 focused on tenant isolation, fenced `IN_FLIGHT` leases, `POST /mcp/rpc`, and `GET /mcp/diagnostics`.
- **Effort:** S (human: ~5 hours / AI: ~20 min)
- **Priority:** P3
- **Depends on:** Tenant-scoped `get_transaction_records` (`status='COMMITTED'`) in `src/agent_native_sdk/store.py`.

### TypeScript HTTP, Next.js, and Fetch Transport Adapter

- **What:** Ship an HTTP Web `Request`/`Response` transport adapter in `@agent-native-sdk/typescript` mounting `GET /llms.txt`, `GET /mcp/tools.json`, `POST /mcp/rpc` (JSON-RPC 2.0), `GET /mcp/diagnostics`, and `/mcp/rollback*` routes for Next.js App Router, Hono, and Cloudflare Workers.
- **Why:** `AgentNativeTSRegistry` v0.2.0 implements full state-machine parity in memory (`orgId` isolation, key-sorted SHA-256 fingerprints, single-use `requireDryRun`, bounded FIFO maps, and LIFO rollbacks); adding a Fetch wire adapter gives TypeScript servers the same zero-boilerplate HTTP endpoints as FastAPI `sdk.mount(app)`.
- **Context:** Deferred from `docs/designs/ceo-and-eng-review-plan.md` (`REM-3` / `T4`) to Phase 2 after completing core TypeScript registry parity in `typescript/src/index.ts`.
- **Effort:** M (human: ~1.5 days / AI: ~35 min)
- **Priority:** P2
- **Depends on:** `AgentNativeTSRegistry` v0.2.0 (`typescript/src/index.ts`) and `POST /mcp/rpc` wire specification (`src/agent_native_sdk/rpc.py`).

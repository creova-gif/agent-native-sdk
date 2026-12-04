# DESIGN — AgentNativeSDK

Architecture source of truth for the SDK core. For wire contracts see
`docs/API_REFERENCE.md`; for decisions see `docs/adr/`; for competitive
positioning see `docs/strategy/moat-register.yaml`.

## Layers

```
@agent_action / import_openapi_routes        (decorators.py, openapi.py)
        │  builds ActionSpec registry
        ▼
AgentNativeSDK.mount(app)                    (sdk.py)
        │  middleware pipeline + exception handlers
        │  route registry (_match_action, O(1) static / converter regex)
        ▼
routes/                                      (routes/ package, ADR-006)
  ├─ helpers.py    pipeline helpers: validation, error builders,
  │                replay-header allowlist, rate-limit builders
  └─ endpoints.py  14 governance endpoints (/llms.txt, /mcp/*)
        │  thin bound-method delegations in sdk.py preserve FastAPI
        │  signature resolution (partial() breaks forward-ref globals)
        ▼
Execution engine (sdk.py, private)
  dry-run preview → single-use approval → idempotency reservation
  (lease_token fencing) → downstream dispatch → snapshot → commit
  → LIFO compensating rollback (preview / by-key / by-transaction / all)
        │
        ▼
IdempotencyStore protocol (store.py)
  SQLite (WAL) · InMemory (FIFO-bounded) · Postgres · Redis
  (+ executor-wrapped async adapters planned, D23/T6)
```

## Cross-cutting surfaces

- **AuthN/Z:** `security.py` (API keys, constant-time compare, tenant
  mismatch), `jwt_auth.py` + `jwks.py` (JWT verify, remote JWKS with
  streamed 256KB cap + DNS-rebind-pinned fetch). TS parity in
  `typescript/src/`.
- **Agent-ready errors:** `errors.py` `apply_error_contract` — every 4xx/5xx
  carries `fix`, `hint`, `retryable`, `retry_after_seconds`, evidence-based
  `side_effects`, `trace_id`/`request_id`; rollback `partial_failure` carries
  structured `failed_steps`/`completed_steps`.
- **Reversibility contract:** `ActionSpec.reversibility`
  (`reversible|compensatable|irreversible`), `rollback_confidence`,
  `external_side_effect` — surfaced in dry-run previews, manifests,
  diagnostics `actions_by_reversibility`, console rows.
- **Telemetry:** `telemetry.py` — per-org metrics, traceparent extraction,
  self-heal counters (4xx→2xx same-trace), Prometheus 0.0.4 endpoint,
  bounded FIFO org map.
- **Governance reads:** `console.py` builders + `routes/endpoints.py` —
  records, approvals, diagnostics, metrics; redaction by default.
- **MCP surface:** `rpc.py` JSON-RPC 2.0 (`tools/list`, `tools/call`),
  `generate_mcp_manifest`, `generate_llms_txt`.

## Invariants

1. **Zero added dependencies** for core governance (fastapi + pydantic +
   httpx only); crypto/JWKS extras are optional.
2. **Private transaction core:** `_register_decorated_route`,
   `_match_action`, snapshot/commit/rollback internals stay private to
   `sdk.py`; routes live in `routes/` (ADR-006).
3. **Honest semantics:** `side_effects=unknown` by default, `known_org=false`
   for unseen diagnostics orgs, reversibility coverage reported by class —
   never a flat "100% rollback" claim.
4. **Redaction by default** on every display surface (records, previews,
   diffs, logs, console).
5. **Both runtimes parity:** Python `src/agent_native_sdk` and TS
   `typescript/src` implement the same wire contract; contract tests pin it.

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

## Design system (EXP-A plane — T11a.2)

Canonical system for the control plane (`control-plane/`, D17/D21). The
embedded `/mcp/console` keeps its own zero-build constraints (documented
below) — divergence is intentional, not drift.

### Color tokens (console.py 9-token palette — canonical)

```css
--bg-canvas: #0F172A;      /* app background */
--bg-card: #1E293B;        /* cards, panels */
--bg-elevated: #0B1120;    /* elevated surfaces, modals */
--border-slate: #334155;   /* all borders */
--text-primary: #F8FAFC;
--text-secondary: #CBD5E1;
--accent-sky: #38BDF8;     /* primary accent, links, info */
--accent-emerald: #10B981; /* healthy, committed, success */
--accent-amber: #F59E0B;   /* warning, TTL expiring, degraded */
--accent-rose: #F43F5E;    /* error, irreversible, breaker-open */
```

Semantic mapping for the plane: health badges, reversibility classes
(`reversible` → emerald, `compensatable` → amber, `irreversible` → rose),
buffer states (`saturated`/`breaker-open` → rose, `draining` → sky,
`filling` → secondary text), topology badges (push → sky, pull → emerald).
**Non-color signal is mandatory** on every badge — icon + text, never
color alone (WCAG 2.1 AA, §5.11 of the UI spec).

### Typography (D33 — named fork)

- **Plane:** IBM Plex Sans (UI) + JetBrains Mono (data/records/seq/
  trace_ids), base 13px / line-height 1.45.
- **Embedded console:** `system-ui` stack + `ui-monospace` at 15px —
  **documented zero-build constraint** (single-file HTML, no font
  dependencies). The plane's richer stack is a Next.js affordance; the
  console's system stack is a constraint, not a drift.

### Keyboard map (D34 — plane canonical)

| Shortcut | Plane | Console |
| :--- | :--- | :--- |
| `Cmd+K` | command palette | — |
| `J`/`K` | list navigation | — |
| `Enter` | open/act | `R` (approve) |
| `Cmd+Z` | rollback preview (actuate pull-gated) | `/` (filter) |
| `/` | table filter | — |
| `Esc` | close modal/drawer | — |

Plane `Enter`/`Cmd+Z` actuate variants render disabled-with-tooltip on
push clusters and on pull clusters without `control-actuate`. Console's
`R`/`/` subset is the embedded-console contract — documented divergence.

### Density & targets

- Console: ~15px base, 40px interactive targets.
- Plane: 13px base, **44px touch targets** where interactive (meets the
  standard the console misses; Approvals queue + Billing/Settings get the
  full mobile pass per D35).

### Badge vocabulary

Single badge component with fixed variants: `topology` (push|pull),
`health` (healthy|degraded|offline|stale), `reversibility`
(reversible|compensatable|irreversible), `buffer` (filling|draining|
saturated|breaker-open|recovered), `ttl` (normal|expiring<120s|expired),
`credential` (active|expiring|revoked|suspended), `license`
(active|grace|expired|invalid). Every badge: icon + label + semantic
token; multi-badge allowed on fleet rows per the fixed precedence order
in the UI spec §4.3.

### Copy voice

Operator-facing copy is terse, honest, and never overclaims: report
rollback coverage **by reversibility class**, never a flat "self-healed %"
(invariant 3 applies to UI copy). Typed error states carry a `fix`-style
action, matching the agent-ready error contract's `fix`/`hint` voice —
"Expired — this approval's TTL lapsed. Request a new dry-run."

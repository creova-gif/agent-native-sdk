# AgentNativeSDK — CEO Review Working Plan

- **Project:** `agent-native-sdk`
- **Branch:** `main` (base branch: `main`)
- **Review Depth:** Implementation-ready
- **Selected Mode:** `SCOPE EXPANSION` (selected in `D2`, handoff completed)

## Decision Ledger

| ID and owner | Contract and evidence | Current | Proposed | Status | Exact approval and scope |
|---|---|---|---|---|---|
| `PREREQ-OFFICE-HOURS` (Justin Mafie) | Use `PROJECT_SPEC.md:1-27` and `docs/adr/001-dry-run-and-self-correcting-errors.md:1-33` as baseline design spec instead of running `/office-hours` | Skip `/office-hours` and proceed with standard review | A) Run `/office-hours` now; B) Skip — proceed with standard review | approved | D1 answer `B) Skip — proceed with standard review`: use `PROJECT_SPEC.md` and `ADR-001` as design source of truth |
| `REM-1` (Sec 1, 3, 9 — Security & Tenant Isolation) | Enforce `org_id` tenant scoping (`docs/THREAT_MODEL.md:2-4`) across `SQLiteIdempotencyStore` (`isolation_level=None`, v2 table-rebuild migration `UNIQUE(org_id, idempotency_key)`), `compute_request_fingerprint`, `agent_dry_run_approvals`, manifests, and all `/mcp/rollback*` routes (`X-Org-Id` missing/blank -> `'default'`), reject `rolled_back=1` key reuse with `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK`, and gate `POST /mcp/rollback-all` (`403 GLOBAL_ROLLBACK_DISABLED` when `enable_global_rollback=False`) | Tenant-scoped v2 store + table-rebuild migration, `409` on rolled-back reuse, `403` global rollback gate (`T1`) | A) Add `org_id` scoping + `enable_global_rollback=False` gate + reject rolled-back key reuse (recommended); B) Keep single-tenant unscoped store; C) Defer to Phase 2 | approved | D3 answer `A)`: scope store, fingerprints, dry-run approvals, and rollback endpoints by `org_id`, reject rolled-back key reuse with `409`, and gate `/mcp/rollback-all` |
| `REM-2` (Sec 2, 4, 7 — Concurrency, Persistence & Rescue) | Middleware runs `X-Dry-Run` preview -> live `Idempotency-Key` check -> live `require_dry_run` (`428`) -> `IN_FLIGHT` lock -> atomic dry-run consumption on *every* live mutating `2xx` (including keyless calls); `store.clear()` wipes both tables; filter rollbacks on `status='COMMITTED'`; rescue `Exception` in dry-run, `snapshot_fn`, `call_next`, and all 3 rollback methods (`rollback`, `rollback_transaction`, `rollback_all` -> HTTP `500 partial_failure`) | Live idempotency-before-gate ordering, keyless dry-run consumption, `IN_FLIGHT` lease + WAL, `status='COMMITTED'` rollback guard, and full error rescue (`T2`) | A) Persist dry-run approvals with TTL + add in-flight lock/WAL + rescue `snapshot_fn`/`rollback_fn` errors (recommended); B) Rescue errors only; C) Defer to Phase 2 | approved | D4 answer `A)`: persist dry-run approvals w/ TTL, add per-key lock + SQLite `IN_FLIGHT`/WAL, and rescue `snapshot_fn`/`rollback_fn` errors |
| `REM-3` (Sec 5, 6, 7 — Code Quality, ASGI & Core TS Parity) | Enforce `CC <= 5` across `store.py`, `sdk.py`, `telemetry.py`, `rpc.py`, and `openapi.py` via Ruff `C90`, enforce `path_params` precedence (`THREAT-6`), reject non-dict/non-UTF8 JSON (`400`), preserve `response.background` & multi-value `response.raw_headers` via `starlette.responses.Response`, resolve nested hints, allowlist SQL identifiers, add Node 22 + strict mypy to CI, and achieve Core TS Registry Parity (`orgId`, keyless dry-run consumption, `404`/`409`/`428`, SHA-256, FIFO `Map`s) | Decomposed `store.py`/`sdk.py` (`CC<=5`), Starlette `Response` fidelity + Node 22 CI (`T3`), and Core TS Registry Parity (`T4`) | A) Apply full Python + TypeScript edge-case fixes and middleware decomposition (recommended); B) Fix Python edge cases only; C) Do nothing | approved | D5 answer `A)`: apply full Python + TypeScript edge-case fixes and middleware decomposition |
| `EXP-1` (Step 0G, Sec 8, 10, 11 — 10-Star Scope Expansion) | Add `telemetry.py` structured JSON logs (`traceparent`/`trace_id`, bounded FIFO maps, exact counter predicates, `4xx -> 2xx` `self_healed_count`, response headers on all `2xx`/`4xx`/`5xx`, `GET /mcp/diagnostics`) (`T5`), `rpc.py` `POST /mcp/rpc` JSON-RPC 2.0 via `httpx.ASGITransport` with `ActionSpec.query_params` & URL-encoded path params (`T6`), `openapi.py` `import_openapi_routes` (`T7`), and `docs/designs/control-plane-ui-spec.md`, `ADR-002`, & `TODOS.md` (`T8`) | Included in accepted scope (`T5..T8` implementation tasks) | A) Add to this plan's scope (recommended); B) Defer to `TODOS.md`; C) Skip | approved | D6 answer `A)`: add `/mcp/diagnostics`, `POST /mcp/rpc`, OpenAPI auto-importer, Control Plane UI design spec, `ADR-002`, and `TODOS.md` (`T5..T8`) |

`Approval readiness: PASS` (Checked rows: `PREREQ-OFFICE-HOURS` [`D1`], `REM-1` [`D3`], `REM-2` [`D4`], `REM-3` [`D5`], `EXP-1` [`D6`])

## Step 0: System Audit & Scope Challenge

### Pre-Review System Audit
- **Platform & Base Branch:** Local git workspace (`main`, fallback base branch: `main`).
- **Repo Ownership Flag (`REPO_MODE: unknown`):** Prior learning `subrepo-without-git-init-resolves-parent-toplevel` (confidence 9/10, 2026-11-24) noted: `/Users/justinmafie/Documents/antigravity/agent-native-sdk` inherits parent `/Users/justinmafie/Documents/.git`; standalone `git init` is managed externally by the workspace operator.
- **Taste Calibration:**
  - *Good references:* `src/agent_native_sdk/sdk.py:77-325` (single ASGI boundary), `src/agent_native_sdk/errors.py:79-174` (deterministic Pydantic-to-hint synthesis), `src/agent_native_sdk/store.py:42-254` (LIFO sequence ordering).
  - *Anti-patterns flagged:* `src/agent_native_sdk/sdk.py:72` (unbounded in-memory `_dry_run_approvals`), `src/agent_native_sdk/store.py:55-70` (missing `org_id` column required by `docs/THREAT_MODEL.md:2-4`).

### 0A. Premise Challenge
- **Real Problem:** B2B SaaS engineering teams need enterprise AI agents to execute multi-step workflows reliably across their APIs without failing on opaque 400/422 errors, committing unpreviewed destructive mutations, or leaving corrupted partial state when step $k$ fails.
- **Target Outcome:** Drop-in `@agent_action` SDK achieving `>= 95%` task completion (measured: `100.0%` vs `70.0%` raw REST baseline), `>= 50%` fewer tokens/retries (measured: `-62.29%` tokens, `-87.88%` retries), and `100%` exact state restoration on rollback.
- **Do-Nothing Cost:** Enterprise buyers block AI agent rollouts due to destructive side-effect risk, or SaaS teams spend weeks hand-rolling custom MCP servers and undo logic.

### 0B. Existing Code Leverage & Reality Check

| Premise | Claim | File:Line Receipt | Verdict |
|---|---|---|---|
| `P1` | `PROJECT_SPEC.md` requires Python 3.12 FastAPI/Pydantic v2, TypeScript, `/llms.txt`, `/mcp/tools.json`, `X-Dry-Run`, `Idempotency-Key`, and 10-task CRM eval | `PROJECT_SPEC.md:14-27` | verified |
| `P2` | `@agent_action` and `AgentNativeSDK` generate `/llms.txt` and `/mcp/tools.json` and enforce `X-Dry-Run` + `Idempotency-Key` | `src/agent_native_sdk/sdk.py:77-325` | verified |
| `P3` | 10-task Demo CRM benchmark completes 10/10 tasks (`100.0%`), cuts tokens by `62.29%`, cuts retries by `87.88%`, and restores `100%` DB state | `src/agent_native_sdk/eval_harness.py:45-305` | verified |
| `P4` | `THREAT_MODEL.md` mandates `org_id` tenant scoping across gateway and storage boundaries | `docs/THREAT_MODEL.md:2-4` | verified |

Premise count: `unverified=0`

REALITY: premise-table pass All 4 core premises verified with file:line receipts (unverified=0) antigravity/agent-native-sdk/PROJECT_SPEC.md:14-27
REALITY: already-done pass Wave 1 and Wave 2 core SDK and 10-task CRM eval are implemented in working tree antigravity/agent-native-sdk/src/agent_native_sdk/sdk.py:51-632
REALITY: surface-check pass Verified /llms.txt, /mcp/tools.json, /mcp/rollback/{idempotency_key}, /mcp/transactions/{transaction_id}/rollback, and /mcp/rollback-all routes antigravity/agent-native-sdk/src/agent_native_sdk/sdk.py:296-328
REALITY: binding-decisions pass Checked gstack-decision-search and ADR-001; open-core MIT SDK + hosted analytics/RBAC model honored antigravity/agent-native-sdk/docs/adr/001-dry-run-and-self-correcting-errors.md:1-33
REALITY: numbers pass Re-derived 10-task benchmark across 7 runs: 32.58ms median [measured: eval_harness.py], 3800 vs 10076 tokens (-62.29%) [measured: eval_harness.py], 4 vs 33 retries (-87.88%) [measured: eval_harness.py] antigravity/agent-native-sdk/src/agent_native_sdk/eval_harness.py:45-318
REALITY: deferred-asks pass Wave 3 external design-partner release tracked in TASKS.md antigravity/agent-native-sdk/TASKS.md:14-16
REALITY: pr-count pass Single-wave cohesive SDK + Demo CRM implementation (pr_count=1) antigravity/agent-native-sdk/pyproject.toml:1-43
REALITY: prior-art pass Evaluated OpenAPI-in-prompt, cross-turn SQL locks, and passive fastapi-mcp translation vs active @agent_action governance + 8 Control Plane UI references antigravity/agent-native-sdk/docs/adr/001-dry-run-and-self-correcting-errors.md:22-27
REALITY: transaction-semantics pass SQLite isolation_level=None with WAL, BEGIN IMMEDIATE IN_FLIGHT lease, single-tx COMMITTED + dry-run delete, and prefix-committing mark_rolled_back_batch verified antigravity/agent-native-sdk/src/agent_native_sdk/store.py:51-85
REALITY: contract-assumptions pass Verified against FastAPI 0.165.0, Starlette 1.10.0, Pydantic 2.14.4, httpx 0.28.1, and Node 22 --experimental-strip-types antigravity/agent-native-sdk/pyproject.toml:11-23
REALITY: units pass Explicit unit suffixes across boundaries: dry_run_ttl_seconds=900.0 & in_flight_ttl_seconds=60.0 (s), SQLite busy_timeout (ms), latency_ms (ms), TS dryRunTtlMs=900_000 (ms) antigravity/agent-native-sdk/src/agent_native_sdk/store.py:176-234
REALITY: perf-table pass Measured 32.58ms p50 / 36.96ms prior median on 10-task CRM eval (N=7, Darwin arm64, Python 3.12, reproduced on main) and 0.67ms/call ASGITransport loopback (N=50) antigravity/agent-native-sdk/src/agent_native_sdk/eval_harness.py:45-318
REALITY: dependency-fallback pass Zero external runtime services or OTel/npm deps: stdlib sqlite3 WAL + W3C traceparent parser + node:crypto; T1 adds PEP 735 [dependency-groups] dev antigravity/agent-native-sdk/pyproject.toml:12-24
REALITY: obligation-tiers pass Tasks stratified into P1 blocking safety/security/CI parity (T1..T4), P2 accepted 10-star gateway expansion (T5..T8), and Phase 2/3 TODOS.md deferrals antigravity/agent-native-sdk/TASKS.md:3-16

### 0C. Dream State Mapping
```
  CURRENT STATE                        THIS PLAN (WAVE 1-2 + EXPANSION)             12-MONTH IDEAL
  Raw FastAPI/TS SaaS apps             Multi-tenant @agent_action + OpenAPI         Universal Agent-First SaaS Gateway:
  with opaque 400/422s,         --->   SDK w/ /llms.txt, /mcp/rpc, X-Dry-Run, --->  Multi-pod Redis/Postgres, live Next.js
  no dry-run preview, and              /mcp/diagnostics, LIFO rollbacks, and        + Turbopack Hosted Control Plane
  no transactional undo                Control Plane UI architecture spec           ($149-$499/mo) & SaaS billing
```

### 0F & 0G. Scope Expansion Framing (10x Check, Platonic Ideal, Delight Scan)
1. **10x Check:** Transform AgentNativeSDK from an in-process decorator into a multi-tenant, observable Agent Governance Gateway with `GET /mcp/diagnostics`, `POST /mcp/rpc`, `sdk.import_openapi_routes()`, atomic SQLite `IN_FLIGHT` concurrency locks, persistent dry-run approvals, and a complete Next.js 15 + Turbopack Control Plane design specification.
2. **Platonic Ideal:** Zero-boilerplate onboarding (`@agent_action` or `sdk.import_openapi_routes()`) paired with structured self-healing telemetry and a Linear/Conductor-grade Control Plane architecture.
3. **5 Adjacent 30-Minute Delight Improvements (Explicit Dispositions):**
   - **Delight 1 (`ACCEPTED` in `EXP-1` / `T5`):** Set `X-Agent-Action: <spec.name>`, `X-Dry-Run-Executed: "true"` (whenever `is_dry_run` is truthy; `"false"` on all live calls), and echo `X-Agent-Transaction-Id` (when supplied) across all matched `2xx`/`4xx`/`5xx` action responses (rescuing unhandled `call_next` exceptions into `500 INTERNAL_ACTION_ERROR` `AgentErrorResponse`).
   - **Delight 2 (`ACCEPTED` in `EXP-1` / `T5`):** `GET /mcp/diagnostics` endpoint returning tenant-scoped `MCPDiagnosticsResponse` (`total_requests`: all matched action calls; `dry_runs`: all matched `is_dry_run` calls; `idempotent_replays`: `200` cached replays; `validation_errors`: `400 INVALID_JSON_BODY` + `422 SCHEMA_VALIDATION_FAILED`; `self_healed_count`: `4xx -> 2xx` recoveries; `rollbacks`: `len(rolled_back_actions)` across rollback calls).
   - **Delight 3 (`ACCEPTED` in `EXP-1` / `T5`):** `4xx -> 2xx` self-healed correlation counter in `telemetry.py`: when any `4xx` `AgentErrorResponse` is followed by a `2xx` response on the same `(org_id, transaction_id, action_name)` (with `(org_id, "", action_name)` fallback when `transaction_id` is absent), increment `self_healed_count` once and clear the pending marker.
   - **Delight 4 (`DEFERRED` to `TODOS.md`):** Character-level payload diff on `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH`.
   - **Delight 5 (`DEFERRED` to `TODOS.md`):** `GET /mcp/transactions/{tx_id}/preview-rollback` dry-run rollback endpoint.

### 0I. Temporal Interrogation
```
  HOUR 1 (foundations):     [dependency-groups] dev + SQLite isolation_level=None v2 schema/table-rebuild migration (T1, T2)
  HOUR 2-3 (core logic):    Dry-run preview -> live Idempotency-Key -> live require_dry_run + CC<=5 store/sdk refactor (T2, T3)
  HOUR 4-5 (integration):   Core TS Registry Parity (T4) + telemetry.py (/mcp/diagnostics) + rpc.py (/mcp/rpc) + openapi.py (T5..T7)
  HOUR 6+ (polish/docs):    Control Plane UI spec + ADR-002 + TODOS.md + Node 22 CI workflow + full regression suite (T8)
```
- **Effort Estimate:** Human team: ~7 days (~55h) | CC + gstack: ~2.5 hours.

---

## Review Sections (Sections 1–11)

### Section 1: Architecture Review
**Current scope:** Mode `SCOPE EXPANSION` (`D2`). Approved rows: `PREREQ-OFFICE-HOURS` (`D1`), `REM-1` (`D3`), `REM-2` (`D4`), `REM-3` (`D5`), `EXP-1` (`D6`). Pending rows: none.

#### 1.1 System Architecture Diagram
```
+---------------------------------------------------------------------------------------------------+
|                                   AI AGENT CLIENTS / ORCHESTRATORS                                |
|     (Claude Code, Cursor, Devin, Custom LLM Loops via HTTP REST or POST /mcp/rpc JSON-RPC 2.0)    |
+-------------------------------------------------+-------------------------------------------------+
                                                  |
                  Headers: X-Org-Id, X-Dry-Run, Idempotency-Key, X-Agent-Transaction-Id
                                                  v
+---------------------------------------------------------------------------------------------------+
|                           AGENT-NATIVE SDK GATEWAY LAYER (FastAPI / TypeScript)                   |
|  +------------------------------+  +-------------------------------+  +------------------------+  |
|  | Multi-Tenant org_id Guard    |->| _agent_native_middleware      |  | Discovery, RPC & Diag  |  |
|  | (Blank/missing -> "default") |  | (sdk.py, all fns CC <= 5)     |  | - GET /llms.txt        |  |
|  +------------------------------+  | 1. JSON/UTF8 & Pydantic check |  | - GET /mcp/tools.json  |  |
|                                    | 2. path_params precedence     |  | - POST /mcp/rpc (rpc)  |  |
|  +------------------------------+  | 3. X-Dry-Run: true preview    |  | - GET /mcp/diagnostics |  |
|  | Action Registry & Importer   |  | 4. Live Idempotency-Key check |  +------------------------+  |
|  | - @agent_action              |  | 5. Live require_dry_run (428) |                              |
|  | - import_openapi_routes()    |  +---------------+---------------+                              |
|  +------------------------------+                  |                                              |
|         +------------------------------------------+------------------------------------+         |
|         v (X-Dry-Run: true)                        v (Live Mutation)                    v         |
|  +------------------------------+  +-------------------------------+  +------------------------+  |
|  | Dry-Run Engine               |  | Idempotency & LIFO Rollback   |  | Phase 2 Spec Artifact  |  |
|  | - Rescues AgentActionError & |  | (store.py SQLite WAL, CC<=5)  |  | docs/designs/control-  |  |
|  |   generic Exception (500)    |  | - BEGIN IMMEDIATE + IN_FLIGHT |  | plane-ui-spec.md       |  |
|  | - Saves (org_id, fp, TTL)    |  | - Consumes dry-run on ALL 2xx |  | (Next.js 15+Turbopack) |  |
|  +------------------------------+  +-------------------------------+  +------------------------+  |
+---------------------------------------------------------------------------------------------------+
```

#### 1.2 Data Flow — Four Paths
```
  HAPPY PATH:  [POST + X-Dry-Run:true] -> [Validate] -> [200 DryRunPreview + Save (org_id, fp, TTL)]
               [POST Live] -> [If Idempotency-Key: Replay 200 if COMMITTED / 409 on conflict]
                           -> [If require_dry_run: Check Approval (428 if missing)]
                           -> [IN_FLIGHT Lock + Snapshot + Handler]
                           -> [2xx: Atomically consume dry-run approval (with or without key) + Save COMMITTED]
               [POST /mcp/transactions/{tx}/rollback] -> [Tenant LIFO status='COMMITTED'] -> [200 RollbackResult]
  NIL PATH:    [Unmatched Route] -> await call_next(request) (Pass-through)
               [Blank/missing X-Org-Id] -> normalized to "default"
               [Empty body b"" on required input_model] -> 422 AgentErrorResponse w/ field_hints
  EMPTY PATH:  [Body `{}` w/ optional fields] -> 200 OK
               [Body `[]` (non-dict JSON)] -> 400 INVALID_JSON_BODY AgentErrorResponse (REM-3)
  ERROR PATH:  [Malformed/non-UTF8 JSON] -> 400 INVALID_JSON_BODY | [Schema error] -> 422 SCHEMA_VALIDATION_FAILED
               [Payload mismatch / Rolled-back / Active IN_FLIGHT] -> 409 | [Missing dry-run] -> 428 DRY_RUN_REQUIRED
```

#### 1.3 State Machine (Idempotency & Rollback Record)
```
  [UNTRACKED] --(X-Dry-Run:true)--> [DRY_RUN_APPROVED (TTL=900s)] --(Live call)--> [IN_FLIGHT (TTL=60s)]
  [UNTRACKED] --(Live call, require_dry_run=False)-------------------------------> [IN_FLIGHT (TTL=60s)]
  [IN_FLIGHT] --(Handler 2xx)-----> [COMMITTED (rolled_back=0, dry-run consumed on all mutating 2xx)]
  [IN_FLIGHT] --(Handler >=400/exc)-> [ABORTED (IN_FLIGHT row deleted in finally; dry-run preserved)]
  [IN_FLIGHT] --(Lease expired)---> [EXPIRED (reclaimed inside BEGIN IMMEDIATE by next retry)]
  [COMMITTED] --(Rollback ok)-----> [ROLLED_BACK (rolled_back=1, terminal — reuse rejected w/ 409)]
  [COMMITTED] --(Step k exc)------> [PARTIAL_FAILURE (steps 1..k-1 marked rolled_back=1; step k..N stay COMMITTED; returns 500)]
```

### Section 2: Error & Rescue Map

#### 2.1 Method / Codepath Error & Rescue Table & Error Flow Diagram
```
  [Exception in Request/Middleware/Rollback]
     |-- JSONDecodeError / UnicodeDecodeError --> 400 AgentErrorResponse(INVALID_JSON_BODY)
     |-- ValidationError / RequestValidation  --> 422 AgentErrorResponse(SCHEMA_VALIDATION_FAILED)
     |-- AgentActionError (route/dry/snap/rb) --> 4xx AgentErrorResponse(exc.error_code)
     |-- Generic Exception in dry/snap/route  --> 500 AgentErrorResponse(DRY_RUN_FAILED / SNAPSHOT_FAILED / INTERNAL_ACTION_ERROR)
     |-- Rollback exception (single or batch) --> Mark completed prefix rolled_back=1 -> 500 RollbackResult(partial_failure)

  METHOD/CODEPATH                                  | WHAT CAN GO WRONG                        | EXCEPTION CLASS
  -------------------------------------------------|------------------------------------------|------------------------------------
  _agent_native_middleware (sdk.py:120-127)        | Malformed JSON or non-UTF8 bytes         | JSONDecodeError / UnicodeDecodeError
  _agent_native_middleware (sdk.py:153-163)        | Request body fails Pydantic schema       | pydantic.ValidationError
  _execute_dry_run (sdk.py:168-179, 438-459)       | dry_run_fn/snapshot_fn raises error      | AgentActionError / Exception
  _agent_native_middleware (sdk.py:251-259)        | Live snapshot_fn or call_next raises     | AgentActionError / Exception
  refresh_routes (sdk.py:345-367)                  | Local class in type hints / TypeAdapter  | NameError / PydanticSchemaGenerationError
  SQLiteIdempotencyStore (store.py:162-215)        | Active IN_FLIGHT conflict / lock         | sqlite3.IntegrityError / OperationalError
  rollback / rollback_transaction / rollback_all   | rollback_fn raises exception             | Exception / AgentActionError
```

### Failure Modes Registry
```
  CODEPATH                                  | FAILURE MODE                              | RESCUED? | TEST? | USER SEES?                  | LOGGED?
  ------------------------------------------|-------------------------------------------|----------|-------|-----------------------------|--------
  sdk.py:124 (request.body decode/parse)    | Malformed JSON syntax                     | Y        | Y     | 400 INVALID_JSON_BODY       | Y (T5)
  sdk.py:124 (request.body decode)          | Non-UTF8 request payload bytes            | Y (T3)   | Y (T3)| 400 INVALID_JSON_BODY       | Y (T5)
  sdk.py:125 (json.loads non-dict)          | JSON array `[1,2]` sent as request body   | Y (T3)   | Y (T3)| 400 INVALID_JSON_BODY       | Y (T5)
  sdk.py:155 (input_model.model_validate)   | Schema validation failure (enum/range)    | Y        | Y     | 422 SCHEMA_VALIDATION_FAILED| Y (T5)
  sdk.py:170 (_execute_dry_run)             | Domain or generic error during X-Dry-Run  | Y (T2)   | Y (T2)| 400/500 AgentErrorResponse  | Y (T5)
  sdk.py:187 (require_dry_run check)        | Uncommitted live call before X-Dry-Run    | Y        | Y     | 428 DRY_RUN_REQUIRED        | Y (T5)
  sdk.py:216 (Idempotency-Key check)        | Same key reused with modified payload     | Y        | Y     | 409 PAYLOAD_MISMATCH        | Y (T5)
  sdk.py:217 (Idempotency after rollback)   | Reusing an already rolled-back key        | Y (T1)   | Y (T1)| 409 ALREADY_ROLLED_BACK     | Y (T5)
  sdk.py:252 (live snapshot_fn / call_next) | snapshot_fn or route raises Exception     | Y (T2)   | Y (T2)| 400/500 AgentErrorResponse  | Y (T5)
  sdk.py:478-539 (all 3 rollback methods)   | rollback_fn raises exception              | Y (T2)   | Y (T2)| 500 partial_failure JSON    | Y (T5)
  store.py:162 (SQLiteIdempotencyStore)     | Concurrent IN_FLIGHT reservation race     | Y (T2)   | Y (T2)| Replay 200 or 409 IN_FLIGHT | Y (T5)
  typescript/src/index.ts:88 (execute)      | Unknown actionName passed to execute()    | Y (T4)   | Y (T4)| 404 UNKNOWN_AGENT_ACTION    | N/A
```
*(Zero unresolved `CRITICAL GAPS` remain in the approved plan.)*

### Section 3: Security & Threat Model
* **THREAT-1 (High/High — Mitigated in `REM-1` / `T1`):** Missing `org_id` column across store, dry-run approvals, fingerprints, and `/mcp/rollback*` routes. Mitigated by v2 table-rebuild migration `UNIQUE(org_id, idempotency_key)` and normalizing missing/blank `X-Org-Id` to `"default"`.
* **THREAT-2 (High/High — Mitigated in `REM-1` / `T1`):** Unconditional `POST /mcp/rollback-all`. Mitigated by `enable_global_rollback: bool = False` on `AgentNativeSDK.__init__`, raising `AgentActionError(status_code=403, error_code="GLOBAL_ROLLBACK_DISABLED")` in `sdk.rollback_all()`.
* **THREAT-3 (Med/High — Mitigated in `REM-2`, `REM-3`, `EXP-1` / `T2`, `T4`, `T5`):** Unbounded memory structures. Mitigated by SQLite TTL pruning, FIFO bounds (`maxRecords=1000`, `maxApprovals=1000`) in TypeScript, and FIFO bounds (`max_orgs=1000`, `max_pending_correlations=4096`) in `telemetry.py`.
* **THREAT-4 (Low/High — Mitigated in `REM-3` / `T3`):** SQL identifier interpolation in `demo_crm.py:264-282`. Mitigated by regex allowlisting `^[a-zA-Z_][a-zA-Z0-9_]*$`.
* **THREAT-5 (Med/Med — Mitigated in `REM-2` / `T2` & `T4`):** Dry-run approval replay after live commit. Mitigated by atomic consumption on **every** live mutating `2xx` response (including keyless requests) while checking `Idempotency-Key` before `require_dry_run` on live requests.
* **THREAT-6 (Med/High — Mitigated in `REM-3` & `EXP-1` / `T3` & `T6`):** Request body overwriting URL `path_params`, URL path injection in `rpc.py`, or `params._meta` spoofing HTTP headers. Mitigated by unpacking `**path_params` last, `urllib.parse.quote(str(val), safe="")` on RPC path params, `ActionSpec.query_params` separation, and HTTP header precedence over `params._meta`.

### Section 4: Data Flow & Interaction Edge Cases

#### 4.1 Async Ordering Schedule (Concurrent Same `Idempotency-Key` Across `await call_next`)
```
  TIME | REQUEST A (org_1, Key: "idem_1")           | REQUEST B (org_1, Key: "idem_1")           | SHARED STATE (SQLite WAL + asyncio.Lock)
  -----|--------------------------------------------|--------------------------------------------|------------------------------------------
  t1   | Acquire ref-counted lock("org_1","idem_1") |                                            | Lock held by A; Store: empty
  t2   | BEGIN IMMEDIATE -> INSERT status=IN_FLIGHT | Await lock("org_1","idem_1")               | Store: ("org_1","idem_1") = IN_FLIGHT
  t3   | snap = snapshot_fn(); await call_next()    | (In-process coroutine waits; cross-worker  | CRM DB mutated once by A
       |                                            |  process gets 409 IDEMPOTENCY_KEY_IN_FLIGHT|
  t4   | 200 OK -> UPDATE status=COMMITTED, consume |  unless lease expired >= 60s)              | Store: COMMITTED w/ true pre_snapshot
       | dry-run approval, release lock             | Resumes -> store.get() hits COMMITTED!     |
  t5   | Returns 200 (X-Idempotent-Replay: false)   | Returns 200 (X-Idempotent-Replay: true)    | Zero duplicate execution!
```

### Section 5: Code Quality Review
* **CQ-1:** Enforce `CC <= 5` across **all** functions in `store.py`, `sdk.py`, `telemetry.py`, `rpc.py`, and `openapi.py` via `[tool.ruff.lint.mccabe] max-complexity = 5` with `per-file-ignores` (`"C901"`) for `demo_crm.py`, `eval_harness.py`, `errors.py`, and `tests/*` (`T1`–`T3`, `T5`–`T7`).
* **CQ-2:** Non-dict JSON (`[1, 2]`) and non-UTF8 bytes rejected with `400 INVALID_JSON_BODY` (`T3`).
* **CQ-3:** Construct cached `2xx` responses via `starlette.responses.Response(content=raw_resp_bytes, ...)` copying `response.raw_headers` (excluding `content-length` and `x-idempotent-replay`) and `background=response.background` (`T3`).
* **CQ-4:** Zero-action `refresh_routes` cache check fixed via `_routes_cache_valid` boolean + persistent imported-routes registry (`T3`, `T7`).
* **CQ-5:** Nested Pydantic `loc` paths (`loc` depth > 1) resolved in `errors.py` (`T3`).
* **CQ-6:** TypeScript `AgentNativeTSRegistry` upgraded with recursive key-sorted `node:crypto` SHA-256 fingerprints and `JSON.stringify([orgId, key])` composite keys (`T4`).
* **CQ-7:** `demo_crm.py` SQL table/column identifiers validated against `^[a-zA-Z_][a-zA-Z0-9_]*$` (`T3`).
* **CQ-8:** Extracted `telemetry.py`, `rpc.py`, and `openapi.py` and re-exported public symbols in both `src/agent_native_sdk/__init__.py` and `python/agent_native_sdk/__init__.py` (`T5..T7`).

### Section 6: Test Review

#### 6.1 Test Coverage Matrix
* **8 Baseline Behaviors (`B1..B8`):** Verified in `tests/test_smoke.py` and `typescript/test/sdk.test.ts`.
* **7 New Regression Suites Added Across `T1..T7`:** Covering multi-tenant `X-Org-Id` + legacy v0 SQLite table-rebuild migration (`T1`), keyless & keyed single-use dry-run consumption + idempotent replay + `IN_FLIGHT` race + single/batch `partial_failure` rollback (`T2`), `THREAT-6` `path_params` precedence + multi-cookie `raw_headers` + nested hints (`T3`), TypeScript parity (`T4`), `GET /mcp/diagnostics` (`T5`), `POST /mcp/rpc` with `extra="forbid"` unknown-field `422` & URL-encoded path params (`T6`), and `import_openapi_routes` (`T7`).

### Section 7: Performance Review

#### 7.1 Memory, Indexing & WAL Fixes
1. `_dry_run_approvals` RAM leak eliminated via `agent_dry_run_approvals` SQLite table with TTL pruning (`T2`).
2. Bounded FIFO `Map`s in TypeScript (`maxRecords=1000`, `maxApprovals=1000`) (`T4`) and `telemetry.py` (`max_orgs=1000`, `max_pending_correlations=4096`) (`T5`).
3. `sqlite3.connect(..., isolation_level=None)` with `PRAGMA journal_mode=WAL` + `PRAGMA synchronous=NORMAL` + `PRAGMA busy_timeout=1000`, inline `expires_at > now` reads + `idx_dry_run_expires` + `60.0s` write-throttled TTL pruning, and covering index `idx_agent_org_tx_seq ON agent_idempotency_records(org_id, status, rolled_back, transaction_id, seq DESC)` (`T1`, `T2`, `Eng D5`).
4. `mark_rolled_back_batch` commits `rolled_back = 1` in `500`-key chunks inside 1 transaction for all completed steps (including completed prefix steps $1 \dots k-1$ on `partial_failure`), `AgentNativeSDK` caches 1 shared `httpx.AsyncClient(transport=ASGITransport(..., raise_app_exceptions=False))` (closed in `sdk.close()`), and `_match_action` uses an `O(1)` static `dict[(method, path), ActionSpec]` (`T2`, `T3`, `T6`, `Eng D5`).

### Section 8: Observability & Debuggability Review

#### 8.1 Telemetry & Diagnostics (`T5`)
1. `src/agent_native_sdk/telemetry.py` emits structured JSON logs with W3C `traceparent` / `trace_id` correlation and standardized fields (`trace_id`, `org_id`, `transaction_id`, `action_name`, `mode`, `status_code`, `error_code`, `latency_ms`).
2. Matched action responses (`2xx`/`4xx`/`5xx`) carry `X-Agent-Action`, `X-Dry-Run-Executed` (`"true"` iff `is_dry_run` is truthy, else `"false"`), and `X-Agent-Transaction-Id` (when supplied).
3. `GET /mcp/diagnostics` returns `MCPDiagnosticsResponse`, and `MCPToolsManifest` + `generate_llms_txt()` advertise `POST /mcp/rpc`, `GET /mcp/diagnostics`, `X-Org-Id`, and conditional `global_rollback_endpoint`.

### Section 9: Deployment & Rollout Review

#### 9.1 Migration & Rollback Sequence Diagram
```
  [1. Pre-Deploy Gates (.github/workflows/ci.yml w/ Python 3.12 + Node 22)]
     - ruff check src tests (w/ C90) + mypy --strict src tests + pytest + (cd typescript && npm test)
          |
          v
  [2. Zero-Downtime SQLite Init/Migration (isolation_level=None, PRAGMA user_version 0 -> 2)]
     - Fresh DB: creates v2 tables w/ UNIQUE(org_id, idempotency_key), status, expires_at, agent_dry_run_approvals
     - Legacy v0 DB: table-rebuild migration replacing single-col UNIQUE with UNIQUE(org_id, idempotency_key)
          |
          v
  [3. Post-Deploy Smoke Checks]
     - GET /llms.txt & GET /mcp/tools.json -> 200 OK
     - POST /mcp/rpc {"jsonrpc":"2.0","id":1,"method":"tools/list"} -> 200 OK
     - GET /mcp/diagnostics -> 200 OK
          |
          v
  [4. Emergency Rollback Flowchart]
     |-- Bad Agent Workflow Mutation? --> POST /mcp/transactions/{tx_id}/rollback (w/ X-Org-Id)
     +-- SDK Regression? --------------> Remove sdk.mount(app) / redeploy prior image (host tables untouched)
```

### Section 10: Long-Term Trajectory Review
* **Reversibility:** `5/5` (two-way door).
* **Architecture & Debt Tracking:** `docs/adr/002-multi-tenant-governance-and-mcp-rpc.md` and `TODOS.md` (`T8`).

### Section 11: Design & UX Review (Phase 2 Control Plane Specification)

#### 11.1 Opinionated Control Plane Stack & Wireframe (`T8`)
* **Opinionated Stack (`docs/designs/control-plane-ui-spec.md`):** Next.js 15 (App Router) + React 19 + Turbopack + Tailwind CSS v4 + `shadcn/ui` (Radix UI) + `lucide-react` + PostHog + Sentry on Vercel Edge + Cloudflare HTTP/3 CDN (distilled from `capy.ai`, `paper.design`, `factory.com`, `linear.app`, `conductor.build`, `cognition.com`, `langchain.com`, and `devin.ai`).

```
+--------------------------------------------------------------------------------------------------+
| [AgentNativeSDK]  Tenant: org_acme [v]    [Cmd+K Search Actions/Tx]     [Self-Healed: 100% (-62%)]|
+----------------------+---------------------------------------------------------------------------+
| 1. Dry-Run Inspector | TX-9842: [Step 1: create_contact 200] -> [Step 2: archive_contact 409->200]|
| 2. LIFO Timeline     | +-----------------------------------+-----------------------------------+ |
| 3. Error Telemetry   | | BEFORE (pre_state_snapshot)       | DRY-RUN DIFF / SELF-HEALED HINT   | |
| 4. Tenant RBAC       | | {"contact_id":"c_102","tier":"pro"}| {"reassign_open_deals_to":"c_101"}| |
| --- MANIFESTS ------ | +-----------------------------------+-----------------------------------+ |
| /llms.txt | /mcp/rpc | [ Approve Dry-Run (Enter) ]          [ Execute LIFO Rollback (Cmd+Z) ]    |
+----------------------+---------------------------------------------------------------------------+
```

---

## Answered Decisions
- **`REM-1` (`D3`):** Approved Option `A)`.
- **`REM-2` (`D4`):** Approved Option `A)`.
- **`REM-3` (`D5`):** Approved Option `A)`.
- **`EXP-1` (`D6`):** Approved Option `A)`.

---

## NOT in scope
- **Multi-Pod Redis / PostgreSQL Store Adapter:** Deferred to Phase 2 (`TODOS.md`).
- **Live Next.js Control Plane Web App & Stripe Billing Implementation:** Deferred to Phase 2/3 (`TODOS.md`); v0.1.x delivers `docs/designs/control-plane-ui-spec.md` (`T8`).
- **`AGENT_SDK_MODE` Shadow Flag, `Delight 4`, `Delight 5`, & TypeScript HTTP/RPC Transport:** Deferred to Phase 2 (`TODOS.md`).
- **Standalone `git init` Repository Isolation:** Managed externally by the workspace operator.

## What already exists
- `src/agent_native_sdk/sdk.py`, `store.py`, `errors.py`, `models.py`, `decorators.py`: Reused and refactored across `T1..T3` and integrated with `telemetry.py` (`T5`), `rpc.py` (`T6`), and `openapi.py` (`T7`).
- `src/agent_native_sdk/demo_crm.py` & `eval_harness.py`: Reused with SQL identifier validation (`T3`).
- `typescript/src/index.ts`: Reused and upgraded to Core TS Registry Parity in `T4`.

## Dream state delta
Delivers a multi-tenant, single-host multi-worker concurrency-safe Python & TypeScript Agent-First SDK with `GET /mcp/diagnostics`, live `POST /mcp/rpc` JSON-RPC 2.0 execution, zero-decorator OpenAPI auto-import, `ADR-002`, `TODOS.md`, and the Phase 2 Control Plane UI specification.

## Scope Expansion Decisions
* **Accepted:** `REM-1` (`D3`), `REM-2` (`D4`), `REM-3` (`D5`), and `EXP-1` (`D6`, including `Delight 1`, `Delight 2`, and `Delight 3`).
* **Deferred:** Redis/Postgres multi-pod adapter, live Next.js Control Plane build, `AGENT_SDK_MODE` env flag, TypeScript HTTP/RPC adapter, `Delight 4`, and `Delight 5` (`TODOS.md`).
* **Skipped:** Duplicate vendor libraries in Control Plane spec.

## Stale Diagram Audit
- Checked `README.md`, `PROJECT_SPEC.md`, and `docs/adr/001-dry-run-and-self-correcting-errors.md`: zero stale diagrams in repo files. All 6 ASCII diagrams in this plan (1.1, 1.2, 1.3, 2.1, 9.1, and 11.1) match the approved scope.

## Implementation Tasks
Synthesized from this review's findings. Each task derives from a specific finding above. Run with Claude Code or Codex; checkbox as you ship.

- [ ] **T1 (P1, human: ~4h / CC: ~15min)** — `store.py`, `models.py`, `sdk.py` & `pyproject.toml` — Add PEP 735 `[dependency-groups] dev`; open SQLite with `isolation_level=None`, land full v2 schema (`UNIQUE(org_id, idempotency_key)`, `status`, `expires_at`, `agent_dry_run_approvals`) with table-rebuild migration (`PRAGMA user_version` `0 -> 2`) and `CC <= 5` methods; add `org_id: str = "default"` (blank `X-Org-Id` -> `"default"`) across `store.py`, `compute_request_fingerprint`, and all `/mcp/rollback*` routes & SDK methods; return `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` on rolled-back key reuse; add `enable_global_rollback: bool = False` on `AgentNativeSDK.__init__` raising `AgentActionError(403, "GLOBAL_ROLLBACK_DISABLED")` in `sdk.rollback_all()`; and update `MCPToolsManifest` + `generate_llms_txt()` (`REM-1`, `D3`)
  - Surfaced by: Section 1.3, Section 3 (`THREAT-1`, `THREAT-2`), Section 9.1.
  - Files: `pyproject.toml`, `src/agent_native_sdk/models.py`, `src/agent_native_sdk/store.py`, `src/agent_native_sdk/sdk.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_idempotency or test_tenant"`
- [ ] **T2 (P1, human: ~6h / CC: ~20min)** — `store.py`, `models.py` & `sdk.py` — Order middleware: `X-Dry-Run` preview -> live `Idempotency-Key` check -> live `require_dry_run` (`428`) -> `BEGIN IMMEDIATE` `IN_FLIGHT` reservation (`lease_token` `uuid4` fencing + atomic single-use dry-run claim inside `BEGIN IMMEDIATE`, restoring approval on `>= 400`/exception abort); wire `dry_run_ttl_seconds: float = 900.0` and `in_flight_ttl_seconds: float = 60.0` on `SQLiteIdempotencyStore` & `AgentNativeSDK`; wipe both tables in `store.clear()`; enable WAL + `IN_FLIGHT` lease + ref-counted `asyncio.Lock` (including per-`org_id` rollback lock); filter all rollback queries on `status = 'COMMITTED'` (raising `409 IDEMPOTENCY_KEY_IN_FLIGHT` on active lease); rescue generic `Exception` in `_execute_dry_run` (`500 DRY_RUN_FAILED`), `snapshot_fn` (`500 SNAPSHOT_FAILED`), and `call_next` (`500 INTERNAL_ACTION_ERROR`); and rescue `rollback_fn` exceptions across `rollback()`, `rollback_transaction()`, and `rollback_all()` into HTTP `500` `RollbackResult(status="partial_failure", errors=[str])` (with FastAPI rollback route handlers explicitly returning `status_code=500`) committing completed prefix steps (`REM-2`, `D4`; `ENG-ARCH-2`, `Eng D3`)
  - Surfaced by: Section 1.2, Section 1.3, Section 2.1, Section 3 (`THREAT-3`, `THREAT-5`), Section 4.1, Section 7.1.
  - Files: `src/agent_native_sdk/store.py`, `src/agent_native_sdk/models.py`, `src/agent_native_sdk/sdk.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_dry_run or test_concurrent"`
- [ ] **T3 (P1, human: ~6h / CC: ~20min)** — `sdk.py`, `store.py`, `errors.py`, `demo_crm.py`, `pyproject.toml` & `ci.yml` — Decompose all functions in `sdk.py` and `store.py` to `CC <= 5` (enforced via Ruff `C90` `max-complexity = 5` with `per-file-ignores` for `demo_crm.py`, `eval_harness.py`, `errors.py`, `tests/*`; register bound methods in `mount()` with zero nested `def`s), validate typed query/path params via `TypeAdapter` before `is_dry_run`, compile Starlette `route.path_format` + `param_convertors` (`{id:int}`, `{p:path}`), store `response_media_type` / raw empty bodies so `204` & non-JSON replays use `starlette.responses.Response` (`ENG-ARCH-1`, `Eng D2`), enforce `path_params` precedence (`THREAT-6`), reject non-dict/non-UTF8 JSON (`400`), preserve `response.background` & multi-value `response.raw_headers`, resolve nested Pydantic field hints, allowlist SQL identifiers (including `row_data.keys()`) in `demo_crm.py`, fix `python/agent_native_sdk/__init__.py` circular self-import (`mypy_path = ["src"]`), and add `actions/setup-node@v4` (Node 22) + `mypy --strict src tests` + `cd typescript && npm test` to `.github/workflows/ci.yml` (`REM-3`, `D5`; `ENG-ARCH-1`, `Eng D2`)
  - Surfaced by: Section 3 (`THREAT-4`, `THREAT-6`), Section 5 (`CQ-1..CQ-5`, `CQ-7`), Section 9.1.
  - Files: `pyproject.toml`, `.github/workflows/ci.yml`, `src/agent_native_sdk/store.py`, `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/errors.py`, `src/agent_native_sdk/demo_crm.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 ruff check src tests && PYTHONPATH=src uv run --python 3.12 mypy --strict src tests && PYTHONPATH=src uv run --python 3.12 pytest`
- [ ] **T4 (P1, human: ~5h / CC: ~15min)** — `typescript/src/index.ts` — Achieve Core TS Registry Parity: `orgId` scoping (blank -> `"default"`, `JSON.stringify([orgId, key])`) across `execute`, `rollback(idempotencyKey, orgId?)`, and `rollbackTransaction(transactionId, orgId?)`; add `requireDryRun?: boolean` & `dryRun` to `ActionDefinition` and `{ maxRecords = 1000, maxApprovals = 1000, dryRunTtlMs = 900_000 }` to `AgentNativeTSRegistry`; check `Idempotency-Key` before `requireDryRun` (`428`) and consume dry-run approval on every live mutating `200` (keyed or keyless); recursive key-sorted `node:crypto` SHA-256; `404 UNKNOWN_AGENT_ACTION` and `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` (`REM-3`, `D5`)
  - Surfaced by: Section 2 (`Failure Modes`), Section 5 (`CQ-6`), Section 6.1, Section 7.1.
  - Files: `typescript/src/index.ts`, `typescript/test/sdk.test.ts`
  - Verify: `cd typescript && npm test`
- [ ] **T5 (P2, human: ~6h / CC: ~20min)** — `telemetry.py`, `models.py`, `sdk.py` & `__init__.py` — Create `src/agent_native_sdk/telemetry.py` (`CC <= 5`) with structured JSON logs (`traceparent`/`trace_id`, standardized fields), bounded FIFO maps (`max_orgs = 1000`, `max_pending_correlations = 4096`), exact `MCPDiagnosticsResponse` predicates, `4xx -> 2xx` `self_healed_count`, response headers (`X-Agent-Action`, `X-Dry-Run-Executed`, `X-Agent-Transaction-Id`) across all matched `2xx`/`4xx`/`5xx` responses, and tenant-scoped `GET /mcp/diagnostics` (`EXP-1`, `D6`)
  - Surfaced by: Step 0G (`Delight 1..3`), Section 8.1.
  - Files: `src/agent_native_sdk/telemetry.py`, `src/agent_native_sdk/models.py`, `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/__init__.py`, `python/agent_native_sdk/__init__.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_diagnostics"`
- [ ] **T6 (P2, human: ~6h / CC: ~20min)** — `rpc.py`, `models.py`, `sdk.py` & `__init__.py` — Track declared `ActionSpec.query_params` in `sdk.py`, cache 1 shared `httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False), base_url="http://agent-rpc.internal")` on `AgentNativeSDK` (closed in `sdk.close()`), and create `src/agent_native_sdk/rpc.py` (`CC <= 5`) mounting `POST /mcp/rpc` JSON-RPC 2.0 (`initialize`, `notifications/*` -> HTTP `202` empty body, `tools/list`, `tools/call` + `-32700`/`-32600`/`-32601`/`-32602` errors), validating non-empty `{path_params}` and URL-encoding (`urllib.parse.quote(str(val), safe="")`), routing only declared `query_params` to query strings so unknown body fields trigger `422 extra_forbidden`, giving HTTP headers precedence over `params._meta`, and returning `CallToolResult(content=[...], structuredContent=..., isError=status>=400)` (`EXP-1`, `D6`; `ENG-PERF-1`, `Eng D5`)
  - Surfaced by: Step 0G, Section 1.1, Section 3 (`THREAT-6`).
  - Files: `src/agent_native_sdk/rpc.py`, `src/agent_native_sdk/models.py`, `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/__init__.py`, `python/agent_native_sdk/__init__.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_mcp_rpc"`
- [ ] **T7 (P2, human: ~4h / CC: ~15min)** — `openapi.py`, `sdk.py` & `__init__.py` — Create `src/agent_native_sdk/openapi.py` (`CC <= 5`) providing `sdk.import_openapi_routes(app=None, *, include_tags=None, exclude_paths=None)` and `import_openapi_routes(sdk, app=None, ...)`, mapping `GET`/`HEAD` -> `read_only=True` and `DELETE` -> `destructive=True, require_dry_run=True`, disambiguating multi-method routes as `f"{method.lower()}_{endpoint_name}"`, skipping `include_in_schema=False`, `/llms.txt`, `/mcp/*`, `@agent_action`, and `Depends`/`Request`/`Response`/`BackgroundTasks` params, and persisting across `refresh_routes()` (`EXP-1`, `D6`)
  - Surfaced by: Step 0G, Section 1.1, Section 5 (`CQ-8`).
  - Files: `src/agent_native_sdk/openapi.py`, `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/__init__.py`, `python/agent_native_sdk/__init__.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_openapi_import"`
- [ ] **T8 (P2, human: ~4h / CC: ~15min)** — `docs/`, `README.md` & `TODOS.md` — Publish `docs/designs/control-plane-ui-spec.md` (Next.js 15 + React 19 + Turbopack + Tailwind + `shadcn/ui` + PostHog + Sentry), `docs/adr/002-multi-tenant-governance-and-mcp-rpc.md`, `TODOS.md`, and update `README.md` for `POST /mcp/rpc`, `GET /mcp/diagnostics`, `X-Org-Id`, and `import_openapi_routes()` (`EXP-1`, `D6`)
  - Surfaced by: Section 9.1, Section 10, Section 11.1, Eng Section 2 #5, `AGENTS.md:3`.
  - Files: `docs/designs/control-plane-ui-spec.md`, `docs/adr/002-multi-tenant-governance-and-mcp-rpc.md`, `TODOS.md`, `README.md`
  - Verify: `test -f docs/designs/control-plane-ui-spec.md && test -f docs/adr/002-multi-tenant-governance-and-mcp-rpc.md && test -f TODOS.md`

### Completion Summary
```
  +====================================================================+
  |            MEGA PLAN REVIEW — COMPLETION SUMMARY                   |
  +====================================================================+
  | Mode selected        | SCOPE EXPANSION                             |
  | System Audit         | 14 Wave 1-2 files passing; 6 baseline gaps  |
  | Step 0               | SCOPE EXPANSION + 4/4 proposals accepted    |
  | Section 1  (Arch)    | 3 issues found (resolved in REM-1..REM-3)   |
  | Section 2  (Errors)  | 7 error paths mapped, 0 open GAPS           |
  | Section 3  (Security)| 6 issues found, 2 High (mitigated in REM-1) |
  | Section 4  (Data/UX) | 12 edge cases mapped, 0 unhandled           |
  | Section 5  (Quality) | 8 issues found (CC<=5 enforced via C90)     |
  | Section 6  (Tests)   | Diagram produced, 7 regression suites added |
  | Section 7  (Perf)    | 4 issues found (WAL, indexes, FIFO bounds)  |
  | Section 8  (Observ)  | 2 gaps found (resolved via telemetry.py T5) |
  | Section 9  (Deploy)  | 2 risks flagged (v0->v2 rebuild + Node 22)  |
  | Section 10 (Future)  | Reversibility: 5/5, debt items: 3 (TODOS)   |
  | Section 11 (Design)  | 8-company benchmark Control Plane UI spec   |
  +--------------------------------------------------------------------+
  | NOT in scope         | written (4 items)                           |
  | What already exists  | written                                     |
  | Dream state delta    | written                                     |
  | Error/rescue registry| 7 rows, 0 CRITICAL GAPS                     |
  | Failure modes        | 12 total, 0 CRITICAL GAPS                   |
  | TODOS.md updates     | 5 items deferred to Phase 2/3               |
  | Scope proposals      | 4 proposed, 4 accepted (EXP + SEL)          |
  | CEO plan             | written                                     |
  | Outside voice        | codex unavailable (MODEL_UNUSABLE cached)   |
  | Lake Score           | 3/3 recommendations chose complete option   |
  | Diagrams produced    | 6 (Arch, DataFlow, State, Err, Deploy, UI)  |
  | Stale diagrams found | 0                                           |
  | Unresolved decisions | 0                                           |
  | Reality rows         | 7/7 rows (PLAN_REALITY), 0 unverified       |
  +====================================================================+
```

### Unresolved Decisions
None. All `AskUserQuestion` prompts (`D1..D6`) were answered and applied.

---

## Engineering Review (`/gstack-plan-eng-review`)

- **Fixed Target:** `/Users/justinmafie/Documents/antigravity/agent-native-sdk/CEO_REVIEW_PLAN.md` (backed by promoted design doc `/Users/justinmafie/Documents/antigravity/agent-native-sdk/docs/designs/agent-native-sdk-10star-gateway.md`)
- **Step 0B Scope Record:** `feature answers: none (CEO D3..D6 scope retained); structure: A — Original arrangement (18 files, 3 new Python modules: telemetry.py, rpc.py, openapi.py + 3 new classes, ref Eng D1); accepted scope: T1..T8 complete 10-star gateway & control plane spec (scope accepted as-is); pending remedies: none (ENG-ARCH-1..ENG-PERF-1 resolved in Eng D2..D5)`
- **Step 0C Scope Challenge Findings:** No issues found. (`Scope Challenge result: scope accepted as-is`, `MODE: FULL_REVIEW`)

### Eng Section 1: Architecture Review & Design-It-Twice

#### Two Shapes Before One (`design-twice`)
- **Shape 1 (`Original arrangement` — selected in `Eng D1`):** 5 focused runtime modules (`store.py`, `sdk.py`, `telemetry.py`, `rpc.py`, `openapi.py`) backed by `models.py`, `errors.py`, and `decorators.py`. Each module hides one protocol or state boundary behind a small surface while keeping every function within `CC <= 5` (`Ruff C90`).
- **Shape 2 (`Smaller arrangement` — rejected in `Eng D1`):** Consolidate telemetry, MCP JSON-RPC, and OpenAPI route import directly onto `AgentNativeSDK` (or a single `_extensions.py`):
  ```python
  class AgentNativeSDK:
      def mount(self, app: FastAPI, *, import_openapi: bool = False) -> None: ...
      def import_openapi_routes(self, app: FastAPI | None = None, *, include_tags: list[str] | None = None, exclude_paths: list[str] | None = None) -> int: ...
      def diagnostics(self, org_id: str = "default") -> MCPDiagnosticsResponse: ...
      async def _dispatch_mcp_rpc(self, request: Request) -> Response: ...
      def _record_event(self, *, org_id: str, tx_id: str | None, action: str, status: int, error_code: str | None, dry_run: bool, replayed: bool, latency_ms: float) -> None: ...
  ```
- **Depth Argument:** Shape 1 wins under `CC <= 5` because folding JSON-RPC 2.0 wire framing, OpenAPI schema inspection, and bounded FIFO telemetry into `sdk.py` (already 632 LOC with `mount` CC=27 and `refresh_routes` CC=20) creates a ~1,200-LOC class with ~35 micro-methods, whereas Shape 1 isolates each protocol boundary cleanly when paired with private module internals.
- **8 Red Flags Screen on Shape 1:**
  1. *Shallow module (`openapi.py`):* Avoided by sharing a single `APIRoute -> ActionSpec` parameter/schema extractor between `@agent_action` (`sdk.py`) and `openapi.py`.
  2. *Information leakage (`X-Org-Id` normalization & route schema extraction):* Fixed by centralizing `normalize_org_id` in `models.py` (`ENG-QUAL-1`).
  3. *Temporal decomposition (`import_openapi_routes` vs `refresh_routes`):* Fixed by persisting imported route specs across `refresh_routes()` (`T7`).
  4. *Pass-through method (`top-level import_openapi_routes` & `python/` shim):* Addressed in `ENG-QUAL-1` and required `python/` circular-import fix (`A4`).
  5. *Split ownership (`X-Agent-*` headers & error codes across exception handlers vs middleware):* Fixed via `request.state.agent_error_code` + `_finalize_action_response` (`A6` / `ENG-QUAL-1`).
  6. *Two ways to do one task (`sdk.import_openapi_routes` vs `import_openapi_routes(sdk, ...)`):* Addressed in `ENG-QUAL-1`.
  7. *Importable internals (`telemetry.py`, `rpc.py`, `openapi.py` helpers in `__all__`):* Export only public models (`MCPDiagnosticsResponse`, `CallToolResult`) in `__all__` (`ENG-QUAL-1`).
  8. *Hand-synced list (`src/` vs `python/` `__all__`):* Enforced by deterministic parity assertion in `tests/test_smoke.py` (`EC-7`).

#### Calibrated Architecture Findings
1. `[CRITICAL] (confidence: 10/10) src/agent_native_sdk/sdk.py:155-174, 36, 247-251 — X-Dry-Run skips typed query/path validation when input_model is None, _PATH_PARAM_RE misses Starlette {id:int}/{path:path} converters (bypassing require_dry_run on imported DELETE routes), and idempotent replay wraps 204 No Content in JSONResponse (crashing h11)` (Quote: `_PATH_PARAM_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")`; `if spec.input_model is not None: ... if is_dry_run: preview = await self._execute_dry_run(...)`; `return JSONResponse(status_code=existing.status_code, content=existing.response_body, ...)`). -> Pending decision `R1` (`ENG-ARCH-1`, `D2`).
2. `[CRITICAL] (confidence: 9/10) CEO_REVIEW_PLAN.md:124-126, 142-143 — Unfenced IN_FLIGHT lease expiry allows a slow (>60s) worker to overwrite/delete a reclaimed record, post-handler dry-run deletion leaves a keyless TOCTOU double-spend window, and concurrent rollback* calls lack a per-tenant rollback lock` (Quote: `[IN_FLIGHT] --(Lease expired)---> [EXPIRED (reclaimed inside BEGIN IMMEDIATE by next retry)]`; `[2xx: Atomically consume dry-run approval (with or without key) + Save COMMITTED]`). -> Pending decision `R2` (`ENG-ARCH-2`, `D3`).
3. `[CRITICAL] (confidence: 9/10) src/agent_native_sdk/sdk.py:314-328 & tests/test_smoke.py:203-204 — Rollback FastAPI route handlers return HTTP 200 unless status_code=500 is set on RollbackResult(status="partial_failure"), v0->v2 table rebuild needs BEGIN IMMEDIATE boot lock + explicit seq copy, and test_smoke.py:203 needs updating for enable_global_rollback=False` (Quote: `async def rollback_all_endpoint() -> RollbackResult: return await self.rollback_all()`; `rb = client.post("/mcp/rollback-all"); assert rb.status_code == 200`). -> Carried forward as required implementation/proof of `CEO D3` (`REM-1`) and `CEO D4` (`REM-2`).
4. `[CRITICAL] (confidence: 10/10) python/agent_native_sdk/__init__.py:3 & pyproject.toml:28-36 — python/agent_native_sdk/__init__.py circularly imports itself when PYTHONPATH=python and triggers 18 mypy --strict errors when python/ is in mypy_path` (Quote: `from agent_native_sdk import ( ActionSpec, ...`; `mypy_path = ["src", "python"]`). -> Carried forward as required implementation fix for `CEO D5` (`REM-3` strict mypy CI) and `CEO D6` (`EXP-1` exports): keep `mypy_path = ["src"]`, `pythonpath = ["src", "."]`, and bridge `python/agent_native_sdk/__init__.py` via `__path__` / `src` loader.
5. `[INFORMATIONAL] (confidence: 9/10) typescript/src/index.ts:100-118 — AgentNativeTSRegistry.execute() hashes/passes rawInput instead of validation.data and leaves callback/rollback exceptions unrescued` (Quote: `const validation = action.validate(rawInput); ... const fingerprint = JSON.stringify({ actionName, input: rawInput });`). -> Carried forward under `CEO D5` (`REM-3` `T4` parity).
6. `[INFORMATIONAL] (confidence: 8/10) src/agent_native_sdk/sdk.py:84-103 & CEO_REVIEW_PLAN.md:340, 344 — Exception handlers wrap JSONResponse in _StreamingResponse (hiding error_code from telemetry unless stashed on request.state), GET /mcp/diagnostics must not insert unseen orgs into the max_orgs=1000 FIFO on read, and rpc.py needs ASGITransport(raise_app_exceptions=False) + synthetic base_url + non-empty {path_param} precheck + Annotated Depends unwrap in openapi.py` (Quote: `async def _handle_validation_error(...) -> JSONResponse: ... return JSONResponse(status_code=422, content=err_resp.model_dump())`). -> Carried forward as required implementation mechanics of `CEO D6` (`EXP-1` `T5..T7`).

Dispositions (Section 1 Architecture):
- Finding #1 (`ENG-ARCH-1`): **accepted** (`Eng D2`, Option A)
- Finding #2 (`ENG-ARCH-2`): **accepted** (`Eng D3`, Option A)
- Finding #3 (Rollback HTTP `500` route status, `BEGIN IMMEDIATE` + `seq` migration, `test_smoke.py:203` update): **accepted** (exact prior `CEO D3`, `CEO D4`)
- Finding #4 (`python/agent_native_sdk/__init__.py` circular self-import & `mypy_path = ["src"]`): **accepted** (exact prior `CEO D5`, `CEO D6`)
- Finding #5 (TS `validation.data` & callback/rollback rescue): **accepted** (exact prior `CEO D5`)
- Finding #6 (`request.state.agent_error_code`, read-only `/mcp/diagnostics`, `ASGITransport(raise_app_exceptions=False)` + synthetic `base_url`, `Annotated` unwrap): **accepted** (exact prior `CEO D6`)

### Eng Section 2: Code Quality Review & Shared-Code Rubric

#### Shared-Code Evaluation Rubric (`SC-1..SC-6`)

| # | Helper & Destination | Verified Callers (`file:line` + fn) | Impl (`rem / add / sav`) | Total w/ Tests (`rem / add / sav`) | Verdict |
|---|---|---|---|---|---|
| `SC-1` | `normalize_org_id(raw: str \| None) -> str` in `models.py` | `sdk.py:106,311,319,327,478,497,520`; `store.py:30,86,113,138,162`; proposed `telemetry.py` (`T5`) & `rpc.py` (`T6`) | `30 / 17 / +13` | `42 / 23 / +19` | **Accept** (`ENG-QUAL-1`) |
| `SC-2` | `build_action_error_response` (`errors.py`) + `_finalize_action_response` (`sdk.py`) | `sdk.py:84-90` (`_handle_validation_error`), `92-104` (`_handle_agent_action_error`), `106-295` (`_agent_native_middleware`), `438-476` (`_execute_dry_run`) | `78 / 28 / +50` | `92 / 36 / +56` | **Accept** (`ENG-QUAL-1`) |
| `SC-3` | `_execute_rollback_batch` + `_rollback_http_response` (`sdk.py`) | `sdk.py:478-495` (`rollback` + `:311`), `497-518` (`rollback_transaction` + `:319`), `520-539` (`rollback_all` + `:327`) | `96 / 53 / +43` | `120 / 65 / +55` | **Accept** (`ENG-QUAL-1`) |
| `SC-4` | `from agent_native_sdk import *` in `python/agent_native_sdk/__init__.py` | `src/agent_native_sdk/__init__.py:3-50`, `python/agent_native_sdk/__init__.py:3-43` | `40 / 4 / +36` (nominal) | `40 / 8 / +32` (nominal) | **Reject** (fails `ruff F403/F405` & `mypy --strict`) |
| `SC-5` | `_RECORD_SELECT_SQL` + `_fetch_records` (`store.py`) | `store.py:86-111` (`get`), `113-136` (`get_transaction_records`), `138-160` (`list_active_records_lifo`) | `54 / 33 / +21` | `54 / 33 / +21` | **Accept** (`ENG-QUAL-1`) |
| `SC-6` | `compositeTenantKey` + renewal-safe `setBoundedFifo` (`typescript/src/index.ts`) | `typescript/src/index.ts:83-183` (`execute` `records` & `approvals` Maps), `185-205` (`rollbackTransaction` & `rollback`) | `30 / 16 / +14` | `30 / 16 / +14` | **Accept** (`ENG-QUAL-1`) |

*(Total across `SC-1, SC-2, SC-3, SC-5, SC-6`: `removed = 288`, `added = 147`, **net implementation savings = `+141` lines**; with tests: `removed = 338`, `added = 173`, **net total savings = `+165` lines**.)*

#### Calibrated Code Quality Findings
1. `[CRITICAL] (confidence: 10/10) src/agent_native_sdk/sdk.py:78-329 — Nested @app.* closures inside mount() add +1 McCabe branch per def in Ruff C901 (mount CC=27 today; 10 nested handlers = CC 11 > 5 even with 0 ifs)` (Quote: `def mount(self, app: FastAPI) -> None: ... @app.exception_handler(RequestValidationError) async def _handle_validation_error(...)`). -> Carried forward under `CEO D5` (`REM-3` `CC <= 5`): register bound methods via `app.add_exception_handler`, `app.middleware("http")(self._agent_native_middleware)`, and `app.add_api_route`.
2. `[CRITICAL] (confidence: 9/10) src/agent_native_sdk/sdk.py:84-295, store.py:86-246, typescript/src/index.ts:83-205 — 288 lines of duplicated X-Org-Id normalization, X-Agent-* error/response header wiring, 3x rollback rescue loops, 3x 15-column SQL projections, and renewal-unsafe Map FIFO eviction` (Quote: `err_resp = AgentErrorResponse(error_code=exc.error_code, message=exc.message, ...)` repeated at `sdk.py:95-102` and `175-182`; 12-col `SELECT` repeated at `store.py:89-105, 117-132, 142-157`). -> Pending decision `R3` (`ENG-QUAL-1`, `D4`).
3. `[CRITICAL] (confidence: 9/10) src/agent_native_sdk/demo_crm.py:264-278 — restore_table_row interpolates row_data.keys() into SQL and generates invalid SQL ('DO UPDATE SET ') on PK-only dicts` (Quote: `col_list = ", ".join(cols); update_clause = ", ".join(f"{c} = excluded.{c}" for c in cols if c != pk_col)`). -> Carried forward under `CEO D5` (`REM-3` `CQ-7`): validate `table`, `pk_col`, and every `c` in `row_data.keys()` against `^[a-zA-Z_][a-zA-Z0-9_]*$`, reject empty `row_data`, and use `DO NOTHING` when `update_clause` is empty.
4. `[INFORMATIONAL] (confidence: 9/10) src/agent_native_sdk/sdk.py:344-351 & errors.py:107-140 — refresh_routes() mutates shared @agent_action ActionSpec in-place (use dataclasses.replace), and nested loc resolution in errors.py must step through array items and update leaf retry_example paths without clobbering parent dicts` (Quote: `spec = get_action_spec(route.endpoint); ... spec.method = methods[0]; spec.path = route.path` and `if top_field in retry_example: retry_example[top_field] = example_val`). -> Carried forward under `CEO D5` (`REM-3` `CQ-5`) and `CEO D6` (`T7`).
5. `[INFORMATIONAL] (confidence: 8/10) CEO_REVIEW_PLAN.md:352-355 & README.md:15-18 — T8 updates ADR-002 and TODOS.md without updating README.md to document POST /mcp/rpc, GET /mcp/diagnostics, X-Org-Id, and import_openapi_routes()` (Quote: `Files: docs/designs/control-plane-ui-spec.md, docs/adr/002-multi-tenant-governance-and-mcp-rpc.md, TODOS.md`). -> Carried forward under `CEO D6` (`EXP-1` `T8` documentation).

Dispositions (Section 2 Code Quality):
- Finding #1 (`mount()` bound methods for Ruff `C901`): **accepted** (exact prior `CEO D5`)
- Finding #2 (`ENG-QUAL-1` 5 shared helpers `SC-1, SC-2, SC-3, SC-5, SC-6`): **accepted** (`Eng D4`, Option A)
- Finding #3 (`restore_table_row` `row_data.keys()` regex + PK-only `DO NOTHING`): **accepted** (exact prior `CEO D5`)
- Finding #4 (`dataclasses.replace(spec)` & `errors.py` `array.items` / leaf `retry_example`): **accepted** (exact prior `CEO D5`, `CEO D6`)
- Finding #5 (`README.md` update in `T8`): **accepted** (exact prior `CEO D6`)

### Eng Section 3: Test Review (`Steps 1–5`)

- **Detected Test Frameworks:** Python `pytest>=8.3.0` + `httpx` / FastAPI `TestClient` (`PYTHONPATH=src uv run --python 3.12 pytest`, `ruff check`, `mypy --strict`); TypeScript Node 22 `--experimental-strip-types` + `node:assert/strict` (`cd typescript && npm test`).
- **QA Test Plan Artifact Written:** `/Users/justinmafie/.gstack/projects/justinmafie/justinmafie-copilot-vscode-mpgdueco-6p31-eng-review-test-plan-20261126-035630.md` (15 `Value:` cards across 7 Edge Cases and 8 Critical Paths; `Tests to Retire: none`).

#### Combined Codepath & User Flow Coverage Diagram
```text
CODE PATHS                                                                 USER FLOWS
[+] src/agent_native_sdk/__init__.py (+ python/ mirror)                    [+] Multi-Step Agent Workflow & Self-Healing
  ├── [★   TESTED] healthcheck() export — tests/test_smoke.py:20             ├── [★★★ TESTED] 10-task CRM: discover -> dry-run -> 422/409 heal
  └── [GAP]        telemetry/rpc/openapi __all__ parity (T5-T7)              │                -> commit -> LIFO tx rollback — tests/test_smoke.py:208
[+] src/agent_native_sdk/store.py (T1, T2, T3)                               └── [GAP] [→E2E] require_dry_run lifecycle: 428 -> dry-run -> live 2xx
  ├── _init_schema() & SQLite connection                                                      consumes -> 2nd live 428 -> key replay 200 (T2)
  │   ├── [★★  TESTED] Fresh :memory: schema init — tests/test_smoke.py:166
  │   └── [GAP]        v0->v2 table-rebuild + WAL/busy_timeout (T1, T2)    [+] Concurrency & Lease Recovery Flows
  ├── compute_request_fingerprint(), get() & save()                          ├── [GAP] [→E2E] Concurrent in-process coroutines w/ same
  │   ├── [★★★ TESTED] Single-tenant save/get/mismatch — test_smoke.py:178   │                (org_id, Idempotency-Key): 1 run + 200 replay (T2)
  │   ├── [GAP]        org_id scoping (blank->"default") & UNIQUE (T1)       └── [GAP] [→E2E] Cross-worker active IN_FLIGHT (409) vs expired
  │   └── [GAP]        lease_token IN_FLIGHT + reclaim + 4xx abort (T2)                       lease_token (>=60s) retry recovery (T2)
  ├── agent_dry_run_approvals table
  │   └── [GAP]        (org_id, fp) TTL=900s claim/restore & clear() (T2)  [+] Partial Rollback Failure Flows
  └── get_transaction_records() / list_active_records_lifo()                 └── [GAP] [→E2E] Step k rollback_fn raises: steps 1..k-1 marked
      ├── [★★  TESTED] LIFO query & mark_rolled_back — test_smoke.py:203,209                  rolled_back=1, HTTP 500 partial_failure, retry k..N (T2)
      └── [GAP]        status="COMMITTED" filter + batch mark (T1, T2)
[+] src/agent_native_sdk/errors.py & demo_crm.py (T3)                      [+] Multi-Tenant Security Isolation
  ├── build_validation_error_response()                                      └── [GAP] [→E2E] Cross-tenant org_a vs org_b same key, dry-run,
  │   ├── [★★★ TESTED] Flat enum/range hints & retry_example — :66                            diagnostics & rollback isolation (T1, T4, T5)
  │   └── [GAP]        Nested Pydantic loc + array.items hints (T3)
  └── CRMDatabase.restore_table_row() / get_row()                          [+] Protocol & Zero-Decorator Onboarding Flows
      └── [GAP]        SQL table/col/row_data regex allowlist (T3)           ├── [GAP] [→E2E] MCP JSON-RPC 2.0: initialize -> notifications/* (202)
[+] src/agent_native_sdk/sdk.py (T1, T2, T3)                                 │                -> tools/list -> tools/call 4xx->200 heal (T6)
  ├── _agent_native_middleware() body, query/path & converter merge          └── [GAP] [→E2E] Zero-decorator OpenAPI: import_openapi_routes() ->
  │   ├── [★★★ TESTED] Valid JSON + bad syntax 400 + 422 — :66,85                             DELETE {id:int} 428 -> dry-run -> 204 & replay (T7)
  │   ├── [GAP]        Non-UTF8 bytes & non-dict JSON [] -> 400 (T3)
  │   └── [GAP]        URL path_params > body + {id:int} converters (T3)
  ├── _execute_dry_run() & live gate ordering
  │   ├── [★★★ TESTED] Default/custom dry_run + 400 + 428 — :113,219
  │   ├── [GAP]        Query/path TypeAdapter dry-run + replay before 428
  │   ├── [GAP]        409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK (T1)
  │   └── [GAP]        Rescue Exception -> 500 DRY_RUN/SNAPSHOT/INTERNAL (T2)
  ├── Response fidelity, refresh_routes() & manifests
  │   ├── [★★  TESTED] /llms.txt & /mcp/tools.json — test_smoke.py:24
  │   ├── [GAP]        Starlette Response raw_headers, 204 & background (T3)
  │   └── [GAP]        Zero-action cache flag + new manifest urls (T1,T3,T5,T6)
  └── rollback() / rollback_transaction() / rollback_all()
      ├── [★★  TESTED] Happy-path single/tx/all — test_smoke.py:159,203,209
      ├── [GAP]        enable_global_rollback=False -> 403 + 409 IN_FLIGHT (T1,T2)
      └── [GAP]        Rescue rollback_fn Exception -> HTTP 500 partial_failure (T2)
[+] src/agent_native_sdk/telemetry.py (T5 — new)
  ├── [GAP]        JSON log w/ traceparent/trace_id + FIFO bounds (T5)
  ├── [GAP]        X-Agent-Action/Dry-Run/Tx-Id on all 2xx/4xx/5xx (T5)
  └── [GAP]        GET /mcp/diagnostics & 4xx->2xx self_healed_count (T5)
[+] src/agent_native_sdk/rpc.py (T6 — new)
  ├── [GAP]        POST /mcp/rpc methods + 202 + -32700..-32602 (T6)
  └── [GAP]        tools/call query_params split, URL quote & hdr>_meta (T6)
[+] src/agent_native_sdk/openapi.py (T7 — new)
  ├── [GAP]        import_openapi_routes() flags, Annotated skip & filters (T7)
  └── [GAP]        Multi-method disambiguation & refresh persistence (T7)
[+] typescript/src/index.ts (T4)
  ├── [★★  TESTED] execute() 422/dryRun/live/replay/txRb — sdk.test.ts:53
  ├── [★   TESTED] generateLlmsTxt() smoke check — sdk.test.ts:80
  ├── [GAP]        orgId isolation, sorted SHA-256 & 409 mismatch/rb (T4)
  └── [GAP]        requireDryRun 428, keyless consume, 404, FIFO & mcp (T4)

LLM / Eval integration:
  ├── [★★★ TESTED] 10-task CRM token (-62.29%) & retry (-87.88%) benchmark — src/agent_native_sdk/eval_harness.py:45
  └── [GAP] [→EVAL] Expanded /llms.txt, /mcp/tools.json & /mcp/rpc surface maintains 100% completion & >=50% token/retry reduction

COVERAGE: 11/47 paths tested (23%)  |  Code paths: 9/37 (24%)  |  User flows: 2/10 (20%)
QUALITY: ★★★:6 ★★:5 ★:2  |  GAPS: 34 (7 E2E, 1 eval)
```
Legend: `★★★` behavior + edge + error | `★★` happy path | `★` smoke check | `[→E2E]` = integration test | `[→EVAL]` = LLM/schema eval

#### Calibrated Test Findings & Regression Guards
1. `[CRITICAL] (confidence: 10/10) tests/test_smoke.py:203-205 — test_idempotency_replay_and_conflict_detection calls POST /mcp/rollback-all expecting 200, which flips to 403 GLOBAL_ROLLBACK_DISABLED under REM-1` (Quote: `rb = client.post("/mcp/rollback-all"); assert rb.status_code == 200`). -> Update `:203` to assert `403` on default `/mcp/rollback-all`, verify `POST /mcp/rollback/idem_500` restores `c_500 is None`, and add opt-in `enable_global_rollback=True` test (`EC-1`, `CEO D3`).
2. `[CRITICAL] (confidence: 10/10) src/agent_native_sdk/eval_harness.py:248-262 — task_09_archive_contact_with_reassignment retries the same Idempotency-Key (idem_crm_09) immediately after a 409 domain error` (Quote: `if live_resp.status_code >= 400: ... live_resp = client.request(method, path, json=active_payload, headers=headers)`). -> Enforces aborting `IN_FLIGHT` lease + restoring dry-run claim on `status_code >= 400` as well as uncaught exceptions (`CP-3`, `CEO D4` / `Eng D3`).
3. `[INFORMATIONAL] (confidence: 9/10) tests/test_smoke.py & typescript/test/sdk.test.ts — 34 planned assertions across CP-1..CP-8 and EC-1..EC-7 (including shared-contract tests for SC-1..SC-6 and expanded /llms.txt eval bar) mapped in QA Test Plan Artifact` (Quote: `COVERAGE: 11/47 paths tested (23%) | GAPS: 34 (7 E2E, 1 eval)`). -> All 34 gaps carried forward under `CEO D3..D6` and `Eng D2..D4`.

Dispositions (Section 3 Test Review):
- Finding #1 (`test_smoke.py:203` `403` + opt-in global rollback regression guard): **accepted** (exact prior `CEO D3`)
- Finding #2 (`4xx` `IN_FLIGHT` cleanup regression guard on same-key retry): **accepted** (exact prior `CEO D4`, `Eng D3`)
- Finding #3 (`CP-1..CP-8` & `EC-1..EC-7` suites + `eval_harness.py` threshold gate): **accepted** (exact prior `CEO D3..D6`, `Eng D2..D4`)

### Eng Section 4: Performance Review & Measured Perf Table

#### Measured Baseline Performance (`perf-table`)

| Workload | Machine / Runtime | Dataset / Scale | N | p50 / Median | p95 | Reproduced on `main`? |
|---|---|---|---|---|---|---|
| 10-task Demo CRM E2E (`eval_harness.py`) | Darwin arm64, Python 3.12.11, SQLite `:memory:` | 10 tasks (21 HTTP requests + 10-step LIFO tx rollback) | 7 runs | `32.58 ms` (`1.55 ms/req`) | `38.40 ms` | Yes (`36.96 ms` prior run) |
| `httpx.ASGITransport` loopback (`POST /mcp/rpc` model) | Darwin arm64, Python 3.12.11, shared `AsyncClient` | 50 sequential in-memory ASGI calls | 50 calls | `0.67 ms/call` (`33.73 ms` total) | `0.91 ms/call` | Yes |

#### Calibrated Performance Findings
1. `[CRITICAL] (confidence: 9/10) CEO_REVIEW_PLAN.md:231, 233, 328 — Per-request SQLite DELETE TTL pruning acquires single-writer WAL locks on reads and runs O(N) table scans (~8-15ms at 90,000 rows), per-RPC httpx.AsyncClient instantiation burns ~0.8-2.5ms SSL/pool setup per tools/call (40-125% CPU at 500 req/s), and synchronous busy_timeout=5000 without PRAGMA synchronous=NORMAL stalls the asyncio event loop up to 5,000ms` (Quote: `_dry_run_approvals RAM leak eliminated via agent_dry_run_approvals SQLite table with TTL pruning (T2)`; `PRAGMA journal_mode=WAL + PRAGMA busy_timeout=5000`; `POST /mcp/rpc JSON-RPC 2.0 via httpx.ASGITransport`). -> Pending decision `R4` (`ENG-PERF-1`, `D5`).
2. `[INFORMATIONAL] (confidence: 9/10) CEO_REVIEW_PLAN.md:233 & src/agent_native_sdk/sdk.py:428-436 — Index order (org_id, status, transaction_id, rolled_back, seq DESC) forces temp B-tree scans on list_active_records_lifo(org_id) (reorder to (org_id, status, rolled_back, transaction_id, seq DESC)), mark_rolled_back_batch needs 500-key chunking (<32,766 bind limit), and _match_action O(R) linear scan drops to O(1) for static routes via dict[(method, path), ActionSpec]` (Quote: `idx_agent_org_tx_seq ON agent_idempotency_records(org_id, status, transaction_id, rolled_back, seq DESC)`). -> Included in `R4` (`ENG-PERF-1`, `D5`).

Dispositions (Section 4 Performance):
- Finding #1 (`ENG-PERF-1` inline TTL reads + `60s` write-throttled pruning, `PRAGMA synchronous=NORMAL` + `busy_timeout=1000` ms, shared RPC `AsyncClient`): **accepted** (`Eng D5`, Option A)
- Finding #2 (`idx_agent_org_tx_seq` `(org_id, status, rolled_back, transaction_id, seq DESC)` order, `500`-key batch chunks, `O(1)` static route dict): **accepted** (`Eng D5`, Option A)

## Decision ledger

### R1: ENG-ARCH-1 — Validate query/path params on dry-run, support Starlette path converters, and preserve empty 204 replays
Finding: #1, CRITICAL, confidence 10/10, `src/agent_native_sdk/sdk.py:36,155-174,247-251`, Eng Review Section 1 Architecture Auditor
Plan baseline: `REM-3` (`CEO D5`) switches live `2xx` responses to `starlette.responses.Response`, and `EXP-1` (`CEO D6`) adds `openapi.py` (`import_openapi_routes` with `DELETE -> require_dry_run=True`); query/path `TypeAdapter` validation before `is_dry_run`, Starlette `{id:int}`/`{path:path}` converters, and `204` empty-body idempotent replay were unspecified.
Runtime evidence: Empirically reproduced against FastAPI `0.165.0` / Starlette `1.10.0`: (1) `DELETE /items/123` missing required query param returns `200 DryRunPreview(would_succeed=True)` on `X-Dry-Run: true` then `422` live; (2) `@app.delete("/items/{item_id:int}")` produces unmatchable regex `^/items/{item_id:int}$` (`_match_action -> None`), bypassing `428 DRY_RUN_REQUIRED`; (3) `204 No Content` replay via `JSONResponse` emits `b'{"raw":""}'`, violating RFC 9110 §15.3.5 and crashing `h11`.
Comparison grid:

| Choice | Current | A | B |
|---|---|---|---|
| CEO D3..D6 baseline scope (`REM-1..EXP-1`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) |
| Module structure (`plan-eng-review-structure`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) |
| `R1` (`ENG-ARCH-1`): Dry-run query/path validation, Starlette path converters & `204` replay | body-only dry-run, `{name}`-only regex, `JSONResponse` replay (`sdk.py:36,155,247`) | Validate typed query/path params via `TypeAdapter` before `is_dry_run`, compile `route.path_format` + `param_convertors` (`{id:int}`, `{p:path}`), and store `response_media_type`/raw empty body so `204`/non-JSON replays return `starlette.responses.Response` (+ unit/E2E tests) | Keep body-only dry-run validation, `{name}`-only regex, and `JSONResponse` replay unchanged |
| `R2` (`ENG-ARCH-2`): Lease-token fencing & atomic dry-run/rollback concurrency | unspecified, pending | unspecified, pending | unspecified, pending |
| `R3` (`ENG-QUAL-1`): Shared-code helpers & single `import_openapi_routes` surface | unspecified, pending | unspecified, pending | unspecified, pending |
| `R4` (`ENG-PERF-1`): Inline SQLite TTL reads, `synchronous=NORMAL`, shared `AsyncClient` & index order | unspecified, pending | unspecified, pending | unspecified, pending |

Question D2:
D2 — Validate query/path params on dry-run, support path converters, and fix 204 empty-body replay (ENG-ARCH-1)
Project/branch/task: agent-native-sdk on branch copilot/vscode-mpgdueco-6p31 (Section 1 Architecture Review of CEO_REVIEW_PLAN.md)
ELI10: Three edge cases break non-trivial web routes today: (1) dry-run previews only check JSON request bodies and skip URL path/query rules, returning a false "would succeed" preview on invalid inputs; (2) typed URL patterns like /items/{id:int} fail to match our route regex, silently bypassing the dry-run safety gate on imported DELETE routes; and (3) replaying an idempotent (safe-to-retry) 204 No Content response sends a 10-byte JSON body that crashes strict HTTP servers. Fixing all three makes every FastAPI route behave identically in dry-run, live, and replay modes.
Stakes if we pick wrong: Imported DELETE routes with typed path parameters bypass dry-run protection completely, agents cache bogus dry-run approvals for invalid query strings, and 204 DELETE replays crash Uvicorn in production.
Recommendation: A because complete route-matching, dry-run parameter validation, and RFC-compliant 204 replay cost ~8 minutes in CC and close three empirically reproduced bugs.
Completeness: A=10/10, B=3/10
Pros / cons:
A) (Recommended) Full route, converter & 204 replay fix (recommended) (human: ~2h / CC: ~8 min)
  ✅ Validates typed query and path params during X-Dry-Run via TypeAdapter and supports Starlette {id:int}/{path:path} converters.
  ✅ Stores response media_type and replays 204 No Content or empty bodies cleanly via Starlette Response without crashing Uvicorn h11.
  ❌ Adds ~35 lines of route-converter and TypeAdapter validation helpers across sdk.py and store.py.
B) Keep body-only dry-run & JSON replay (human: 0m / CC: 0m)
  ✅ Zero additional changes to sdk.py route matching, dry-run validation, or store.py replay serialization.
  ✅ Sufficient only when every route uses untyped string path params, JSON bodies, and 200 JSON responses.
  ❌ Imported DELETE routes with {id:int} converters bypass require_dry_run=True, missing query params pass dry-run with false 200s, and 204 replays crash h11.
Net: Spending ~8 minutes of CC implementation to make query/path dry-runs, typed URL converters, and 204 DELETE replays spec-compliant across @agent_action and OpenAPI-imported routes.
Header: Route & Replay Fidelity
Options:
A) (Recommended) Full route, converter & 204 replay fix (recommended)
  ✅ Validates typed query and path params during X-Dry-Run via TypeAdapter and supports Starlette {id:int}/{path:path} converters.
  ✅ Stores response media_type and replays 204 No Content or empty bodies cleanly via Starlette Response without crashing Uvicorn h11.
  ❌ Adds ~35 lines of route-converter and TypeAdapter validation helpers across sdk.py and store.py.
B) Keep body-only dry-run & JSON replay
  ✅ Zero additional changes to sdk.py route matching, dry-run validation, or store.py replay serialization.
  ✅ Sufficient only when every route uses untyped string path params, JSON bodies, and 200 JSON responses.
  ❌ Imported DELETE routes with {id:int} converters bypass require_dry_run=True, missing query params pass dry-run with false 200s, and 204 replays crash h11.

State: approved
Actual answer: A) (Recommended) Full route, converter & 204 replay fix (recommended) (Eng D2)
Accepted scope: Validate typed query/path params via TypeAdapter before is_dry_run, compile route.path_format + param_convertors ({id:int}, {p:path}), and store response_media_type/raw empty body so 204/non-JSON replays return starlette.responses.Response (+ unit/E2E tests)
History: Prior state pending (unanswered) before Eng D2.

### R2: ENG-ARCH-2 — Lease-token fencing on IN_FLIGHT records, atomic dry-run reservation, and per-tenant rollback locking
Finding: #2, CRITICAL, confidence 9/10, `CEO_REVIEW_PLAN.md:124-126,142-143` & `src/agent_native_sdk/store.py:162-246`, Eng Review Section 1 Architecture Auditor
Plan baseline: `REM-2` (`CEO D4`) approved `IN_FLIGHT` leases (`in_flight_ttl_seconds=60.0`), single-use `agent_dry_run_approvals` (`dry_run_ttl_seconds=900.0`) consumed on `2xx`, and `status='COMMITTED'` LIFO rollbacks; `lease_token` fencing, atomic pre-handler dry-run claim/restore, and per-tenant rollback locking were unspecified.
Runtime evidence: Static trace of `sdk.py:191-294` + `CEO_REVIEW_PLAN.md:124-143`: (1) unfenced `DELETE`/`UPDATE` in `finally` after `>60s` handler stall deletes or overwrites a record reclaimed by a second worker; (2) two concurrent keyless mutations pass `428` check before either `await call_next` deletes the approval; (3) two concurrent `rollback_transaction()` calls read the same `rolled_back=0` rows before `mark_rolled_back_batch` commits.
Comparison grid:

| Choice | Current | A | B |
|---|---|---|---|
| CEO D3..D6 baseline scope (`REM-1..EXP-1`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) |
| Module structure (`plan-eng-review-structure`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) |
| `R1` (`ENG-ARCH-1`): Dry-run query/path validation, Starlette path converters & `204` replay | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) |
| `R2` (`ENG-ARCH-2`): Lease-token fencing & atomic dry-run/rollback concurrency | unfenced `IN_FLIGHT` expiry, post-handler dry-run delete, unlocked rollback (`CEO_REVIEW_PLAN.md:124-143`) | Add `lease_token` (`uuid4`) check on `IN_FLIGHT` commit/abort, atomically claim single-use dry-run approval inside `BEGIN IMMEDIATE` (restoring on `>=400`/exception abort), and serialize rollbacks per `org_id` via ref-counted `asyncio.Lock` (+ concurrency tests) | Keep unfenced 60s `IN_FLIGHT` expiry, post-handler dry-run delete, and unlocked rollback |
| `R3` (`ENG-QUAL-1`): Shared-code helpers & single `import_openapi_routes` surface | unspecified, pending | unspecified, pending | unspecified, pending |
| `R4` (`ENG-PERF-1`): Inline SQLite TTL reads, `synchronous=NORMAL`, shared `AsyncClient` & index order | unspecified, pending | unspecified, pending | unspecified, pending |

Question D3:
D3 — Add lease_token fencing, atomic dry-run reservation, and rollback locking (ENG-ARCH-2)
Project/branch/task: agent-native-sdk on branch copilot/vscode-mpgdueco-6p31 (Section 1 Architecture Review of CEO_REVIEW_PLAN.md)
ELI10: Under heavy parallel agent traffic, three timing races can still slip past a simple 60-second in-flight lock: (1) if Worker A stalls past 60 seconds and Worker B reclaims the lock, Worker A waking up can accidentally delete or overwrite Worker B's finished result unless each lock holds a unique claim token; (2) two keyless calls arriving at the exact same millisecond can both pass the dry-run check before either finishes and deletes the single-use approval; and (3) two simultaneous rollback calls on the same workflow can run undo callbacks twice. Adding a unique lease token, reserving the dry-run approval atomically at request start (putting it back on error), and locking per-tenant rollbacks closes all three races.
Stakes if we pick wrong: A single slow database query past 60 seconds can corrupt another worker's idempotency record, parallel keyless calls can execute a destructive action twice from one preview, and duplicate rollback clicks can double-undo state.
Recommendation: A because ~10 minutes in CC eliminates all three time-of-check-to-time-of-use concurrency bugs with zero new external dependencies.
Completeness: A=10/10, B=6/10
Pros / cons:
A) (Recommended) Add lease_token fencing, atomic dry-run claim & rollback lock (recommended) (human: ~3h / CC: ~10 min)
  ✅ Guards every IN_FLIGHT commit and abort with a uuid4 lease_token so a stalled worker can never clobber a reclaimed record.
  ✅ Atomically claims single-use dry-run approvals inside BEGIN IMMEDIATE (restoring on >=400/error) and serializes per-tenant rollbacks.
  ❌ Adds 1 column (lease_token TEXT) to the v2 SQLite schema and ~30 lines of lock/restore logic in store.py and sdk.py.
B) Keep unfenced 60s IN_FLIGHT & post-handler dry-run delete (human: 0m / CC: 0m)
  ✅ Keeps store.py schema and sdk.py middleware slightly smaller by relying on normal <60s handler durations.
  ✅ Safe under sequential single-agent requests where keyless mutations and rollbacks never overlap.
  ❌ Leaves multi-worker deployments exposed to stalled-worker overwrites, concurrent keyless dry-run double-spends, and duplicate rollback execution.
Net: Trading 1 extra SQLite column and ~30 lines of stdlib lock fencing (~10 min CC) to guarantee single-execution and single-rollback semantics under parallel load.
Header: Concurrency & Lease Fencing
Options:
A) (Recommended) Add lease_token fencing, atomic dry-run claim & rollback lock (recommended)
  ✅ Guards every IN_FLIGHT commit and abort with a uuid4 lease_token so a stalled worker can never clobber a reclaimed record.
  ✅ Atomically claims single-use dry-run approvals inside BEGIN IMMEDIATE (restoring on >=400/error) and serializes per-tenant rollbacks.
  ❌ Adds 1 column (lease_token TEXT) to the v2 SQLite schema and ~30 lines of lock/restore logic in store.py and sdk.py.
B) Keep unfenced 60s IN_FLIGHT & post-handler dry-run delete
  ✅ Keeps store.py schema and sdk.py middleware slightly smaller by relying on normal <60s handler durations.
  ✅ Safe under sequential single-agent requests where keyless mutations and rollbacks never overlap.
  ❌ Leaves multi-worker deployments exposed to stalled-worker overwrites, concurrent keyless dry-run double-spends, and duplicate rollback execution.

State: approved
Actual answer: A) (Recommended) Add lease_token fencing, atomic dry-run claim & rollback lock (recommended) (Eng D3)
Accepted scope: Add lease_token (uuid4) check on IN_FLIGHT commit/abort, atomically claim single-use dry-run approval inside BEGIN IMMEDIATE (restoring on >=400/exception abort), and serialize rollbacks per org_id via ref-counted asyncio.Lock (+ concurrency tests)
History: Prior state pending (unanswered) before Eng D3.

### R3: ENG-QUAL-1 — Extract 5 rubric-verified shared helpers across Python and TypeScript
Finding: Section 2 #2, CRITICAL, confidence 9/10, `src/agent_native_sdk/sdk.py:84-295`, `store.py:86-246`, `typescript/src/index.ts:83-205`, Eng Review Section 2 Code Quality Auditor
Plan baseline: `REM-3` (`CEO D5`) approved `CC <= 5` decomposition across `store.py` and `sdk.py` plus TS parity (`T4`), without approving specific cross-caller helper extractions (`SC-1, SC-2, SC-3, SC-5, SC-6`).
Runtime evidence: Verified 288 lines of duplicated/planned caller logic across 15+ call sites (`sdk.py:95-102` == `175-182`, `store.py:89-157` 3x `SELECT`, `sdk.py:478-539` 3x rollback loop, JS `Map.set` preserving stale insertion order on key overwrite).
Comparison grid:

| Choice | Current | A | B |
|---|---|---|---|
| CEO D3..D6 baseline scope (`REM-1..EXP-1`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) |
| Module structure (`plan-eng-review-structure`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) |
| `R1` (`ENG-ARCH-1`): Dry-run query/path validation, Starlette path converters & `204` replay | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) |
| `R2` (`ENG-ARCH-2`): Lease-token fencing & atomic dry-run/rollback concurrency | `lease_token` fencing, atomic dry-run claim/restore, per-`org_id` rollback lock, approved (`Eng D3`) | `lease_token` fencing, atomic dry-run claim/restore, per-`org_id` rollback lock, approved (`Eng D3`) | `lease_token` fencing, atomic dry-run claim/restore, per-`org_id` rollback lock, approved (`Eng D3`) |
| `R3` (`ENG-QUAL-1`): Shared-code helpers (`SC-1, SC-2, SC-3, SC-5, SC-6`) | inline per-caller `org_id` strip, error/header builders, 3x rollback loops, 3x SQL `SELECT`s, inline TS `Map` eviction | Extract `normalize_org_id` (`models.py`), `build_action_error_response` + `_finalize_action_response` (`errors.py`/`sdk.py`), `_execute_rollback_batch` + `_rollback_http_response` (`sdk.py`), `_RECORD_SELECT_SQL` + `_fetch_records` (`store.py`), and `compositeTenantKey` + `setBoundedFifo` (`index.ts`) (`+141` impl / `+165` total lines saved, + shared-contract tests) | Keep inline per-caller logic across `sdk.py`, `store.py`, and `typescript/src/index.ts` |
| `R4` (`ENG-PERF-1`): Inline SQLite TTL reads, `synchronous=NORMAL`, shared `AsyncClient` & index order | unspecified, pending | unspecified, pending | unspecified, pending |

Question D4:
D4 — Extract 5 shared internal helpers across Python and TypeScript (ENG-QUAL-1)
Project/branch/task: agent-native-sdk on branch copilot/vscode-mpgdueco-6p31 (Section 2 Code Quality Review of CEO_REVIEW_PLAN.md)
ELI10: Right now, several identical rules are repeated across multiple endpoints: cleaning up blank organization headers, attaching agent tracking headers to error and success responses, running multi-step rollbacks in reverse order, selecting the 15 database columns for saved requests, and evicting the oldest entry in TypeScript memory caches without accidentally dropping a freshly renewed key. Extracting five tiny internal helpers puts each rule in one tested place and saves 141 lines of duplicate code while keeping our 5-branch function limit easy to satisfy.
Stakes if we pick wrong: Repeating tenant header cleanup, response headers, rollback loops, and cache eviction in 15+ call sites makes one missed branch silently leak tenant data, drop telemetry headers on 4xx errors, or evict fresh dry-run approvals.
Recommendation: A because all 5 helpers have 2 to 8 verified first-party callers, save +141 implementation lines (+165 total with tests), and prevent drift across security and rollback boundaries.
Completeness: A=10/10, B=6/10
Pros / cons:
A) (Recommended) Extract all 5 rubric-verified shared helpers (+141 impl lines saved) (recommended) (human: ~2h / CC: ~8 min)
  ✅ Centralizes normalize_org_id, _finalize_action_response, _execute_rollback_batch, _fetch_records, and TS setBoundedFifo (+141 impl lines saved).
  ✅ Guarantees identical X-Org-Id normalization, X-Agent-* headers, HTTP 500 partial_failure rollbacks, and renewal-safe FIFO eviction everywhere.
  ❌ Introduces 5 small internal helper functions that shared-contract unit tests must cover explicitly.
B) Keep inline per-caller logic across sdk.py, store.py, and index.ts (human: 0m / CC: 0m)
  ✅ Avoids jumping to helper functions when reading individual route or store methods top-to-bottom.
  ✅ Requires zero cross-caller helper signatures between models.py, errors.py, store.py, and sdk.py.
  ❌ Leaves +141 lines of duplicated SQL projections, rollback rescue loops, and Map eviction code that push callers against the CC <= 5 cap.
Net: Extracting 5 small internal helpers (~8 min CC) removes 141 lines of error-prone duplication across tenant, header, rollback, SQL, and cache boundaries.
Header: Shared Helper Extractions
Options:
A) (Recommended) Extract all 5 rubric-verified shared helpers (+141 impl lines saved) (recommended)
  ✅ Centralizes normalize_org_id, _finalize_action_response, _execute_rollback_batch, _fetch_records, and TS setBoundedFifo (+141 impl lines saved).
  ✅ Guarantees identical X-Org-Id normalization, X-Agent-* headers, HTTP 500 partial_failure rollbacks, and renewal-safe FIFO eviction everywhere.
  ❌ Introduces 5 small internal helper functions that shared-contract unit tests must cover explicitly.
B) Keep inline per-caller logic across sdk.py, store.py, and index.ts
  ✅ Avoids jumping to helper functions when reading individual route or store methods top-to-bottom.
  ✅ Requires zero cross-caller helper signatures between models.py, errors.py, store.py, and sdk.py.
  ❌ Leaves +141 lines of duplicated SQL projections, rollback rescue loops, and Map eviction code that push callers against the CC <= 5 cap.

State: approved
Actual answer: A) (Recommended) Extract all 5 rubric-verified shared helpers (+141 impl lines saved) (recommended) (Eng D4)
Accepted scope: Extract normalize_org_id (models.py), build_action_error_response + _finalize_action_response (errors.py/sdk.py), _execute_rollback_batch + _rollback_http_response (sdk.py), _RECORD_SELECT_SQL + _fetch_records (store.py), and compositeTenantKey + setBoundedFifo (typescript/src/index.ts) (+141 impl / +165 total lines saved, + shared-contract tests)
History: Prior state pending (unanswered) before Eng D4.

### R4: ENG-PERF-1 — Inline SQLite TTL reads, WAL synchronous=NORMAL (1000ms), shared RPC AsyncClient, and covering index order
Finding: Section 4 #1 & #2, CRITICAL, confidence 9/10, `CEO_REVIEW_PLAN.md:16,231-234,328,344` & `src/agent_native_sdk/sdk.py:428-436`, Eng Review Section 4 Performance Auditor
Plan baseline: `REM-2` (`CEO D4`) approved SQLite `agent_dry_run_approvals` TTL pruning + `WAL` + `busy_timeout=5000` + `idx_agent_org_tx_seq(org_id, status, transaction_id, rolled_back, seq DESC)`, and `EXP-1` (`CEO D6`) approved `POST /mcp/rpc` via `httpx.ASGITransport`.
Runtime evidence: At `100 dry-runs/s × 900s = 90,000 rows`, per-read `DELETE` pruning serializes WAL readers and scans `90,000` unindexed rows; per-call `httpx.AsyncClient` adds `~0.8-2.5 ms` SSL/pool overhead vs `0.67 ms/call` measured shared-client loopback (`N=50`); synchronous `busy_timeout=5000` blocks the Uvicorn event loop up to `5.0 s`; and `transaction_id` before `rolled_back` in `idx_agent_org_tx_seq` misses `list_active_records_lifo(org_id)`.
Comparison grid:

| Choice | Current | A | B |
|---|---|---|---|
| CEO D3..D6 baseline scope (`REM-1..EXP-1`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) | approved (`CEO D3..D6`) |
| Module structure (`plan-eng-review-structure`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) | Original arrangement (18 files, 3 new Python modules), approved (`Eng D1`) |
| `R1` (`ENG-ARCH-1`): Dry-run query/path validation, Starlette path converters & `204` replay | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) | TypeAdapter query/path dry-run, `route.path_format` converters, raw `204` replay, approved (`Eng D2`) |
| `R2` (`ENG-ARCH-2`): Lease-token fencing & atomic dry-run/rollback concurrency | `lease_token` fencing, atomic dry-run claim/restore, per-`org_id` rollback lock, approved (`Eng D3`) | `lease_token` fencing, atomic dry-run claim/restore, per-`org_id` rollback lock, approved (`Eng D3`) | `lease_token` fencing, atomic dry-run claim/restore, per-`org_id` rollback lock, approved (`Eng D3`) |
| `R3` (`ENG-QUAL-1`): Shared-code helpers (`SC-1, SC-2, SC-3, SC-5, SC-6`) | 5 shared helpers extracted (`+141` impl lines saved), approved (`Eng D4`) | 5 shared helpers extracted (`+141` impl lines saved), approved (`Eng D4`) | 5 shared helpers extracted (`+141` impl lines saved), approved (`Eng D4`) |
| `R4` (`ENG-PERF-1`): SQLite TTL/WAL tuning, shared RPC `AsyncClient` & index/route lookup | unindexed per-call TTL `DELETE`, `busy_timeout=5000` ms (`synchronous=FULL`), per-RPC `AsyncClient`, `(org_id, status, transaction_id, rolled_back, seq DESC)` index, `O(R)` route scan | Check `expires_at > now` inline on reads + `idx_dry_run_expires` + write-throttled `DELETE` every `60.0 s`; set `PRAGMA synchronous=NORMAL` + `busy_timeout=1000` ms; cache 1 shared `httpx.AsyncClient` on `AgentNativeSDK` (closed in `sdk.close()`); reorder index to `(org_id, status, rolled_back, transaction_id, seq DESC)` + `500`-key batch chunks + `O(1)` static route dict | Keep per-call TTL deletes, `busy_timeout=5000` ms, per-RPC `AsyncClient`, and current index/route scan |

Question D5:
D5 — Optimize SQLite WAL locks, TTL pruning, RPC client reuse, and index order (ENG-PERF-1)
Project/branch/task: agent-native-sdk on branch copilot/vscode-mpgdueco-6p31 (Section 4 Performance Review of CEO_REVIEW_PLAN.md)
ELI10: Four bottlenecks in the current plan slow down high-traffic servers: (1) deleting expired dry-run rows on every read forces all database readers to wait in a single-file write line across up to 90,000 rows; (2) spinning up a fresh internal HTTP client on every MCP JSON-RPC tool call wastes ~1 to 2 milliseconds of SSL setup per call; (3) a 5,000-millisecond SQLite lock wait with full disk syncs can freeze a web worker's entire async loop for 5 seconds; and (4) putting the workflow ID ahead of the undo status in the database index forces full scans on tenant-wide rollbacks. Filtering expiry inline on reads (pruning on writes every 60 seconds), reusing one internal client, setting standard WAL sync mode with a 1,000ms busy timeout, and reordering the index plus an instant static-route table fixes all four.
Stakes if we pick wrong: Under 100+ requests/sec, read-only checks stall behind write locks, MCP JSON-RPC burns an entire CPU core on client allocation, and one contended write freezes discovery and diagnostics endpoints for 5 seconds.
Recommendation: A because ~10 minutes in CC removes write locks from the read path, cuts internal RPC overhead ~18x, bounds event-loop stalls to <=1,000ms, and makes both rollback queries O(log N).
Completeness: A=10/10, B=5/10
Pros / cons:
A) (Recommended) Apply inline TTL, synchronous=NORMAL (1000ms), shared AsyncClient & index order (recommended) (human: ~3h / CC: ~10 min)
  ✅ Checks expires_at > now inline on reads with idx_dry_run_expires and throttles DELETE pruning to writes once per 60s.
  ✅ Caches 1 shared AsyncClient (closed in sdk.close()), sets synchronous=NORMAL + busy_timeout=1000ms, reorders idx_agent_org_tx_seq, and adds O(1) static route lookup.
  ❌ Under an abrupt OS kernel panic (not process crash), SQLite WAL synchronous=NORMAL can roll back the final ~1ms frame vs synchronous=FULL.
B) Keep per-call TTL deletes, busy_timeout=5000ms, and per-RPC AsyncClient (human: 0m / CC: 0m)
  ✅ Avoids lifecycle management of a cached httpx.AsyncClient instance on AgentNativeSDK.close().
  ✅ Retains synchronous=FULL durability against host power-cord loss on local SQLite files.
  ❌ Serializes WAL readers behind O(N) TTL deletes, burns 40-125% CPU at 500 RPC/s, and risks 5,000ms asyncio event-loop freezes.
Net: Trading ~10 minutes of CC work and standard WAL synchronous=NORMAL durability to eliminate read-path write locks, 18x RPC client overhead, and 5-second event-loop stalls.
Header: SQLite WAL & RPC Perf
Options:
A) (Recommended) Apply inline TTL, synchronous=NORMAL (1000ms), shared AsyncClient & index order (recommended)
  ✅ Checks expires_at > now inline on reads with idx_dry_run_expires and throttles DELETE pruning to writes once per 60s.
  ✅ Caches 1 shared AsyncClient (closed in sdk.close()), sets synchronous=NORMAL + busy_timeout=1000ms, reorders idx_agent_org_tx_seq, and adds O(1) static route lookup.
  ❌ Under an abrupt OS kernel panic (not process crash), SQLite WAL synchronous=NORMAL can roll back the final ~1ms frame vs synchronous=FULL.
B) Keep per-call TTL deletes, busy_timeout=5000ms, and per-RPC AsyncClient
  ✅ Avoids lifecycle management of a cached httpx.AsyncClient instance on AgentNativeSDK.close().
  ✅ Retains synchronous=FULL durability against host power-cord loss on local SQLite files.
  ❌ Serializes WAL readers behind O(N) TTL deletes, burns 40-125% CPU at 500 RPC/s, and risks 5,000ms asyncio event-loop freezes.

State: approved
Actual answer: A) (Recommended) Apply inline TTL, synchronous=NORMAL (1000ms), shared AsyncClient & index order (recommended) (Eng D5)
Accepted scope: Check expires_at > now inline on reads + idx_dry_run_expires + write-throttled DELETE every 60.0s; set PRAGMA synchronous=NORMAL + busy_timeout=1000ms; cache 1 shared httpx.AsyncClient on AgentNativeSDK (closed in sdk.close()); reorder index to (org_id, status, rolled_back, transaction_id, seq DESC) + 500-key batch chunks + O(1) static route dict
History: Prior state pending (unanswered) before Eng D5.

`Approval readiness: PASS` (Checked rows: `PREREQ-OFFICE-HOURS` [`CEO D1`], `REM-1` [`CEO D3`], `REM-2` [`CEO D4`], `REM-3` [`CEO D5`], `EXP-1` [`CEO D6`], `Step 0B Structure` [`Eng D1`], `R1 / ENG-ARCH-1` [`Eng D2`], `R2 / ENG-ARCH-2` [`Eng D3`], `R3 / ENG-QUAL-1` [`Eng D4`], `R4 / ENG-PERF-1` [`Eng D5`])

### Outside Voice Status
- **Provider & Outcome:** `codex` (`plan-review`): `unavailable` (`gstack-codex-probe role-ready exec` exited 1 with `MODEL_UNUSABLE` on `gpt-6.2-astra`; native `Plan` subagent type and `TaskStop` are not offered in Antigravity host). Missing outside-voice coverage is non-blocking and logged as `unavailable` (no clean-review credit claimed).

### Eng Review: TODOS.md Updates
- Reused exact prior `CEO D3..D6` dispositions for all 5 deferred Phase 2/3 items (`Multi-Pod Redis/PostgreSQL Store Adapter`, `Live Next.js 15 + Turbopack Control Plane & Stripe Billing`, `AGENT_SDK_MODE Shadow Kill-Switch`, `Delight 4` `409` Payload Diff & `Delight 5` Dry-Run Rollback Preview, and `TypeScript HTTP/RPC Transport Adapter`); `T8` writes `TODOS.md` using canonical `TODOS-format.md` (`What`, `Why`, `Context`, `Effort`, `Priority`, `Depends on`). `0` new TODO proposals surfaced in Eng Review.

### Eng Review: NOT in scope
- **Multi-Pod Distributed Redis / PostgreSQL Store Adapter:** Deferred to Phase 2 (`TODOS.md`) so v0.1.x ships zero external daemon dependencies.
- **Live Next.js 15 + Turbopack Control Plane Web App & Stripe Billing:** Deferred to Phase 2/3 (`TODOS.md`); v0.1.x delivers `docs/designs/control-plane-ui-spec.md` (`T8`).
- **`AGENT_SDK_MODE` Shadow Flag, `Delight 4` (`409` Diff), `Delight 5` (`preview-rollback`), & TypeScript HTTP/RPC Adapter:** Deferred to Phase 2 (`TODOS.md`) to keep v0.1.x focused on core governance parity.
- **Automated PyPI / npm Registry Publish Workflows:** Deferred until Wave 3 design-partner release (`TASKS.md:14-16`).

### Eng Review: What already exists
- **Reused In-Repo Modules:** `src/agent_native_sdk/{sdk,store,errors,models,decorators,demo_crm,eval_harness}.py` and `typescript/src/index.ts`, plus Python stdlib (`sqlite3`, `hashlib`, `urllib.parse`, `logging`), installed `httpx.ASGITransport`, and `node:crypto`.
- **Accepted Shared-Code Extractions (`Eng D4` / `R3`):** `SC-1` `normalize_org_id` (`models.py`), `SC-2` `build_action_error_response` + `_finalize_action_response` (`errors.py`/`sdk.py`), `SC-3` `_execute_rollback_batch` + `_rollback_http_response` (`sdk.py`), `SC-5` `_RECORD_SELECT_SQL` + `_fetch_records` (`store.py`), and `SC-6` `compositeTenantKey` + renewal-safe `setBoundedFifo` (`typescript/src/index.ts`) — saving `+141` implementation lines (`+165` total lines including shared-contract tests). `SC-4` (`from agent_native_sdk import *` in `python/agent_native_sdk/__init__.py`) was rejected because it fails `ruff F403/F405` and `mypy --strict`; explicit exports + `EC-7` parity test are used instead.

### Eng Review: Fenced Concurrency & RPC Loopback Diagram
```text
  [HTTP Request / POST /mcp/rpc (shared AsyncClient -> ASGITransport)]
         |
         v
  [O(1) Static Dict / Converter Regex Match (route.path_format + param_convertors)]
         |
         v
  [UTF-8/JSON Object Check -> Body Pydantic + Query/Path TypeAdapter Validation -> **path_params Precedence]
         |
         +-- (X-Dry-Run: true) --> [_execute_dry_run] --> [INSERT/UPSERT agent_dry_run_approvals(org_id, fp, expires_at)]
         |                                                --> [200 DryRunPreview + _finalize_action_response]
         |
         +-- (Live Call) --------> [If Idempotency-Key: SELECT COMMITTED/ROLLED_BACK/IN_FLIGHT -> 200 Replay (Starlette Response) or 409]
                                      |
                                      v
                                   [Ref-Counted asyncio.Lock(org_id, key_or_fp) + BEGIN IMMEDIATE]
                                      |-- If require_dry_run: DELETE FROM agent_dry_run_approvals WHERE expires_at > now RETURNING 1 (else 428)
                                      |-- Reserve/Reclaim expired IN_FLIGHT row with fresh uuid4 lease_token (else 409 IN_FLIGHT)
                                      v
                                   [snapshot_fn + call_next(request)]
                                      |-- 2xx: UPDATE status='COMMITTED' WHERE lease_token=? (+ 60s throttled TTL prune)
                                      +-- >=400 / Exception: DELETE IN_FLIGHT WHERE lease_token=? + restore claimed dry-run approval
```
*Files targeted for concise inline ASCII state/pipeline header comments:* `src/agent_native_sdk/store.py` (`IN_FLIGHT` `lease_token` transitions), `src/agent_native_sdk/sdk.py` (6-stage middleware gate order), and `src/agent_native_sdk/rpc.py` (`POST /mcp/rpc` -> `ASGITransport` loopback).

### Eng Review: Production Failure Modes

| New Path / Integration | Realistic Production Failure | Coverage & Handling | User Sees | Silent? |
|---|---|---|---|---|
| `T1` `v0 -> v2` SQLite rebuild | Two Uvicorn workers boot simultaneously against a legacy `v0` DB | `BEGIN IMMEDIATE` acquired before `PRAGMA user_version` check + explicit `seq` preservation; covered by `CP-1` | Clean boot + intact LIFO history | No |
| `T2` `IN_FLIGHT` `>60s` worker stall | Worker A stalls `70s`, Worker B reclaims lease & commits, Worker A wakes up | `lease_token` (`uuid4`) `WHERE` clause prevents Worker A from deleting or overwriting Worker B's row (`Eng D3`, `CP-3`) | Worker B caller gets `200`; stale write ignored | No |
| `T2` Concurrent keyless `require_dry_run` | Two keyless live mutations arrive in the same millisecond after 1 preview | Atomic `DELETE ... RETURNING` claim inside `BEGIN IMMEDIATE` (restored on `>=400`/error) (`Eng D3`, `CP-2`) | Winner gets `200`; second call gets `428 DRY_RUN_REQUIRED` | No |
| `T2` Multi-step LIFO rollback failure | Step `k` `rollback_fn` raises `RuntimeError` mid-transaction | Per-`org_id` rollback lock + `mark_rolled_back_batch` commits steps `1..k-1`; route returns HTTP `500` (`Eng D3`, `CP-4`) | HTTP `500` `RollbackResult(status="partial_failure", errors=[...])` | No |
| `T5` `GET /mcp/diagnostics` org scan | Client polls `/mcp/diagnostics` with 1,000 random `X-Org-Id` values | Read-only lookup returns zeroed `MCPDiagnosticsResponse` without inserting into `max_orgs=1000` FIFO (`CP-6`) | `200` zeroed metrics; active tenants retained | No |
| `T6` `POST /mcp/rpc` `tools/call` | Missing `{path_param}`, batch `[]` payload, or unhandled route error | Non-empty `{path_param}` precheck (`-32602`), `-32600` on batch/non-dict, `ASGITransport(raise_app_exceptions=False)` (`CP-7`) | Structured JSON-RPC error or `CallToolResult(isError=True)` | No |
| `T7` `import_openapi_routes` `DELETE` | Host route `@app.delete("/items/{id:int}", status_code=204)` replayed | `route.path_format` + `param_convertors` match, `TypeAdapter` dry-run check, empty `204` `Starlette Response` replay (`Eng D2`, `CP-8`, `EC-5`) | `428` -> `200` preview -> `204` live -> `204` empty replay | No |

*(Critical gaps flagged: `0`.)*

### Worktree Parallelization Strategy

| Step | Modules touched | Depends on |
|---|---|---|
| Step 1: Packaging, CI & Multi-Tenant Core SDK (`T1`–`T3`, `ET1`–`ET4` core) | `pyproject.toml`, `.github/workflows/`, `src/agent_native_sdk/` (core store/middleware/errors/crm), `python/agent_native_sdk/`, `tests/` | — |
| Step 2: 10-Star Gateway Extensions (`T5`–`T7`, `ET4` rpc) | `src/agent_native_sdk/` (telemetry/rpc/openapi extensions), `python/agent_native_sdk/`, `tests/` | Step 1 |
| Step 3: TypeScript Core Registry Parity (`T4`, `ET3` TS) | `typescript/src/`, `typescript/test/` | — |
| Step 4: Control Plane UI Spec, ADR-002 & Docs (`T8`, `ET4` README) | `docs/designs/`, `docs/adr/`, root docs (`TODOS.md`, `README.md`) | — |

- **Parallel lanes:**
  - `Lane A: Step 1 -> Step 2 (shared src/agent_native_sdk/, python/agent_native_sdk/, tests/)`
  - `Lane B: Step 3 (independent typescript/)`
  - `Lane C: Step 4 (independent docs/, TODOS.md, README.md)`
- **Execution order:** Launch `Lane A` + `Lane B` + `Lane C` in parallel (`Step 1` runs before `Step 2` inside `Lane A`). Merge all three lanes, then run full Python (`ruff`, `mypy --strict`, `pytest`) and TypeScript (`npm test`) verification.
- **Conflict flags:** `src/agent_native_sdk/`, `python/agent_native_sdk/`, and `tests/` are shared between `Step 1` and `Step 2` (sequenced within `Lane A`); `Lane B` and `Lane C` touch disjoint directories.

## Implementation Tasks
Synthesized from this review's findings (`T1..T8` above carry full scope; `ET1..ET4` capture the specific Eng Review remedies approved in `Eng D2..D5` and `CEO D3..D6`). Task-type effort assumption: architecture/concurrency & regression fixes ~15-20x human-to-CC compression.

- [ ] **ET1 (P1, human: ~2h / CC: ~8min)** — `sdk.py`, `store.py` & `openapi.py` — Validate typed query/path params via `TypeAdapter` during `X-Dry-Run: true`, compile Starlette `route.path_format` + `param_convertors` (`{id:int}`, `{p:path}`), and store `response_media_type` / raw empty bodies so `204 No Content` & non-JSON replays return `starlette.responses.Response`
  - Surfaced by: Eng Section 1 Finding #1 (`ENG-ARCH-1`, `Eng D2`)
  - Files: `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/store.py`, `src/agent_native_sdk/openapi.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_openapi_import or test_idempotent_response"`
- [ ] **ET2 (P1, human: ~3h / CC: ~10min)** — `store.py` & `sdk.py` — Add `uuid4` `lease_token` fencing on `IN_FLIGHT` commit/abort, claim single-use dry-run approvals atomically inside `BEGIN IMMEDIATE` (restoring on `>=400`/exception abort), guard `v0 -> v2` rebuild with `BEGIN IMMEDIATE` + `seq` copy, serialize rollbacks per `org_id`, and return HTTP `500` from `/mcp/rollback*` routes on `partial_failure`
  - Surfaced by: Eng Section 1 Findings #2 & #3 (`ENG-ARCH-2`, `Eng D3`; `CEO D3/D4`)
  - Files: `src/agent_native_sdk/store.py`, `src/agent_native_sdk/sdk.py`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest -k "test_concurrent or test_partial_rollback"`
- [ ] **ET3 (P1, human: ~2h / CC: ~8min)** — `models.py`, `errors.py`, `store.py`, `sdk.py`, `demo_crm.py`, `python/` & `typescript/` — Extract the 5 shared helpers (`SC-1..SC-3`, `SC-5`, `SC-6`), register bound methods in `mount()` (`CC <= 5`), validate `row_data.keys()` SQL identifiers + PK-only `DO NOTHING`, copy `ActionSpec` via `dataclasses.replace`, and fix `python/agent_native_sdk/__init__.py` circular self-import (`mypy_path = ["src"]`)
  - Surfaced by: Eng Section 1 Finding #4 & Section 2 Findings #1–#4 (`ENG-QUAL-1`, `Eng D4`; `CEO D5`)
  - Files: `pyproject.toml`, `src/agent_native_sdk/models.py`, `src/agent_native_sdk/errors.py`, `src/agent_native_sdk/store.py`, `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/demo_crm.py`, `python/agent_native_sdk/__init__.py`, `typescript/src/index.ts`, `tests/test_smoke.py`, `typescript/test/sdk.test.ts`
  - Verify: `PYTHONPATH=src uv run --python 3.12 ruff check src tests && PYTHONPATH=src uv run --python 3.12 mypy --strict src tests && (cd typescript && npm test)`
- [ ] **ET4 (P1, human: ~3h / CC: ~10min)** — `store.py`, `sdk.py`, `rpc.py` & `README.md` — Check `expires_at > now` inline on reads + `idx_dry_run_expires` + `60.0s` write-throttled TTL `DELETE`, set `PRAGMA synchronous=NORMAL` + `busy_timeout=1000` ms, cache 1 shared `httpx.AsyncClient(transport=ASGITransport(..., raise_app_exceptions=False))` on `AgentNativeSDK`, reorder `idx_agent_org_tx_seq` to `(org_id, status, rolled_back, transaction_id, seq DESC)` + `500`-key batch chunks + `O(1)` static route dict, and update `README.md`
  - Surfaced by: Eng Section 2 Finding #5 & Section 4 Findings #1–#2 (`ENG-PERF-1`, `Eng D5`; `CEO D6`)
  - Files: `src/agent_native_sdk/store.py`, `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/rpc.py`, `README.md`, `tests/test_smoke.py`
  - Verify: `PYTHONPATH=src uv run --python 3.12 pytest`

### Eng Review: Unresolved decisions
None (`0` unresolved decisions in this review; `0` unresolved decisions from prior reviews).

### Eng Review: Completion summary
- Step 0: Scope Challenge — `scope accepted as-is` (`MODE: FULL_REVIEW`, structure Option A selected in `Eng D1`)
- Reality rows: `14/14` applicable rows emitted (`PLAN_REALITY: phase=eng rows=14/14 missing=none unverified=0) verdict=complete`), `0` unverified premises
- Architecture Review: `6` issues found (`4 CRITICAL`, `2 INFORMATIONAL` — all resolved & approved via `Eng D2`, `Eng D3`, and `CEO D3..D6`)
- Code Quality Review: `5` issues found (`3 CRITICAL`, `2 INFORMATIONAL` — all resolved & approved via `Eng D4` and `CEO D5..D6`, `+141` impl lines saved)
- Test Review: diagram produced (`11/47` currently tested, `23%`), `34` gaps identified (`7 E2E`, `1 eval` — QA Test Plan Artifact written with `15 Value:` cards, `2` regression guards flagged & resolved)
- Performance Review: `2` issues found (`1 CRITICAL`, `1 INFORMATIONAL` — resolved & approved via `Eng D5`)
- NOT in scope: written (`4` deferred categories)
- What already exists: written (`5` shared helpers accepted, `1` rejected)
- TODOS.md updates: `0` new items proposed (`5` existing Phase 2/3 items carried from `CEO D3..D6`)
- Failure modes: `0` critical gaps flagged (`7/7` new production failure paths rescued & tested)
- Unresolved decisions: `0` in this review
- Outside voice: `codex` (`plan-review`), `unavailable` (`MODEL_UNUSABLE` on `gpt-6.2-astra`; native `Plan` subagent & `TaskStop` not offered in Antigravity)
- Parallelization: `3` lanes (`Lane A`, `Lane B`, `Lane C`), `3` parallel lanes (`Step 1 -> Step 2` sequential within `Lane A`)
- Lake Score: `4/4` = `100%` of Completeness-scored answers (`Eng D2..D5`) chose the `10/10` option

### Suppressed findings
None (`0` low-confidence 3–4/10 findings suppressed).

## GSTACK REVIEW REPORT

| Review | Trigger | Why | Runs | Status | Findings |
|--------|---------|-----|------|--------|----------|
| CEO Review | `/gstack-plan-ceo-review` | Scope & strategy | 3 (promoted from `main`) | CLEAR | 4 proposals, 4 accepted, 1 deferred |
| Outside Review | `codex` (auto) | Independent 2nd opinion | 1 | unavailable | MODEL_UNUSABLE on gpt-6.2-astra; no completed external review |
| Eng Review | `/gstack-plan-eng-review` | Architecture & tests (required) | 1 | ISSUES OPEN | 47 issues, 0 critical gaps |
| Design Review | `/gstack-plan-design-review` | UI/UX gaps | 0 | — | — |
| DX Review | `/gstack-plan-devex-review` | Developer experience gaps | 0 | — | — |

- **OUTSIDE COVERAGE:** `codex` (`plan-review`): `unavailable` (`MODEL_UNUSABLE` on `gpt-6.2-astra`; native `Plan` subagent and `TaskStop` not offered in Antigravity host; no completed external review).
- **VERDICT:** CEO CLEARED; Eng Review mapped 47 implementation/test items (0 critical gaps, 0 unresolved decisions) — eng review required

NO UNRESOLVED DECISIONS

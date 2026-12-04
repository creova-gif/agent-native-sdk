<!-- /autoplan restore point: "/Users/justinmafie/Documents/antigravity/agent-native-sdk/.gstack/tmp/autoplan/main-autoplan-restore-20261130-103048.md" -->
## Implementation plan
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

REALITY: premise-table pass All 4 core premises verified with file:line receipts (unverified=0) PROJECT_SPEC.md:14-27
REALITY: already-done pass Wave 1 and Wave 2 core SDK and 10-task CRM eval are implemented in working tree src/agent_native_sdk/sdk.py:51-632
REALITY: surface-check pass Verified /llms.txt, /mcp/tools.json, /mcp/rollback/{idempotency_key}, /mcp/transactions/{transaction_id}/rollback, and /mcp/rollback-all routes src/agent_native_sdk/sdk.py:296-328
REALITY: binding-decisions pass Checked gstack-decision-search and ADR-001; open-core MIT SDK + hosted analytics/RBAC model honored docs/adr/001-dry-run-and-self-correcting-errors.md:1-33
REALITY: numbers pass Re-derived 10-task benchmark across 7 runs: 32.58ms median [measured: eval_harness.py], 3800 vs 10076 tokens (-62.29%) [measured: eval_harness.py], 4 vs 33 retries (-87.88%) [measured: eval_harness.py] src/agent_native_sdk/eval_harness.py:45-318
REALITY: deferred-asks pass Wave 3 external design-partner release tracked in TASKS.md TASKS.md:14-16
REALITY: pr-count pass Single-wave cohesive SDK + Demo CRM implementation (pr_count=1) pyproject.toml:1-43
REALITY: prior-art pass Evaluated OpenAPI-in-prompt, cross-turn SQL locks, and passive fastapi-mcp translation vs active @agent_action governance + 8 Control Plane UI references docs/adr/001-dry-run-and-self-correcting-errors.md:22-27
REALITY: transaction-semantics pass SQLite isolation_level=None with WAL, BEGIN IMMEDIATE IN_FLIGHT lease, single-tx COMMITTED + dry-run delete, and prefix-committing mark_rolled_back_batch verified src/agent_native_sdk/store.py:51-85
REALITY: contract-assumptions pass Verified against FastAPI 0.165.0, Starlette 1.10.0, Pydantic 2.14.4, httpx 0.28.1, and Node 22 --experimental-strip-types pyproject.toml:11-23
REALITY: units pass Explicit unit suffixes across boundaries: dry_run_ttl_seconds=900.0 & in_flight_ttl_seconds=60.0 (s), SQLite busy_timeout (ms), latency_ms (ms), TS dryRunTtlMs=900_000 (ms) src/agent_native_sdk/store.py:176-234
REALITY: perf-table pass Measured 32.58ms p50 / 36.96ms prior median on 10-task CRM eval (N=7, Darwin arm64, Python 3.12, reproduced on main) and 0.67ms/call ASGITransport loopback (N=50) src/agent_native_sdk/eval_harness.py:45-318
REALITY: dependency-fallback pass Zero external runtime services or OTel/npm deps: stdlib sqlite3 WAL + W3C traceparent parser + node:crypto; T1 adds PEP 735 [dependency-groups] dev pyproject.toml:12-24
REALITY: obligation-tiers pass Tasks stratified into P1 blocking safety/security/CI parity (T1..T4), P2 accepted 10-star gateway expansion (T5..T8), and Phase 2/3 TODOS.md deferrals TASKS.md:3-16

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

> **Superseded (autoplan design review, 2026-11-30):** this Waves 1–2 wireframe predates the EXP-A IA (D26 Fleet → Cluster → Org → Records); its sidebar items are embedded-console views, not plane views. Its `Self-Healed: 100%` header KPI is an anti-pattern — per the reversibility contract, every KPI/preview surface must report rollback coverage **by class** (`reversible | compensatable | irreversible`), never a flat success percentage. T11a replaces it.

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

- **Fixed Target:** `/Users/justinmafie/Documents/CEO_REVIEW_PLAN.md` (backed by promoted design doc `/Users/justinmafie/Documents/docs/designs/agent-native-sdk-10star-gateway.md`)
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

# Whole-Repo Re-Review — v0.4.0 Baseline (2026-11-28)

- **Project:** `agent-native-sdk`
- **Branch:** `main` (base branch: `main`; no remote configured — local workspace)
- **Review Depth:** Implementation-ready
- **Review Target:** Whole-repo re-review of Waves 1–4 state, including the uncommitted v0.4.0 diff (approved `D1` this run, Option C "Whole repo re-review")
- **Reviewed plan (storage):** this file, appended; prior Wave 1–2 review content above retained verbatim

## Decision Ledger (this run)

| ID and owner | Contract and evidence | Current | Proposed | Status | Exact approval and scope |
|---|---|---|---|---|---|
| `REVIEW-TARGET` (Justin Mafie) | Whole-repo re-review of current codebase state (Waves 1–4 + uncommitted v0.4.0: 32 files, +1401/-615) | v0.2.0-era review complete above; Waves 2.5–4 implemented without a committed CEO review artifact | A) v0.4.0 diff only; B) Wave 5 planning; C) whole repo | approved | D1 answer `C) Whole repo re-review`: re-run CEO review end-to-end on current state |
| `MODE` (Justin Mafie) | Review mode for the re-review | SCOPE EXPANSION | SELECTIVE EXPANSION recommended; user chose SCOPE EXPANSION | approved | D2 answer `SCOPE EXPANSION` — whole product surface challenged, per-candidate opt-in ceremony |
| `EXP-A` (Justin Mafie) | Hosted multi-cluster control plane + Stripe metered billing (XL) | deferred P2 in TODOS.md | ADD / DEFER / SKIP | approved | D3 answer `Add to scope` — user override of defer recommendation |
| `EXP-B` (Justin Mafie) | OAuth 2.0 on-behalf-of delegated identity (M-L) | absent | ADD / DEFER / SKIP | approved | D4 answer `Add to scope` — matched recommendation |
| `EXP-C` (Justin Mafie) | Remote JWKS fetcher + rotation cache (S) | deferred P3 in TODOS.md | ADD / DEFER / SKIP | approved | D5 answer `Add to scope` — matched recommendation |
| `EXP-D` (Justin Mafie) | asyncpg/redis.asyncio store wrappers (S) — shipped as optional extras/dependency-groups, zero-mandatory-deps invariant preserved | deferred P3 in TODOS.md | ADD / DEFER / SKIP | approved | D6 answer `Add to scope` — user override of defer recommendation |
| `EXP-E` (Justin Mafie) | Versioned tool manifests + signed audit export (M) | absent | ADD / DEFER / SKIP | approved | D7 answer `Add to scope` — matched recommendation; cut to runtime packaging, no UI |
| `EXP-F` (Justin Mafie) | Wave-5 partner readiness: eval report card + release packaging incl. version-unpinned test asserts + PyPI/npm publish checklist (S-M) | absent | ADD / DEFER / SKIP | approved | D8 answer `Add to scope` — matched recommendation |
| `EXP-A-SHAPE` (Justin Mafie) | EXP-A build shape after spec-review feasibility flag | unset | phase (contract+ADR) / full XL build here / re-defer | approved | D9 answer `Full build here` — entire hosted SaaS reviewed in this plan |
| `EXP-B-IDENT` (Justin Mafie) | OBO identity mechanism | unset | RFC 8693 exchange / delegation claims / both | approved | D10 answer `Both paths` — delegation claims (`sub`+`act`) verify/propagate only, in scope now; token issuance out of scope; RFC 8693 exchange deferred (follow-on) |
| `EXP-E-SIGN` (Justin Mafie) | Audit export signing mechanism | unset | HMAC+Ed25519 extra / Ed25519 only / unsigned+checksums | approved | D11 answer `Unsigned + checksums` — plain export with SHA-256 manifest |
| `EXP-A-DATAPATH` (Justin Mafie) | How governance data reaches the hosted plane | zero external runtime services | opt-in push / plane pull / both | approved | D12 answer `Both paths` — opt-in push primary; pull via self-hostable plane in customer VPC per D13 |
| `EXP-B-RFC8693` (Justin Mafie) | RFC 8693 exchange disposition | delegation claims in scope | in-scope sequential / TODOS deferral | approved | D10 accepted option text `Delegation claims now, RFC 8693 exchange as follow-on` — follow-on = TODOS.md deferral |
| `EXP-A-PULL-TOPO` (Justin Mafie) | D12 pull-leg topology | pull leg undefined | self-hostable plane / vendor VPC peering / drop pull | approved | D13 answer `Self-hostable plane` — customer-deployable plane artifact (container/Helm + license tier) added to EXP-A; pull works in customer VPC |
| `PY-CRYPTO` (Justin Mafie) | Python asymmetric-JWT mechanism — outside review proved `jwt_auth.py` is HS256 + `custom_signature_verifier` only (no `public_keys_by_kid`, no built-in RS256); EXP-C and EXP-B's Python leg dead without it | HS256-only Python | optional `cryptography` extra / custom-verifier-only / TS-only | approved | D15 answer `Optional crypto extra` — `agent-native-sdk[crypto]` adds RS256/ES256 via `cryptography`; `public_keys_by_kid` added to Python `JWTVerifier` behind the extra; zero-mandatory-deps invariant preserved (opt-in extra) |
| `SELFHOST-BILLING` (Justin Mafie) | Self-host plane monetization vs metering — customer-VPC plane defeats usage metering unless it phones home | metered billing assumed for all topologies | license-flat self-host / metered-via-egress / both offered | approved | D16 answer `Both offered` — self-host customer chooses flat-annual license (no phone-home) or metered-with-billing-egress; user override of flat+metered-split recommendation |
| `PLANE-UI` (Justin Mafie) | Control-plane UI stack — stale `control-plane-ui-spec.md` (Next.js 15 + shadcn/ui, different product) vs S11 zero-build direction | stale spec on disk | extend console.py zero-build / Next.js rewrite / defer to design review | approved | D17 answer `Next.js rewrite` — React/shadcn stack retained; spec rewritten for new architecture (ingestion API, push/pull topology, self-host packaging, plane operator authn); user override of zero-build recommendation |

## Step 0: System Audit & Scope Challenge (re-review)

### Pre-Review System Audit
- **Platform & Base Branch:** local git workspace, `main`, no remote (`git remote get-url origin` empty).
- **Live verification (this run, evidence kind: unit test + lint + typecheck + measured benchmark):**
  - `ruff check src tests` — clean (0 findings).
  - `mypy --strict src tests` — clean (20 source files).
  - `pytest` — **2 failed / 34 passed**: `test_v03_enterprise_evolution.py::test_non_destructive_rollback_previews_and_console_focus_ux` asserts `app_version == "0.3.0"` (code returns `"0.4.0"`, `tests/test_v03_enterprise_evolution.py:320`); `test_dual_init_v03_37_symbol_exports` asserts `len(__all__) == 37` (actual 41 after v0.4.0 exports). Both stale version pins, not product defects — but red.
  - `npm test` (typescript) — all parity, gateway, security, JWT, WCAG console, health & timeout suites pass.
  - `benchmarks/run_benchmarks.py --check` — 100.0% task completion (vs 70.0% raw REST), -62.43% tokens, -87.88% retries, `exact_restore=True`, 5363 req/s 100-req burst (10 tenants), `sdk_sqlite_wal_commit` p50=0.481ms, `sdk_mcp_jsonrpc_tools_call` p50=1.077ms.
- **Public surface:** 41 `__all__` exports (`src/agent_native_sdk/__init__.py`), 14 mounted routes (`sdk.py:909-997`): `/llms.txt`, `/mcp/tools.json`, `/mcp/health`, `/mcp/diagnostics`, `/mcp/metrics`, `/mcp/records`, `/mcp/approvals`, `/mcp/console`, `/mcp/rpc`, `/mcp/rollback/{key}/preview`, `/mcp/rollback/{key}`, `/mcp/transactions/{tx}/preview-rollback`, `/mcp/transactions/{tx}/rollback`, `/mcp/rollback-all`.
- **Size:** ~9,618 LOC Python (`src/agent_native_sdk/`), ~3,846 LOC TypeScript (`typescript/src/`), ~4,802 LOC tests. No `TODO`/`FIXME`/`HACK`/`XXX` markers in source.
- **Stashes:** none. **In-flight diff:** v0.4.0 (ADR-005) — `distributed_stores.py`, `jwt_auth.py`, `typescript/src/jwt.ts`, `typescript/src/console.ts` + 28 modified files.
- **Taste calibration (re-review):**
  - *Good references:* `src/agent_native_sdk/distributed_stores.py:1-60` (structural Protocol stores, zero C/Rust deps), `src/agent_native_sdk/jwt_auth.py:1-50` (typed NoReturn raise helpers, strict alg allowlist), `src/agent_native_sdk/store.py` (lease_token fencing).
  - *Anti-patterns flagged:* `src/agent_native_sdk/sdk.py` (1,870 LOC — largest module, middleware + 14 route handlers + manifests); `tests/test_v03_enterprise_evolution.py:320` (version-pin assertions that break every release — pattern bug, not a one-off).

### 0A. Premise Challenge (re-derived)
- **Real Problem:** B2B SaaS teams need enterprise AI agents to execute multi-step workflows reliably without opaque 400/422s, unpreviewed destructive mutations, or corrupted partial state — and now across multi-pod deployments (Postgres/Redis) and federated identity (JWT).
- **Target Outcome (PROJECT_SPEC §4):** `>= 95%` agent task completion (measured `100.0%` vs `70.0%` baseline), `>= 50%` fewer tokens/retries (measured `-62.43%`, `-87.88%`), `100%` rollback state restoration (measured `exact_restore=True`). All thresholds still met at v0.4.0.
- **Do-Nothing Cost:** enterprise buyers block agent rollouts on destructive-risk grounds; teams hand-roll MCP servers, idempotency, and undo. Cost unchanged since prior review; what changed is the SDK now claims multi-pod + federated-auth production readiness — the premise shifts from "can a single host govern agents" to "can a fleet".
- **Proxy check:** the plan solves the pain directly (dry-run, idempotency, rollback, self-healing errors all ship and are measured); the remaining proxy is *adoption* — Wave 5 design-partner validation is the only unproven leg.

### 0B. Existing Code Leverage & Reality Check

| Premise | Claim | File:Line Receipt | Verdict |
|---|---|---|---|
| `P1` | All PROJECT_SPEC §4 acceptance thresholds still met at v0.4.0 | `benchmarks/run_benchmarks.py` output this run (100%, -62.43%, -87.88%, exact_restore) | verified |
| `P2` | Multi-pod store claim: Postgres + Redis adapters implement the 14-method `IdempotencyStore` contract | `src/agent_native_sdk/distributed_stores.py:1-60`, `store.py` Protocol | verified (structural; no live PG/Redis test) |
| `P3` | Zero-dependency JWT federation with alg allowlist, kid rotation, `exp/nbf/iss/aud`, `org_claim` | `src/agent_native_sdk/jwt_auth.py:1-50`, `typescript/src/jwt.ts` | verified |
| `P4` | `org_id` tenant isolation across store, approvals, fingerprints, rollback routes | `docs/THREAT_MODEL.md:2-4`, `store.py`, `sdk.py:909-997` | verified |
| `P5` | 2 stale test assertions pin v0.3.0 (`app_version`, `__all__` count) | `tests/test_v03_enterprise_evolution.py:320,461` | finding (test-side, not product) |

Premise count: `unverified=0` (1 test-suite finding, not a premise failure).

REALITY: premise-table pass All 5 re-review premises verified with file:line receipts (unverified=0) PROJECT_SPEC.md:14-27
REALITY: already-done finding Waves 1-3 committed on main; v0.4.0 (Wave 4) fully implemented but uncommitted — 32 files, +1401/-615 with no prior review artifact TASKS.md:44
REALITY: surface-check pass Verified 14 mounted routes src/agent_native_sdk/sdk.py:909-997, benchmark CLI benchmarks/run_benchmarks.py, ruff/mypy/pytest/npm all execute src/agent_native_sdk/sdk.py:909-997
REALITY: binding-decisions pass Prior ledger CEO D1..D6 + Eng D1..D5 honored; decision-search shows only cross-repo entries; no overruled defaults reintroduced docs/designs/ceo-and-eng-review-plan.md:12-18
REALITY: numbers pass Re-derived benchmarks this run: 100.0% completion [measured: benchmarks/run_benchmarks.py --check], -62.43% tokens [measured: benchmarks/run_benchmarks.py --check], -87.88% retries [measured: benchmarks/run_benchmarks.py --check], 5363 req/s burst [measured: benchmarks/run_benchmarks.py --check], p50=0.481ms WAL commit [measured: benchmarks/run_benchmarks.py --check] benchmarks/run_benchmarks.py:1
REALITY: deferred-asks pass TODOS.md tracks 3 deferrals (asyncpg/redis.asyncio stores P3, remote JWKS fetcher P3, hosted control plane + Stripe P2); TASKS.md Wave 5 unchecked TODOS.md:1-25
REALITY: pr-count pass No .gstack/ship-policy.json — default 1 PR/wave; v0.4.0 is one wave (32 files) CHANGELOG.md:9
REALITY: transaction-semantics pass lease_token fencing + BEGIN IMMEDIATE claims carried into Postgres (ON CONFLICT/RETURNING) and Redis (Lua eval) stores src/agent_native_sdk/distributed_stores.py:26-60
REALITY: contract-assumptions pass Verified against FastAPI 0.165.0, Starlette 1.10.0, Pydantic 2.14.4, httpx, Node 22 --experimental-strip-types pyproject.toml:11-23
REALITY: units pass Unit suffixes consistent: dry_run_ttl_seconds/in_flight_ttl_seconds/action_timeout_seconds (s), busy_timeout (ms), latency_ms (ms), TS dryRunTtlMs/actionTimeoutMs (ms) src/agent_native_sdk/store.py
REALITY: perf-table pass Measured this run: sdk_sqlite_wal_commit p50=0.481ms p95=1.268ms [measured: benchmarks/run_benchmarks.py --check]; sdk_mcp_jsonrpc_tools_call p50=1.077ms [measured: benchmarks/run_benchmarks.py --check]; 100-req burst 5363 req/s (n=200) [measured: benchmarks/run_benchmarks.py --check] benchmarks/run_benchmarks.py:1
REALITY: dependency-fallback pass Zero mandatory runtime deps: structural PEP-249/redis-py Protocols, stdlib JWT, optional [dependency-groups] pyproject.toml:11-24
REALITY: obligation-tiers pass P1/P2/P3 stratification maintained in TASKS.md; TODOS.md holds P2/P3 deferrals TASKS.md:3-44
REALITY: prior-art pass Prior review evaluated OpenAPI-in-prompt, fastapi-mcp, cross-turn SQL locks; nothing new claims re-review changes that docs/adr/001-dry-run-and-self-correcting-errors.md:22-27

### 0C. Dream State Mapping
```
  CURRENT STATE (v0.4.0 tree)              THIS RE-REVIEW                  12-MONTH IDEAL
  Single+multi-pod governed gateway:   ---> Verify wave scope holds,       Hosted multi-cluster
  SQLite/Postgres/Redis stores, JWT        challenge what "agent-first"    Control Plane + Stripe
  federation, console, metrics, 14         demands next (hosted plane,     billing ($149-$499/mo),
  routes, zero mandatory deps              SDK registry, marketplace)      design-partner proof
```

`Mode: SCOPE EXPANSION; approved decisions: REVIEW-TARGET=D1.` (D2 — explicit user choice over SELECTIVE EXPANSION recommendation; no question log, QUESTION_TUNING=false)

### 0F & 0G. Scope Expansion Framing (re-review)

**Landscape synthesis (Aside unavailable → WebSearch):**
- [Layer 1] MCP gateways commoditized: schema virtualization, scoped keys, per-second rate limits, 24h `Idempotency-Key` replay (Arcade, ApexMCP, Kong/WSO2 estates).
- [Layer 2 — corrected 2026-11-30 autoplan] The original "nobody ships dry-run + LIFO rollback" moat claim is outdated: Saga Gateway (deterministic dry-runs + guaranteed rollbacks), ChronoMCP (impact preview + approval + rollback + tamper-evident audit), Reversi (tool manifests + saga rollback + hash-chained ledger), ForgeCrux (dry-run/shadow + policy) now advertise adjacent primitives; Okta Agent Gateway/Auth0/Solo cover delegated identity more completely than verify-only claims. Restated moat: **in-SDK zero-added-dependency posture, FastAPI/Pydantic-native integration, typed self-healing error hints, local/offline operation, and an open reversibility contract** — the defensible position is owning the SDK-side safety contract, not claiming unique rollback. A competitive matrix (deployment model, integration depth, reversibility semantics, pricing/topology, SIEM, delegated-identity completeness) is required T11a input. Two visible gaps vs the field remain: delegated-claims verification (EXP-B, partial) and versioned tool provisioning + compliance audit export (EXP-E).
- [Layer 3] Eureka candidate: agent failures are state-corruption + lost user-identity failures, not schema-mismatch failures — the durable edge is rollback-as-primitive *plus* delegated authority, not wider schema coverage.

**10x check:** turn "drop-in SDK" into "the trust layer every enterprise agent request flows through" — delegated user identity (OBO), verifiable audit export, and a hosted control plane that monetizes the governance data the gateway already collects. ~2x the remaining unimplemented-surface effort, 10x product.
**Platonic ideal:** install SDK → agent request carries the human's delegated authority → every mutation previewed, versioned, auditable, undoable → operator sees all of it in a hosted plane and bills for it.
**Delight scan (30-min candidates):**
1. Replace version-pinned test assertions (`app_version`, `__all__` count) with metadata-derived checks — kills the every-release-red pattern (the 2 current failures). **[FOLDED into EXP-F via accepted D8 option text — no longer a separate opt-in]**
2. `GET /mcp/records` cursor pagination params. **[opt-in pending — owner: Justin Mafie, decided at next delight opt-in ceremony]**
3. `/llms.txt` section documenting rollback-preview endpoints. **[opt-in pending — owner: Justin Mafie, decided at next delight opt-in ceremony]**
4. `X-Agent-Transaction-Id` echo on error responses. **[opt-in pending — owner: Justin Mafie, decided at next delight opt-in ceremony]**
5. README quickstart for Postgres/Redis stores + JWT federation. **[COMMITTED — promoted by autoplan DX review 2026-11-30 → T0.6; an opt-in delight cannot carry the only getting-started path for six shipped workstreams]**
6. Per-action `rate_limit_rps` overrides. **[opt-in pending — owner: Justin Mafie, decided at next delight opt-in ceremony]**

**Expansion proposals (each gets its own ceremony):**

| ID | Proposal | Felt user experience | Effort | Risk | Impact |
|---|---|---|---|---|---|
| `EXP-A` | Hosted multi-cluster Control Plane + Stripe metered billing, $149–499/mo tiers (TODOS P2; D9 full build; D12 push-primary + same-VPC pull) | Operator opens one URL, sees every cluster's records/approvals/rollbacks, provisions org keys, gets metered billing tiers | XL (human ~8–12wk / CC ~1.5–2.5wk incl. self-hostable plane packaging per D13; revised up from ~2wk after spec-review feasibility flag — estimate covers build, not operated production at scale) | high — first hosted surface, auth, billing ops, first outbound data path | the revenue path; converts OSS goodwill into $149-499/mo |
| `EXP-B` | Delegated-claims verification + propagation (`sub`+`act`, extends `jwt_auth.py`) — NOT OBO parity: issuance/consent/scopes stay with the IdP; RFC 8693 exchange deferred | Agent carries the triggering user's identity; tenant permissions follow `delegation_policy`, not a god-mode service key | M-L (human ~3d / CC ~1h) | medium — claim-shape edge cases | partially closes the gap vs Arcade/Auth0-class delegated identity |
| `EXP-C` | Remote JWKS fetcher w/ rotation cache (TODOS P3) | IdP rotates keys; gateway keeps verifying without redeploy or stale-key 401s | S (human ~1d / CC ~25m) | low | operational must-have for real IdP deployments |
| `EXP-D` | Async-compatible executor adapters — run_in_executor-wrapped sync stores on bounded pools (D23; NOT native asyncpg/redis.asyncio) (TODOS P3) | High-concurrency single-process users stop paying sync socket waits | S (human ~1d / CC ~25m) | low | removes most sync waiting; contention vs native drivers unmeasured until T5 live lane |
| `EXP-E` | Versioned tool provisioning + compliance audit export | Publish tool-set v3, diff v2→v3, export audit log for SOC2 review [signed→unsigned+checksum manifest per D11] | M (human ~2d / CC ~40m) | medium | enterprise-checklist parity with ApexMCP; sells to regulated buyers |
| `EXP-F` | Wave-5 partner readiness: eval report card + release packaging (version-unpinned test asserts, PyPI/npm publish checklist) | Design partner runs one command, gets a scored compatibility report they can forward to their CISO | S-M (human ~1d / CC ~30m) | low | unblocks the only unchecked TASKS item with evidence, not vibes |

_Note: retained `NOT in scope` and `deferred` lists above (historical sections ~306–311, ~780–788) are records of the prior Waves 1–2/Eng reviews — items shipped since (`AGENT_SDK_MODE`, `createFetchHandler`, payload diff, preview-rollback) or superseded this run (control plane + Stripe via D3; PyPI/npm publish checklist via D8 — automated publish workflows REMAIN deferred (checklist ≠ automation); remote JWKS fetcher via D5; asyncpg/redis.asyncio wrappers via D6) are superseded by this run's decisions._

## 0G. EXPANSION CEREMONY RESULTS (D2 → SCOPE EXPANSION)

| ID | Candidate | Decision | Rationale |
|----|-----------|----------|-----------|
| D3 / EXP-A | Hosted multi-cluster control plane + Stripe billing | ADD (D9: full XL build in this plan, not phased) | User override of defer recommendation — SaaS path is in scope; D9 keeps whole build here |
| D4 / EXP-B | OAuth 2.0 on-behalf-of delegated identity | ADD (D10: delegation claims + RFC 8693 exchange follow-on) | Matched recommendation — competitor-flagged gap; D10 carries both identity semantics |
| D5 / EXP-C | Remote JWKS fetcher + rotation cache | ADD | Matched recommendation — completes EXP-B federation story |
| D6 / EXP-D | asyncpg / redis.asyncio store wrappers | ADD | User override of defer recommendation — completes store matrix |
| D7 / EXP-E | Versioned tool manifests + audit export | ADD (D11: unsigned export + SHA-256 checksum manifest) | Matched recommendation; D11 drops signing to checksum-manifest integrity |
| D8 / EXP-F | Wave-5 partner readiness (eval report card + release packaging) | ADD | Matched recommendation — unblocks last unchecked milestone |

All six candidates accepted. The three prior TODOS.md deferrals (EXP-A/C/D inputs) are now approved into scope — TODOS.md on disk still lists them and must be rewritten during implementation (task to be tracked in Sections 1–11); RFC 8693 exchange is additionally deferred per D10. Remaining scope = whole-repo Waves 1–4 re-review PLUS the six expansion workstreams. Every added item must clear the same 11-section review as pre-existing scope.

## 0I. Temporal Interrogation (SCOPE EXPANSION)

```
  HOUR 1 (foundations):   Land v0.4.0 first — commit the 32-file diff, fix the 2 red
                          version pins (EXP-F scope: metadata-derived asserts). Absorb
                          invariants: zero mandatory deps, org_id tenant isolation on
                          every record/approval/fingerprint, lease_token fencing,
                          BEGIN IMMEDIATE claims, 14-method IdempotencyStore contract,
                          mypy --strict / ruff / Pydantic v2, no bare except. Carry
                          D9–D13 shapes as the decision context.
  HOUR 2-3 (core logic):  Ambiguities the implementer will hit:
                          - EXP-B: where `act` claim extraction lives in JWTVerifier,
                            may_act policy surface, how actor identity composes with
                            org_claim tenant scoping and audit records (verify/
                            propagate only — no issuance endpoint this cycle).
                          - EXP-C: JWKS transport (httpx is already a dep), TTL bounds,
                            stale-while-error cache semantics, kid-miss fetch trigger,
                            SSRF-shaped JWKS URLs (allowlist + TLS-only).
                          - EXP-D: parity proof — same 14-method contract, shared SQL
                            schema + Lua scripts, extras packaging (zero mandatory deps).
                          - EXP-E: manifest version storage layout, diff format, JSONL
                            export schema, checksum-manifest verification command.
                          - EXP-A: ingestion API contract, org-key provisioning model,
                            metering event schema, egress buffering semantics.
  HOUR 4-5 (integration): What will surprise them:
                          - EXP-A: SDK's first outbound path — egress failure must never
                            break gateway request handling; buffer/retry on plane-down;
                            metering events must not be lost or double-counted. Pull leg
                            needs the self-hostable plane artifact (D13) — decide same-
                            codebase vs sibling package + license-key mechanism.
                          - EXP-B×C: JWKS fetcher validates IdP-minted tokens that carry
                            the delegation claims — verify-only leg depends on EXP-C
                            landing first or pinning keys manually.
                          - EXP-E×D11: unsigned export means "verifiable" = recomputable
                            checksum manifest — ship a verify command auditors can run.
                          - EXP-F: test asserts become metadata-derived (no version pin);
                            publish checklist is manual — automation stays deferred.
  HOUR 6+ (polish/tests): What they'll wish they'd planned:
                          - THREAT_MODEL.md updates for egress path, OBO claims, audit
                            export surface.
                          - JWKS URL egress allowlist + TLS-only fetch.
                          - Benchmarks extension: async store latency, JWKS cache hit
                            rate, egress buffer overhead.
                          - TS parity for delegation claims in typescript/src/jwt.ts.
                          - TODOS.md rewrite: remove pulled-in deferrals, add RFC 8693
                            leg + automated publish workflows.
                          - PyPI/npm publish checklist mechanics (version bump, tag,
                            build matrix, provenance attestations).
                          - Eval report card scoring rubric (what makes a partner "pass").
                          - Report-card credibility contract (autoplan 2026-11-30): partner-supplied +
                            blind workflows, irreversibility + partial-recovery cases, external-API
                            runs beyond the local CRM, confidence intervals + reported failure modes;
                            published task-selection methodology. Evidence for design-partner
                            conversations, not proof of universal reliability.
```

**Feasibility blockers resolved at scope layer:** EXP-A shape (D9 full build, D12 push+pull, D13 self-hostable plane), EXP-B mechanism (D10 claims-only this cycle), EXP-E signing (D11 unsigned+manifest). **No unresolved feasibility blockers remain.**

**Pending choices (carried into Sections):** per-section implementation contracts (error/rescue rows, test matrices, deploy sequencing), delights 2–6 (opt-in pending, owner: Justin Mafie), EXP-A sibling-package vs same-codebase decision for the self-hostable artifact.

**Effort roll-up:** v0.4.0 landing ~2h human / ~10m CC; EXP-B claims leg ~1.5d / ~30m; EXP-C ~1d / ~25m; EXP-D ~1d / ~25m; EXP-E ~2d / ~40m; EXP-F ~1d / ~30m; EXP-A ~8–12wk / ~1.5–2.5wk (build, not operated production). Total ~8.5–12.5wk human / ~1.7–2.8wk CC+gstack for EXP-A..F alone. **Review-mandated remediation outside that roll-up (outside review, M8):** route-registry extraction from `sdk.py` (~2d human), THREAT_MODEL rewrite + ADR-006 (~1d), TODOS.md rewrite (~0.5d), PG/Redis env-parity lane (~1d), DESIGN.md extraction, plane authn/RBAC + license mechanism + plane datastore + `control-plane-ui-spec.md` rewrite (inside EXP-A), Python `cryptography` extra + RS256/ES256 verifier (+~1d on EXP-C per D15). **Adjusted total ~9.5–14wk human / ~2–3wk CC+gstack.**

## Section 1: Architecture Review

**Current architecture (v0.4.0 tree):**

```
                        ┌──────────────────────────────────────────────┐
                        │            sdk.py  (1,870 LOC)               │
                        │  FastAPI app · middleware · 14 /mcp/* routes │
                        │  manifests · admin console mount             │
                        └──┬────────┬─────────┬──────────┬─────────────┘
                           │        │         │          │
              ┌────────────▼──┐  ┌──▼─────────▼──┐  ┌────▼─────┐  ┌──────────┐
              │ jwt_auth.py   │  │ store.py       │  │telemetry │  │console.py│
              │ (184 LOC)     │  │ (1,505 LOC)   │  │ .py      │  │ (1,101)  │
              │ verify_token  │  │ SQLite +      │  │ OpenMet- │  │ HTML UI  │
              │ extract_org   │  │ Idempotency-  │  │ rics     │  │          │
              │ alg allowlist │  │ Store Proto-  │  │          │  │          │
              │ kid rotation  │  │ col, fencing  │  │          │  │          │
              └───────────────┘  └──┬────────────┘  └──────────┘  └──────────┘
                                    │ shares schema/fencing contract
                          ┌─────────▼──────────────┐
                          │ distributed_stores.py  │
                          │ (1,604 LOC)            │
                          │ Postgres (PEP-249) +   │
                          │ Redis (Lua eval)       │
                          └────────────────────────┘
   Supporting: errors.py (562), models.py (265), openapi.py (363), rpc.py (261),
   security.py (290), decorators.py (64), diff.py (103), eval_harness.py (318),
   demo_crm.py (801)
```

**Accepted expansion components and their boundaries:**

```
   ┌── EXP-C ──────────────┐   ┌── EXP-B ──────────────┐   ┌── EXP-D ─────────────┐
   │ RemoteJWKSFetcher     │   │ DelegationClaims      │   │ AsyncPostgresStore   │
   │ → feeds jwt_auth.py   │   │ → extends verify_     │   │ AsyncRedisStore      │
   │   public_keys_by_kid  │   │   token (act claim,   │   │ → shares SQL schema/ │
   │ TTL + stale-while-err │   │   may_act policy;     │   │   Lua with sync      │
   │ URL allowlist, TLS    │   │   verify/propagate    │   │   stores; optional   │
   │ only; SSRF-guarded    │   │   only, no issuance)  │   │   extras deps        │
   └───────────────────────┘   └───────────────────────┘   └──────────────────────┘
   ┌── EXP-E ──────────────────────────┐   ┌── EXP-F ────────────────────────────┐
   │ ManifestRegistry (versioned       │   │ EvalReportCard → wraps              │
   │ MCPToolsManifest: diff+rollback)  │   │ benchmarks/run_benchmarks.py,       │
   │ AuditExporter → reads store       │   │ emits scored artifact; release      │
   │ records → JSONL export + SHA-256  │   │ packaging incl. metadata-derived    │
   │ checksum manifest + verify cmd    │   │ test asserts (fixes 2 red pins)     │
   └───────────────────────────────────┘   └─────────────────────────────────────┘
   ┌── EXP-A ──────────────────────────────────────────────────────────────────┐
   │ EgressClient (opt-in, SDK-side): buffers records/approvals/metering       │
   │   events → push to PlaneIngestionAPI. Zero-dep invariant preserved:       │
   │   disabled by default; failure never blocks gateway path.                 │
   │ ControlPlane service (NEW top-level): multi-cluster records/approvals/    │
   │   rollback visibility, org-key provisioning, Stripe metered billing,      │
   │   pull-poll mode. Self-hostable artifact (container/Helm + license)       │
   │   per D13 — same service, two topologies.                                 │
   └───────────────────────────────────────────────────────────────────────────┘
```

**Data flow — four paths for each new flow:**

1. JWKS fetch (EXP-C):
   - Happy: background refresh → GET JWKS URL (allowlisted, TLS) → parse kid→key map → atomically swap cache → `JWTVerifier` reads map.
   - Nil: JWKS endpoint returns empty key set → keep prior map, log `jwks_empty_keys`, do not poison cache.
   - Empty/malformed: non-JSON or missing `keys` → parse failure → retain stale cache (stale-while-error), metric `jwks_fetch_errors`.
   - Error: timeout/5xx/DNS → bounded TTL exceeded → keep stale map up to `stale_max_age`, then verify-fail-closed on unknown `kid` only (known kids still verify).
2. OBO delegation verify (EXP-B): `verify_token` already returns claims dict — `act` extraction adds `actor` to the identity result; `may_act` evaluated via a **host-supplied `delegation_policy` callback** (same pattern as `custom_signature_verifier` — the SDK does not own a grant store; grants live in the tenant's own authz layer). No callback configured → delegation claims still extracted/org-bound/audit-propagated but `act` confers no grant (default-deny on privileged actions). Nil `act` → plain service-account behavior (backwards compatible). Malformed `act` (non-object, missing `sub`) → `INVALID_AUTH_TOKEN` 401. `delegation_policy` deny → 403, audit-logged.
3. Egress push (EXP-A): store write → local durable buffer (SQLite-backed queue) → batch flush to ingestion API. Plane down → buffer grows to bound → drop-oldest with metric, gateway unaffected. Empty buffer → no-op tick.
4. Audit export (EXP-E): read records range → serialize JSONL → compute per-entry SHA-256 + manifest digest → write manifest. Empty range → manifest with zero-count (valid export). Store error → abort, no partial file marked complete.

**State machines:** existing `ReservationState` (RESERVED→IN_FLIGHT→COMPLETED/FAILED→ROLLED_BACK) unchanged. New: JWKS cache `FRESH→STALE→EXPIRED` (drives fetch retry + fail modes); egress buffer `IDLE→BUFFERING→FLUSHING→BACKPRESSURE`; manifest `DRAFT→PUBLISHED→SUPERSEDED` (rollback target = prior PUBLISHED).

**Coupling findings:**
- **WARNING:** `sdk.py` at 1,870 LOC is the coupling sink — every expansion (OBO middleware claims, egress lifecycle hooks, manifest routes, export endpoints) lands there. Pre-existing; the review's tasks should include a route-registry extraction before EXP-A adds more surface, not after.
- **OK:** EXP-D zero new coupling — shared schema/Lua is deliberate reuse, the cleanest possible adapter boundary.
- **WARNING:** EXP-B+C create a new dependency: `JWTVerifier` on remote fetcher. Must stay optional (pinning keys manually still works) or the zero-external-services invariant breaks silently.
- **OK:** Egress client depends on store records post-write (no call-chain coupling into request path).

**Scaling characteristics:** what breaks first — egress buffer under sustained plane outage (bounded drop policy needed); JWKS fetch stampede across many pods on shared kid-miss (jitter + per-pod cache is fine, not shared). At 100x: Postgres store is the floor — sync pool exhaustion before Redis; EXP-D async wrappers target exactly this.

**Single points of failure:**
- JWKS URL = new SPOF *only if* verification depends on fetch freshness → mitigated by stale-while-error + pinned fallback.
- Egress client = deliberately not a SPOF (buffered, best-effort).
- Plane ingestion API = SPOF for EXP-A's own product, not for SDK users.

**Security architecture (new boundaries):** JWKS fetch (egress, SSRF surface — URL allowlist, TLS, redirect deny); OBO `act` claim (privilege boundary — actor must not escalate beyond `may_act`); egress client (carries tenant records outbound — org-scoped API key, no payload beyond contract); audit export (contains sensitive records — export route needs admin-scope auth + its own org filter); plane ingestion (untrusted inbound — per-org ingestion key, replay protection).

**Production failure scenarios:**
1. IdP rotates keys mid-incident while JWKS endpoint 5xxs → stale cache past `stale_max_age` → unknown kid 401s → handled by alerting on `jwks_fetch_errors` + pinned emergency key.
2. Plane outage 24h → egress buffer saturates → oldest metering events dropped → billing under-count → needs reconciliation event (`gap_marker`) so billing can flag, not silently lose revenue.
3. Async store (EXP-D) event-loop stall during Lua eval — same Lua scripts as sync store, so parity tests catch divergence, not prod.
4. Malformed `act` claim from buggy IdP → 401 for all user-delegated traffic — mitigated by delegations being opt-in per-route.

**Rollback posture:** every new component is additive/opt-in — JWKS fetcher (config flag off = static keys), egress client (flag off = zero outbound), async stores (separate classes), export/manifests (new routes only). Rollback = config flip, not data migration. Only irreversible piece: EXP-A plane's own store of provisioned keys (its own problem space).

**Reversibility contract (autoplan 2026-11-30, accepted):** `ActionSpec` gains `reversibility: reversible | compensatable | irreversible`, `rollback_confidence: float`, and `external_side_effect: bool`; dry-run previews, console rows and plane surfaces display what *cannot* be undone — no universal-undo implication (email sends, card charges, third-party side effects are `irreversible`/`compensatable`). Rollback metrics must report coverage by class, not a flat `exact_restore` claim.

**Value test for artifacts:** eval report card → consumed by design partner's CISO for adoption decision (D8 explicit); checksum manifest → consumed by auditor's recompute step (D11 explicit); metering events → consumed by Stripe billing. All pass — each has a named consumer and a decision it changes.

**EXPANSION additions:**
- Elegant/obvious: the 14-method `IdempotencyStore` contract already abstracts every store — new engineers see one interface, four implementations. Keep it that way: async wrappers must not leak `async` into the Protocol (separate `AsyncIdempotencyStore` protocol).
- Platform infrastructure: the egress buffer + ingestion API is the primitive that later features (fleet config push, remote kill-switch, marketplace installs) will reuse — design the event envelope (`type`, `org_id`, `cluster_id`, `seq`, `payload`, `occurred_at`) generically now, not billing-specific. `cluster_id` added per D25 (design review): the fleet view cannot attribute records to clusters without it; SDK stamps its configured cluster identity.

**Decision gate (Analyze → Resolve → Apply):**
- Ledger carries D1–D13, all approved — no contradictions found in section analysis.
- **New pending row `PLANE-LAYOUT`:** where the control-plane code lives — `control_plane/` top-level package in this repo vs sibling repo vs `typescript/`-style directory. Non-blocking for sections (tasks can name "control_plane/ (or sibling package — PLANE-LAYOUT pending, owner: Justin Mafie)"); flagged for the report, not asked now.
- **New pending row `EGRESS-TRANSPORT`:** httpx (already a dep) vs stdlib urllib for JWKS/egress clients — implementation-ready choice, owner: implementer, verified by Section 5 conventions check.
- No prior approvals contradicted; EXP-A's new outbound path recorded as accepted-risk architecture change (D12).

## Section 2: Error & Rescue Map

**Existing v0.4.0 codepaths:**

```
  METHOD/CODEPATH                     | WHAT CAN GO WRONG              | EXCEPTION CLASS
  ------------------------------------|--------------------------------|------------------
  PostgresStore._run_tx               | conn failure / SQL error       | Exception→rollback+raise  OK
  PostgresStore._get_conn             | store closed                   | RuntimeError              OK (loud)
  Postgres/Redis.health_check         | conn dead / ping fail          | Exception→return False    OK (probe semantics; degraded not hidden)
  RedisStore Lua eval                 | script error / cluster MOVED   | redis.RedisError→raise    OK (propagates to caller)
  JWTVerifier.verify_token            | malformed/expired/bad sig/     | AgentActionError 401/403  OK (typed, per-claim error_code)
                                      | missing tenant/alg             |                          
  sdk._invoke_downstream_safe         | downstream raises              | AgentActionError→status;  OK
                                      |                                | Exception→500 w/ action   (context preserved)
  sdk._handle_readonly_request        | action timeout                 | TimeoutError→504 typed    OK
  store.record_* (SQLite)             | BUSY/locked                    | sqlite3.OperationalError  OK (busy_timeout + retry policy in store)
```

**New expansion codepaths (capability rows — owner must prove before implementation):**

```
  CODEPATH                  | WHAT CAN GO WRONG                  | RESCUE REQUIRED
  --------------------------|------------------------------------|------------------------------
  RemoteJWKSFetcher.fetch   | egress timeout / DNS / TLS failure | retain stale cache + metric;
                            |                                    | never raise into verify path
                            | non-JSON / missing `keys`          | parse-guard → keep prior map
                            | empty key set                      | treat as malformed, keep prior
                            | SSRF-shaped URL (metadata IP etc.) | allowlist + TLS-only + no redirects
                            | kid-miss during verify             | trigger background refresh,
                            |                                    | fail-closed 401 — NEVER a
                            |                                    | blocking in-request fetch  ← CRITICAL DESIGN RULE
  DelegationClaims.verify   | malformed `act` (non-obj/no sub)   | INVALID_AUTH_TOKEN 401 typed
                            | `delegation_policy` deny           | 403 typed, audit-logged
                            | delegation chain depth exceeded    | bound chain at max_depth=2, 401
  AsyncPG/Redis stores      | asyncio.TimeoutError / Cancelled-  | same rescue contract as sync
                            | Error / conn reset                 | stores + cancellation must
                            |                                    | not corrupt record state (lease
                            |                                    | fencing still applies on release)
  AuditExporter.export      | store read failure mid-range       | abort export; no manifest marked
                            |                                    | complete; partial file cleaned
                            | empty range                        | valid zero-count manifest
                            | checksum compute OOM (huge range)  | stream entries, never materialize
  EgressClient.flush        | plane API 5xx / timeout            | exponential backoff, buffer holds;
                            |                                    | NEVER propagate to request path
                            | buffer saturation                  | bounded drop-oldest + gap_marker
                            |                                    | event so billing can reconcile  ← GAP if unbounded
                            | auth failure (org key revoked)     | circuit-breaker open + alert; buffer holds
  ManifestRegistry.publish  | version conflict (same version id) | reject loudly; no silent supersede
                            | rollback to nonexistent version    | validation error, no state change
  EvalReportCard.run        | benchmark subprocess failure       | score = INCOMPLETE, not crash;
                            |                                    | card still emits with failed dims
```

**Cross-cutting gaps flagged:**

- **GAP (design rule):** JWKS kid-miss must never trigger a synchronous in-request fetch — an IdP deploy with a new kid would turn every request into a blocking egress call. Rescue: background refresh + fail-closed on unknown kid; owner: implementer of EXP-C.
- **GAP:** egress buffer needs a bounded drop policy + `gap_marker` reconciliation event, or a 24h plane outage silently loses metering events (revenue impact, invisible).
- **WARNING:** health-probe `except Exception: return False` swallows are correct for probe semantics but currently emit no metric — add `store_health_probe_failures` counter so a permanently-dead Redis isn't silent.
- **OK:** no bare `except Exception: pass` anywhere in source (verified — AGENTS.md rule honored). All middleware catch-alls build context-carrying typed errors, satisfying the "log what was attempted, with what args" rule.

**Decision gate:** findings map to registries (Required Outputs). Design-rule gaps (JWKS no-blocking-fetch, bounded egress buffer) are contract requirements carried into tasks — no new user decisions needed; they fall inside D5/D12's accepted scope. No contradictions with prior approvals.

## Section 3: Security & Threat Model

Existing model (docs/THREAT_MODEL.md): STRIDE T-01..T-0x, TB-1..TB-4 boundaries, assets A-01..A-05 — covers everything through v0.4.0. New surface introduced by accepted scope:

```
  THREAT                                      | LIKELIHOOD | IMPACT  | MITIGATION REQUIRED
  --------------------------------------------|------------|---------|----------------------------
  S-1 JWKS URL as trust root (EXP-C)          | Med        | CRITICAL| JWKS URL is trust configuration:
  Attacker-controlled/misconfigured JWKS URL  |            |         | admin-only config, never per-
  → attacker mints keys → full auth bypass    |            |         | request input; URL allowlist,
  (the verifier would fetch attacker's keys)  |            |         | TLS-required, HTTPS scheme only
  --------------------------------------------|------------|---------|----------------------------
  S-2 SSRF via JWKS/egress URLs (EXP-C/A)     | Med        | High    | Allowlist + resolve-check: deny
  Metadata endpoints (169.254.169.254), RFC-  |            |         | link-local/loopback/private
  1918, no redirect-following, DNS rebinding  |            |         | ranges; pinned DNS resolution;
  guard                                       |            |         | no redirect hops to new host
  --------------------------------------------|------------|---------|----------------------------
  S-3 OBO privilege escalation (EXP-B)        | High       | CRITICAL| `act` claim is untrusted input:
  Agent presents crafted act claim claiming   |            |         | `delegation_policy` callback evaluated
  to act as admin — confused-deputy           |            |         | server-side; actor MUST scope
                                            |            |         | inside same org_claim (no cross-
                                            |            |         | tenant delegation); chain depth
                                            |            |         | bound; both sub+act written to
                                            |            |         | every record for repudiation
  --------------------------------------------|------------|---------|----------------------------
  S-4 Audit export = bulk exfiltration (EXP-E)| Med        | High    | Export route = admin-scope +
  Org admin key leak → entire tenant history  |            |         | mandatory org filter (no
  readable in one call                        |            |         | cross-org export); redact_
                                            |            |         | sensitive_data applied to export
                                            |            |         | payload same as /mcp/records
  --------------------------------------------|------------|---------|----------------------------
  S-5 Unsigned export authenticity gap        | Low        | Med     | ACCEPTED RISK (D11): checksum
  (D11): recompute detects tampering only     |            |         | manifest gives integrity to the
  if auditor holds the original manifest —    |            |         | holder, not authenticity to a
  an attacker who controls both files can     |            |         | third party. Documented in
  recompute the checksum                      |            |         | export docs; Ed25519 stays a
                                            |            |         | future extra if a partner's
                                            |            |         | auditor demands non-repudiation
  --------------------------------------------|------------|---------|----------------------------
  S-6 Egress client carries tenant records    | Med        | High    | Org-scoped ingestion key
  outbound (EXP-A): key compromise at plane   |            |         | (per-org, revocable); payload
  leaks all orgs' governance data; replayed   |            |         | contract excludes raw bodies —
  metering events → billing fraud             |            |         | metadata+fingerprints only;
                                            |            |         | event seq + monotonic nonce for
                                            |            |         | replay rejection at ingestion
  --------------------------------------------|------------|---------|----------------------------
  S-7 Plane ingestion endpoint abuse (EXP-A)  | Med        | High    | Per-org ingestion keys, rate
  Forged/batched fake records pollute plane   |            |         | limits, seq-gap detection,
  data / inflate billing                      |            |         | idempotent ingestion by
                                            |            |         | (org_id, event_id) dedupe
  --------------------------------------------|------------|---------|----------------------------
  S-8 Self-hostable plane license bypass      | Med        | Med     | License key = signed entitlement
  (D13): cracked key → unpaid self-host tier  |            |         | (same JWT machinery reuse —
                                            |            |         | zero-dep); offline grace period;
                                            |            |         | accept partial bypass as cost
                                            |            |         | of self-hosting (standard model)
  --------------------------------------------|------------|---------|----------------------------
  S-9 Stripe webhook forgery (EXP-A)          | Med        | High    | Stripe signing-secret webhook
  Fake subscription events provision tiers    |            |         | verification — standard Stripe
                                            |            |         | requirement, must be designed
                                            |            |         | into plane, not retrofitted
  --------------------------------------------|------------|---------|----------------------------
  S-10 Export path traversal (EXP-E)          | Low        | Med     | Export writes to caller-chosen
  `?path=../../etc/...` writes outside export |            |         | dir → confine to configured
  dir                                         |            |         | export root, sanitize filename
```

**Input validation additions:** JWKS document (must be JSON object with `keys` array, each key typed `kty`/`kid`), `act` claim (object with `sub` string, optional nested `act` ≤ depth 2), manifest version string (semver pattern, no path chars), export range params (bounded `from`/`to`, max range).

**Authorization additions:** export endpoint and manifest publish/rollback are new admin mutations — same `security.py` key-check path, plus org filter enforcement (user A must not export org B records by manipulating `?org=` param — mirror T-01's org-mismatch test).

**Dependency risk:** EXP-D adds `asyncpg` + `redis.asyncio` as OPTIONAL extras — track record: both are mature, first-party (redis.asyncio is the official redis-py asyncio path). EXP-A Stripe: `stripe` package inside plane only, never SDK mandatory. No new mandatory deps — invariant holds.

**Injection vectors:** JWKS URL allowlist (config injection); export filename sanitize; manifest version regex; org param scoping on export.

**Audit logging additions:** OBO actor propagation into records (sub+act both stored — required for repudiation defense); export events themselves audited (who exported what range when); manifest publish/rollback events recorded in the same record store they export.

**THREAT_MODEL.md update required:** new STRIDE rows S-1..S-10 (→ T-XX numbering), new asset A-06 (delegated user identity / act claims) + A-07 (exported audit data + plane-held governance data), new boundary TB-5 (SDK→plane egress). Task-carried.

**Decision gate:** S-5 is the only acceptance-adjusting item — D11 explicitly declined non-repudiation, so it is recorded as accepted risk, not a gap. S-3's org-scoped `act` binding is a contract requirement carried into EXP-B tasks. No new user decisions needed.

## Section 4: Data Flow & Async Ordering Edge Cases

**Data flow traces (INPUT → VALIDATION → TRANSFORM → PERSIST → OUTPUT + shadow paths):**

Flow 1 — JWKS refresh:
```
GET {allowlisted_url} → TLS verify → body cap (≤256KB) → JSON parse →
keys[] typed (kty/kid/alg) → build kid→key map → ATOMIC SWAP → verifier reads
  nil body → keep prior map, metric+1
  empty keys[] → keep prior map, metric+1
  malformed JSON → keep prior map, metric+1
  timeout/5xx → exponential backoff, stale-while-error
  unknown kid at verify → flag stale, trigger refresh, 401 (fail-closed)
```

Flow 2 — Egress event (EXP-A):
```
record commit → SAME-TX enqueue to local buffer table → commit →
background flusher batch → POST ingestion → 2xx → delete batch
  crash between record-commit and enqueue → MUST NOT HAPPEN (single tx is the invariant)
  plane 5xx → retain batch, backoff + jitter
  buffer > bound → drop-oldest + gap_marker event (billing reconciliation)
  duplicate flush (retry after 2xx+lost-response) → plane dedupes on event_id
```

Flow 3 — Audit export:
```
GET /mcp/audit/export?org=&from=&to= → auth(admin-scope, org match) →
stream store rows → serialize JSONL → per-entry sha256 → manifest.json
  org mismatch → 403 TENANT_MISMATCH (mirror T-01 test)
  empty range → valid manifest, count=0
  mid-range store error → abort, unlink partial files
  huge range → streamed, constant memory
```

Flow 4 — Manifest publish/rollback:
```
POST manifest v{n} → semver validate → store as DRAFT → publish → PUBLISHED
(n-1 becomes SUPERSEDED) → diff(v_a,v_b) reads two stored versions
  concurrent publish of same version → unique constraint → 409, no silent supersede
  rollback → set v{n-1} PUBLISHED again (pointer flip, immutable history preserved)
```

**Async ordering — shared mutable state schedules:**

Invariant I-1 (JWKS cache): a verify call must never observe a torn kid map.
```
  Fetcher thread          Verifier A            Verifier B
  -------------           ----------            ----------
  fetch keys              read kid map          read kid map
  build NEW dict          verify vs map₁        verify vs map₁
  SWAP reference    →     verify vs map₂        verify vs map₁
                          (sees new map)        (sees old map — OK,
                                               complete snapshot)
```
Both orders safe IF swap is an atomic reference replacement of an immutable dict. **Design rule: never mutate the cached map in place** (mutating lets verifier B read a half-updated map — torn state). Mechanism: `self._key_map = new_map` single-assignment; readers take the reference once.

Invariant I-2 (egress ordering): an event must never exist in plane without the record, nor record committed without its event.
```
  Writer                  Flusher
  ------                  -------
  BEGIN                   poll buffer
  INSERT record           read batch (unflushed)
  INSERT buffer_event     POST ingestion
  COMMIT                  2xx → mark flushed
  --- crash between INSERTs → same tx → both rolled back → safe
  --- crash after COMMIT before flush → event persisted in buffer → safe
```
Single-transaction record+buffer insert is the mechanism; pull the enqueue inside `store.record_*`'s transaction (hook point identified: store layer emits event rows, not client-side after-commit).

Invariant I-3 (async store cancellation): task cancelled mid-transaction must not leave a wedged connection.
```
  Task A                  Pool
  ------                  ----
  BEGIN (conn₁)
  INSERT ... CANCELLED →
                          conn₁ now in aborted-tx state
                          MUST be discarded or reset — not returned to pool
```
Mechanism: on `CancelledError`/`TimeoutError`, asyncpg connection executes implicit rollback on release (verify: asyncpg returns conn with active tx → reset). **Owner must prove:** cancelled task never poisons pooled conn — test: cancel mid-commit, next operation on same pooled conn must succeed cleanly.

Invariant I-4 (manifest snapshot): export of manifest set must be a consistent version view.
Publish and export both go through the store's per-org lock — export takes a read snapshot at open (records the manifest set version list first, then streams), so a mid-export publish cannot inject a torn v-list. Mechanism: version list materialized at export start. **Contract addition (outside review M5):** the store contract gains `iter_records_range(org_id, seq_lo, seq_hi)` — a seq-range read — implemented across all 5 impls: 4 Python backends (SQLite, InMemory, Postgres, Redis) + the TS in-memory impl. TS has NO store protocol — store_backend is hardcoded in_memory (typescript/src/index.ts:569); contract-test mirrors TS only for its single impl; `list_recent_records(limit=50)` cannot serve export. On Redis, records carry `EX` TTLs → range reads are best-effort with documented gap semantics (expired keys skipped + counted in the export's integrity manifest).

**Interaction edge cases:**

```
  INTERACTION                         | EDGE CASE                    | HANDLED?
  ------------------------------------|------------------------------|------------
  POST action (existing)              | double submit same key       | OK — fencing+409 (T-05 tests)
  rollback-all (existing)             | disabled by default          | OK — 403 + manifest omits
  JWKS refresh (new)                  | fetch during pod stampede    | GAP → per-pod cache + jitter;
                                      |                              | no shared invalidation needed
  Egress flush (new)                  | retry-after-2xx-lost-response| OK — event_id dedupe at plane
  Export download (new)               | stale/duplicate download     | OK — deterministic manifest id
  Export download (new)               | export of 10M rows           | GAP → streaming required;
                                      |                              | max-range cap + async job for
                                      |                              | large ranges (plane-side)
  Manifest publish (new)              | publish while export running | OK — snapshot at open (I-4)
  Report card (new)                   | run twice, differing scores  | OK — deterministic, seeded;
                                      |                              | same-tree = same score
  Delight 2 (pending) records cursor  | zero/large list              | pending opt-in — flag when asked
```

**Unhandled gaps flagged:** JWKS stampede jitter (design note), export streaming + range cap (contract requirement). Both carried into registries/tasks — no user decision needed (inside D5/D7 scope).

## Section 5: Code Quality Review

**Measured (this run):** zero functions >5 branches across `sdk.py`, `distributed_stores.py`, `store.py` (AST walk — verified). No `TODO`/`FIXME`/`HACK`/`XXX` in source. Shared-helper extraction already proven: `distributed_stores.py` imports `_evaluate_existing_record`, `_resolve_restored_expiry`, `_parse_status`, `_encode/_decode_*` from `store.py` rather than duplicating — the exact rubric pattern to keep.

**Findings:**

- **WARNING (organization):** `sdk.py` 1,870 LOC holds middleware + 14 route handlers + manifests + error plumbing. Every accepted workstream adds more surface (OBO claims in middleware, export/manifest routes, egress lifecycle). Extract route handlers into `routes/` modules (or at minimum a `route_table.py` registry mirroring the gstack `table.ts` convention) BEFORE EXP-E/A land — otherwise the monolith crosses ~2.4k LOC and review becomes archaeology. Task-carried.
- **WARNING (organization):** `distributed_stores.py` 1,604 LOC holds PG + Redis + shared protocol scaffolding. EXP-D's async wrappers should live in `distributed_stores_async.py` — NOT in this file — because optional-import isolation requires the asyncpg/redis.asyncio imports to live behind a module boundary that is only touched when the extra is installed. Importing them at this file's top would break the zero-mandatory-deps invariant.
- **OK (duplication):** the four sync stores share helpers correctly; async stores MUST reuse the same SQL string constants and Lua scripts verbatim (import, don't copy) — parity tests assert sync/async produce identical state transitions.
- **OK (naming):** `JWTVerifier`, `PostgresIdempotencyStore`, `lease_token`, `normalize_org_id` all name what they are. Keep `RemoteJWKSFetcher`, `DelegationClaims`, `EgressClient` at the same descriptive level — no `JWKSManager`-style fuzz.
- **WARNING (error patterns):** distributed-store `except Exception: conn.rollback(); raise` is correct rescue but loses the driver-specific exception class — callers can't distinguish a serialization failure (retryable) from a constraint violation (not). Log/raise wrapped errors preserving `type(exc).__name__` for observability.
- **OK (edge cases):** nil/empty/timeout paths are handled at every existing boundary (verified Sections 2/4). New code must preserve: `act=None` → service-account path; empty JWKS → keep prior; empty export range → valid manifest.
- **WARNING (over-engineering risk):** EXP-A's metering event schema is the one place a premature abstraction would calcify — the envelope (`type`, `org_id`, `cluster_id`, `seq`, `payload`, `occurred_at`) must be generic, but the *plane-side* consumer should not speculate on event types beyond records/approvals/metering for v1. YAGNI boundary stated.
- **WARNING (under-engineering risk):** the egress buffer must be durable — a restart must not lose buffered events. **Resolution (outside review M6):** the buffer lives in a **SQLite sidecar** (`sdk_egress_queue.db`, WAL mode) regardless of record-store backend — Redis `EX` TTLs + `maxmemory` eviction cannot meet restart-durability, so a Redis-table buffer is disqualified. On PG/SQLite record stores the sidecar write shares the record transaction (I-2 same-tx); on Redis deployments the sidecar enqueue precedes the record write, with a reconcile pass covering the gap window — documented degradation, explicit in the contract.

**Decision gate:** all findings map to contract requirements inside accepted scope — task-carried, no new user decisions. `PLANE-LAYOUT` pending row unaffected.

## Section 6: Test Review

**Diagram of new things → required coverage:**

```
  NEW THING                    | UNIT | INTEGRATION | SYSTEM/E2E | STATUS
  -----------------------------|------|-------------|------------|--------------
  RemoteJWKSFetcher            |  ✔   |  ✔ (mock    |      —     | NO TESTS YET
  (parse, TTL, stale-cache,    |      | JWKS server)|            | — draft headers
  allowlist/SSRF, atomic swap) |      |  fixture    |            |   below
  DelegationClaims (act parse, |  ✔   |      —      |      —     | NO TESTS —
  delegation_policy, org binding, depth) |      |             |            | verify-only leg
  AsyncPG/Redis stores         |  ✔   |  ✔ (contract|  —         | NO TESTS —
  (14-method contract parity   |      | suite shared|            | optional extras
  vs sync, cancel-safety I-3)  |      | w/ sync)    |            | gate CI
  AuditExporter + manifest     |  ✔   |  ✔ (org-iso,|      —     | NO TESTS
  checksum + verify cmd        |      |  tamper det)|            |
  ManifestRegistry (versioned  |  ✔   |  ✔ (concur- |      —     | NO TESTS
  manifests, diff, rollback)   |      |  rent 409)  |            |
  EgressClient + buffer        |  ✔   |  ✔ (same-tx |  —         | NO TESTS —
  (I-2, backoff, drop+marker,  |      |  enqueue,   |            | plane API is
  dedupe)                      |      |  plane-down)|            | stubbed
  ControlPlane ingestion +     |  ✔   |  ✔          |  ✔ (self-  | NO TESTS —
  Stripe webhooks + org keys   |      |             |  host pkg  | new service
  EvalReportCard               |  ✔   |      —      |      —     | NO TESTS —
  (deterministic score,        |      |             |            | needs rubric
  INCOMPLETE on failure)       |      |             |            |
  Metadata-derived version     |  ✔   |      —      |      —     | EXISTS AS
  asserts (EXP-F)              |      |             |            | BUG — 2 red
```

**Key test headers (drafted within accepted scope):**

- `test_jwks_fetch_refreshes_kid_map_and_preserves_prior_on_empty` — rotation ride-through: fetch v1 map → kid rotates upstream → fetch v2 → old-kid tokens still verify while cached; empty `keys[]` response must not evict prior map. `no_claim=real IdP acceptance (mocked HTTP fixture; unit+integration only)`.
- `test_jwks_kid_miss_triggers_background_refresh_not_blocking_fetch` — the Section 2 CRITICAL rule: measure that verify_token with unknown kid returns in <10ms and emits refresh trigger, never a synchronous HTTP call. `no_claim=latency bound approximate (asserts non-blocking, not ms-precision)`.
- `test_delegation_claims_actor_scoped_to_same_org` — hostile: crafted `act.sub` in org_b while token org_claim=org_a → 403, event audit-logged. `no_claim=none beyond protects`.
- `test_async_store_contract_parity_with_sync` — run the existing 14-method scenario suite twice (sync+async adapters) asserting identical state transitions and error codes. `no_claim=driver-level behavior (fake conn factory; contract parity proven, driver quirks not)`.
- `test_async_pg_cancelled_task_does_not_poison_pooled_conn` — I-3: cancel mid-commit; next op on pooled conn succeeds clean. `no_claim=none beyond protects`.
- `test_egress_record_and_buffer_enqueue_are_same_transaction` — I-2: kill between simulated commit points; replay must show either both or neither. `no_claim=crash-injection approximate (fault-injected tx boundary, not SIGKILL)`.
- `test_audit_export_tamper_byte_detected_by_verify_command` — flip one byte in JSONL → manifest verify fails; truncate file → chain break detected. `no_claim=integrity only, authenticity declined per D11`.
- `test_export_cross_org_denied` — org_a key + `?org=org_b` → 403 (mirror T-01). `no_claim=none beyond protects`.
- `test_manifest_concurrent_same_version_publish_409` — two publishes of v3 → one 409, no silent supersede. `no_claim=none beyond protects`.
- `test_eval_report_card_deterministic_same_tree_same_score` — seeded run → identical score bytes. **Contract (outside review L11):** the card records quantized pass/fail per `--check` threshold dimension + bucketed metrics (p50/p95 bands), not raw measured values — raw p95/rps vary run to run and `gateway_overhead_p95 < 15ms` can flake on slow CI. Determinism applies to the quantized card bytes. `no_claim=score value meaningfulness (determinism proven, rubric quality is design)` .
- `test_version_asserts_derived_from_metadata` — replaces pins at `tests/test_v03_enterprise_evolution.py:320,461` — asserts against `importlib.metadata`/manifest source of truth, not literals. `no_claim=none beyond protects`.

**Assertion-check sweep:** 2 stale assertions (`app_version == "0.3.0"`, `len(__all__) == 37`) — exact-count pins translated from semantic requirement "manifest version and export count match package metadata" — correct fix is metadata-derived equality, NOT updating literals to "0.4.0"/41 (that re-creates the pattern bug). Carried into EXP-F.

**Test ambition check:**
- 2am-Friday confidence test: `test_async_store_contract_parity` + JWKS ride-through — the two places a silent divergence hurts most.
- Hostile-QA test: `test_delegation_claims_actor_scoped_to_same_org` (crafted act escalation) + JWKS poisoned-doc fixture.
- Chaos test: plane-down-for-24h egress buffer saturation → gap_marker + gateway unaffected; IdP down → stale JWKS + known-kid traffic continues.

**Pyramid check:** existing suite is integration-heavy via TestClient — healthy. New work keeps the same shape: ~12 unit files, ~5 integration fixtures, 1 system test (self-host plane smoke). Not inverted.

**Flakiness risks:** JWKS TTL tests must use injectable clock (jwt_auth already passes `now` — keep pattern); async cancel tests must use `asyncio.Event` handshakes not `sleep()`; mock JWKS/ingestion servers must be local fixtures — forbid real egress in tests (add a socket-block fixture or marker).

**Load/stress:** async store throughput benchmark vs sync baseline (prove the claimed concurrency win, not just absence of regression); egress flush rate under 10k buffered events; export stream of 100k rows memory-bound.

**LLM/prompt changes:** none in this scope — no eval suite applies.

**Decision gate:** all listed tests are directly required by accepted-scope contracts (D4–D13) — carried to registries/tasks. No re-asking. Two genuinely new verification-scope items (async-store throughput benchmark, plane self-host smoke test) are marked: benchmark is inside D6's accepted "completes the store matrix" claim; self-host smoke is inside D13's accepted packaging. No new user decisions needed.

## Section 7: Performance Review

- **N+1:** Audit export must stream via cursor/batched fetch, not per-record queries — flagged as contract (S4). `/mcp/records` cursor pagination remains a pending delight; export can't reuse the unpaginated path for large ranges.
- **Memory:** JWKS key map is small (<100 kids); egress buffer is DB-backed (not in-memory — durability rule S5); export streamed (constant memory contract); manifest diffs bounded by version-count. OK.
- **Indexes:** new egress buffer table needs `(flushed, seq)` covering index for the flusher's read pattern; manifest versions need `UNIQUE(org_id, name, version)`; export range scan uses `iter_records_range` over existing `(org_id, seq)` ordering — no new index needed if seq-ordered range.
- **Caching:** JWKS cache is the feature; add manifest read cache (published manifests are immutable → trivially cacheable); never cache export payloads (correctness over speed).
- **Background job sizing:** JWKS refresh ~10–50KB payload every TTL minutes — trivial; egress flusher batch ~500 events/flush; export is the only unbounded job → range cap + async job for large ranges (S4 gap carried).
- **Slow paths (top 3):** (1) export generation — p99 bound only via streaming + range cap; (2) egress flush batch — target <500ms/batch at plane; (3) async store ops — must not regress vs sync p50=0.481ms WAL commit baseline; benchmark required (S6).
- **Hot-path guard:** `verify_token` runs per request — delegation-claims extraction is O(1) dict access; JWKS is a cached dict read; **zero new I/O allowed on the verify path** (the Section-2 critical rule restated as a perf invariant).
- **Connection pools:** asyncpg pool sizing is caller-configured (same as sync conn_factory pattern); egress client reuses a shared `AsyncClient` (pattern established in prior eng review R4).

**Decision gate:** all items are contract requirements inside accepted scope; no new decisions.

## Section 8: Observability & Debuggability Review

- **Metrics (new, all OpenMetrics-consistent):** `jwks_fetch_errors_total`, `jwks_cache_age_seconds`, `jwks_refresh_total`, `egress_buffer_depth`, `egress_flushed_total`, `egress_dropped_total` (+`gap_marker` count), `export_bytes_total`, `export_duration_seconds`, `manifest_publish_total`, `delegation_denied_total`, `store_health_probe_failures_total` (from S2 warning).
- **Logs:** structured entries at every new boundary — JWKS fetch (url-hash, kid count, latency, result), egress flush (batch size, status, retry count), export (org, range, entry count, duration), manifest publish/rollback (actor, version). Log what was attempted with org/request context — consistent with existing redacted JSON logs.
- **Tracing:** egress events carry the producing request's `request_id`/trace context — a missing event must trace back to the record that should have produced it (I-2 debugging).
- **Alerts:** `jwks_cache_age_seconds > stale_max_age` (auth-degradation warning), `egress_buffer_depth > 80%` bound, egress circuit-breaker open, sustained `store_health_probe_failures`, `delegation_denied_total` spike (attack signal).
- **Dashboards:** EXP-A's plane IS the multi-cluster dashboard — per-cluster health, buffer depth, metering totals must be first-class panels, not an afterthought page.
- **Debuggability (3-weeks-later test):** gap_marker events explain dropped window; export manifests are self-describing (range+org+count in filename); every record carries sub+act for OBO forensics. OK.
- **Admin tooling:** JWKS force-refresh as a CLI/store-level operation (avoid a new admin route — surface minimization); org-ingestion-key revoke+rotate runbook; egress drain on graceful shutdown (flush-then-exit with bounded wait).
- **Runbooks:** IdP-rotation-during-outage (pinned emergency key path), plane-outage reconciliation (gap_marker → billing audit), async-store pool exhaustion.
- **EXPANSION addition (joy-to-operate):** a single `sdk.diagnostics()` call that already powers `/mcp/diagnostics` extended to include egress buffer state + JWKS cache age — the operator's one-stop health answer.

**Decision gate:** no new decisions; observability requirements carried to tasks.

## Section 9: Deployment & Rollout Review

- **Migration safety:** all new tables (egress buffer, manifest versions) follow the existing `CREATE TABLE IF NOT EXISTS` pattern — additive, backward-compatible, no locks on hot tables. Zero destructive migrations.
- **Feature flags:** every expansion lands behind opt-in config — JWKS fetcher (static keys remain the default path), egress client (default off), delegation claims (per-route opt-in), async stores (opt-in extras import). Default-off posture preserves the zero-external-services invariant.
- **Rollout order (CRITICAL):** **v0.4.0 lands FIRST** — commit the 32-file diff + the metadata-derived test-assert fix (EXP-F's first task) before any expansion code. Keeps the reviewable diff bounded and the suite green at every commit. Then: EXP-C (JWKS) → EXP-B (delegation claims — depends on verifier seam) → EXP-D (async stores, independent) → EXP-E (manifests+export, independent) → EXP-F (packaging, depends on green suite) → EXP-A (largest, last; plane code per PLANE-LAYOUT).
- **Rollback plan:** config flips for all SDK-side features (S1). Plane service rolls back independently (its own deploy). No data-migration reversibility needed except plane-side store.
- **Deploy-time risk window:** mixed-version pods — new tables created by new pods are ignored by old pods (additive); JWKS fetcher rolling out across pods needs no coordination (per-pod cache).
- **Environment parity:** **GAP** — PG/Redis stores have no live-service integration env (structural verification only, per reality row P2). Add a docker-compose or testcontainers lane for real PG+Redis before the multi-pod production claim hardens; required for EXP-D's parity proof too.
- **Post-deploy verification:** first 5 min — `/mcp/health` 200, JWKS cache age sane if enabled, egress buffer depth 0/draining; first hour — `benchmarks/run_benchmarks.py --check` + eval report card (EXP-F is itself the smoke artifact).
- **Smoke tests:** the existing `--check` gate + new report card; self-host plane gets a container-boot smoke (D13 packaging).
- **EXPANSION addition (routine shipping):** EXP-F's publish checklist IS this section's deliverable — version bump → tag → PyPI build → npm build → provenance attest → report card artifact attached to release notes.

**Decision gate:** ordering rule (v0.4.0 commits first) is a workflow requirement, not a scope change — recorded. Env-parity gap is real but within EXP-D's accepted testing scope. No new decisions.

## Section 10: Long-Term Trajectory Review

- **Technical debt:** (a) `sdk.py` monolith — pre-existing, worsens with every route added; route-registry extraction is the highest-leverage debt payment in this plan. (b) `PLANE-LAYOUT` undecided — the plane's code location shapes repo structure for years; pending row flagged for user. (c) Unsigned-export D11 is documented product debt (acceptable — upgrade path exists).
- **Path dependency:** delegation-claims leg deliberately designed to accept the deferred RFC 8693 leg (same `act` claim semantics — verify-only now, exchange endpoint later without rework). Good forward design.
- **Knowledge concentration:** ADRs 001–005 already carry the "why"; this wave needs ADR-006 (expansion wave: plane architecture, OBO model, export format) — task-carried. New engineer in 12 months reads ADRs + THREAT_MODEL.
- **Reversibility:** SDK features 5/5 (config flips); async stores 5/5 (drop-in alternative classes); manifests/export 5/5 (new routes); plane 3/5 (provisioned data lives in plane — industry-normal); self-host packaging 4/5.
- **Ecosystem fit:** consistent — same zero-dep/Protocol/typed-error conventions extended, no framework deviations introduced.
- **The 1-year question:** a new engineer understands the store matrix + JWT seam quickly; the plane is the only piece that can't be learned from this repo alone if PLANE-LAYOUT resolves to sibling — another reason to prefer in-repo `control_plane/`.
- **What comes after (platform potential):** the egress event envelope is the primitive for fleet config push, remote kill-switch, and marketplace installs; versioned manifests are the substrate for a tool marketplace; the report card is the seed of a certification program. The trajectory holds — each accepted item builds on the last.
- **Retrospective on scope:** all six acceptances are load-bearing for the 10x vision except EXP-D (accepted against recommendation — defensible as matrix completion, lowest risk of the set). No rejected expansion was load-bearing (none rejected).

**Decision gate:** `PLANE-LAYOUT` remains the single open strategic row — surfaced in the report. No other new decisions.

## Section 11: Design & UX Review

**UI scope detected** — existing `/mcp/console` (1,101 LOC HTML), EXP-A control plane (new UI product), EXP-F report card (shareable artifact). Evaluating.

- **Information architecture (plane):** operator opens → fleet health summary first (clusters, buffer depth, alerting, **pending-approval badges per D28**) → **cluster drill-down second (D26: Fleet→Cluster→Org→Records; org is a cross-cluster filter, not a level)** → records/approvals third → billing last. Reuses console.py's proven IA at fleet scale — consistent.
- **Interaction state coverage map:**
```
  FEATURE                  | LOADING | EMPTY          | ERROR             | SUCCESS | PARTIAL
  -------------------------|---------|----------------|-------------------|---------|--------
  Console (existing)       |aria-busy| zero records   | store degraded    | records | partial replay
  Plane fleet view         | spinner | no clusters    | cluster offline   | grid    | degraded badge
  Plane records/approvals  | paginate| empty org      | ingestion lag     | table   | gap_marker flag
  Org-key provisioning     | form    | no keys        | revoked key       | issued  | expiring badge
  Billing/Stripe           | meters  | free tier      | webhook failed    | invoice | dunning state
  Audit export             | progress| zero-count     | aborted export    | manifest| partial=abort
  Eval report card         | progress| n/a            | INCOMPLETE dims   | scored  | failed dims shown
  Egress buffer (D29)      | filling | empty queue    | saturated: gap_marker | draining | circuit-breaker open → recovered
  Connect ceremony (D31)   |listening| no clusters yet| key rejected      | cluster named | pull: container pending
  Operator login (D36)     | spinner | n/a            | bad creds / SSO err| session  | locked-out
  Billing flat track (D32) | license | no license     | invalid/expired/grace | active | n/a
  Billing metered (D32)    | meters  | free tier      | webhook failed    | invoice | dunning state
```
  GAPS: plane empty states + degraded-cluster badge + dunning path are the three most-forgotten states — specified above.
- **User journey coherence:** operator arc = install SDK → (opt-in) **6-step connect ceremony (D31): topology picker (push/pull) → org-key mint (copy-once) → config snippet → live 'listening for first event' wait state → first-event confirmation → name cluster; X-Org-Id↔plane-org binding incl. 'default' handling** → watch first cluster appear → **choose billing track (D32: flat license vs metered — PERSUADE surface)** → see first rollback preview → receive first invoice. **Freshness contract (D30): per-cluster 'last ingest Ns ago' + approval-row TTL countdowns (amber <120s) + stale-data banner when ingest lag >2× flush interval.** The "they thought of that" moment: plane shows the SDK's own measured benchmark deltas per cluster — the governance data sells itself.
- **AI slop risk:** MODERATE-HIGH (design-review upgrade) — shadcn/Radix defaults ARE the generic-SaaS-in-slate failure mode until DESIGN.md lands; 'extend console.py's aesthetic' was a mood, not a system. **Typography (D33): plane = IBM Plex Sans UI + JetBrains Mono data, 13px/1.45 (spec stack canonical); console.py keeps system-ui + ui-monospace as a documented zero-build constraint — named constraint, not drift.**
- **DESIGN.md alignment:** none exists in repo — console.py's existing style (system fonts, dense tables, zero-build) is the de-facto design system; document it or accept drift between console and plane.
- **Responsive intention (D35):** console is desktop-operator-focused; plane **Approvals queue gets the full mobile pass (approve before TTL expiry from a phone) + billing/settings** as planned; fleet/records stay desktop-primary. **44px touch targets where interactive** (console ships 40px — plane meets the standard).
- **Accessibility:** existing WCAG console tests set the bar — plane inherits: keyboard nav through tables, ARIA on status badges, contrast ≥ AA on health colors (red/green badges need a non-color signal too).
- **EXPANSION additions (inevitable feel):** (a) rollback preview rendered as a visual before/after diff in-plane (the product's signature move — make it the visual centerpiece); (b) "replay this exact agent request" button on any record row — the demo moment that sells.
- **30-min UI touches:** copy-as-curl on records rows; JSON pretty-print toggle; org-switcher keyboard shortcut; last-fetch timestamp on JWKS panel.

**User flow diagram:**
```
  login (D36) → Fleet Health ──degraded──→ Cluster Detail ──record──→ Action Record
     │   pending-approval badges (D28)      │                        │
     │   last-ingest freshness (D30)        │                        ├─→ Rollback Preview → Confirm†
     ├─→ Approvals queue (expiry-ordered)   │                        └─→ Export Range → manifest
     ├─→ Org Keys (provision/revoke)        └─→ Buffer Depth → 5 states (D29)
     ├─→ Billing: track select (D32)             (†pull-gated per D27 —
     └─→ Connect ceremony (D31)                    push clusters read-only
                                                   + deep-link console)
```

**Recommendation (RESOLVED — ran 2026-11-29):** `/plan-design-review` ran; D38 makes the spec rewrite + DESIGN.md (T11a) a gate on all plane UI code (T11b).
**Post-implementation:** `/design-review` on the live plane + console.

**Decision gate:** no new decisions; design requirements carried to tasks. PLANE-LAYOUT and DESIGN.md-extraction noted as pending items.

## Outside Voice Integration (Native Fallback — in-host subagent)

**Coverage record:** `codex` (`plan-review`) STATUS=`unavailable` — catalog model `gpt-6.2-astra` returned `MODEL_UNUSABLE` (service tier `priority` unsupported). Provider failure routed to the bounded native fallback: 5-min host timer + read-only in-host subagent with the same prepared prompt. The subagent completed within the bound, VERDICT: FINDINGS, 13 findings. **Per coverage rule: native findings count as integrated findings but never as outside coverage — `OUTSIDE COVERAGE` remains `unavailable`.**

| # | Severity | Finding | Disposition |
|---|----------|---------|-------------|
| C1 | Critical | EXP-C scoped on false premise — Python `JWTVerifier` is HS256 + `custom_signature_verifier` only; JWKS useless without asymmetric verify; EXP-B Python leg dead too. Verified in `jwt_auth.py:96-114`. | **RESOLVED — D15** (user): optional `cryptography` extra adds RS256/ES256 + `public_keys_by_kid` on Python; EXP-C re-estimated +~1d; EXP-B unblocked. TODOS.md:29-30 overclaim corrected. |
| C2 | Critical | EXP-A XL monetization build before any distribution/validated demand; no go/no-go gate. | **Disagreement preserved** — this re-argues the phasing recommendation declined at D9 (`Full build here`); reviewer agreement is not new evidence. Recorded verbatim per integration rule. |
| H3 | High | "Implementation-ready" but no tasks/registry/verdict section. | **Premise corrected** — Required Outputs (tasks, registries, verdict) are produced next in this workflow, post-outside-voice; reviewer lacked the sequence context. |
| H4 | High | `may_act` presupposes an authz/grant model that doesn't exist. | **RESOLVED** — `delegation_policy` host-supplied callback (same pattern as `custom_signature_verifier`); SDK never owns a grant store; default-deny without callback; extraction+org-binding+audit-propagation ship regardless. |
| M5 | Medium | No range-read primitive; export needs `iter_records_range` across 6 backends; Redis TTL gaps. | **RESOLVED** — contract amendment applied (Section 4/7 text); Redis best-effort gap semantics documented. |
| M6 | Medium | Egress-buffer durability unsatisfiable on Redis backend (TTL/eviction). | **RESOLVED** — SQLite sidecar `sdk_egress_queue.db` (WAL) for all backends; Redis path uses enqueue-then-record + reconcile, degradation documented. |
| M7 | Medium | `control-plane-ui-spec.md` is a stale Next.js spec for a different product; contradicts S11; plane authn unspecified. | **RESOLVED — D17** (user): Next.js rewrite retained the React/shadcn stack; spec must be rewritten for ingestion API, push/pull, self-host packaging, plane operator authn — rewrite is an EXP-A task. |
| M8 | Medium | Effort roll-up omitted review-mandated remediation. | **RESOLVED** — roll-up amended (route-registry extraction, THREAT_MODEL, ADR-006, TODOS rewrite, env lane, DESIGN.md, plane internals, spec rewrite, crypto extra): ~9.5–14wk human / ~2–3wk CC. |
| M9 | Medium | Self-host plane defeats metered billing — D13 topology vs D3 pricing contradict. | **RESOLVED — D16** (user): both models offered — flat-no-egress or metered-with-egress, customer chooses. |
| M10 | Medium | Vendor compliance surface absent (DPA/retention/residency for plane-held tenant data). | **RESOLVED** — EXP-A scope note: data-handling terms (DPA, retention, residency) required for A-07 asset; procurement blocker for regulated buyers. |
| L11 | Low | Report-card determinism contradicts measured metrics; p95 SLO can flake. | **RESOLVED** — card = quantized pass/fail over `--check` thresholds + bucketed metrics; determinism applies to quantized bytes. |
| L12 | Low | P2 premise marked "verified" without live PG/Redis test. | **Already satisfied** — premise row reads `verified (structural; no live PG/Redis test)`; no change needed. |
| L13 | Low | Python requires numeric `exp`, TS treats as optional — OBO parity divergence. | **RESOLVED** — EXP-B contract note: delegation tokens MUST carry `exp`; parity test covers both verifiers. |

**Additional EXP-A scope notes from integration:** (a) billing is dual-track per D16 — plane ships both license-key validation (flat, no phone-home) and a billing-egress path (metered); (b) data-handling terms (DPA/retention/residency) per M10; (c) `control-plane-ui-spec.md` rewrite + plane operator authn per D17/M7 — carried to `/plan-design-review` as a flagged input.

**Cross-model tension:** none — no completed outside review; all 13 findings are single-source (native fallback). C2 re-argues a declined recommendation and is preserved as disagreement, not reopened.

## Implementation Tasks

Synthesized from this review's findings. Each task derives from a specific
finding above. Run with Claude Code or Codex; checkbox as you ship.

- [ ] **T1 (P1, human: ~3h / CC: ~15min)** — release — Land v0.4.0: commit the 32-file diff; fix the 2 stale version-pin asserts to derive from package metadata (EXP-F scope)
  - Surfaced by: Step 0 audit — `test_v03_enterprise_evolution.py:320` + `:461` red on `"0.3.0"`/37-export pins; Section 9 rollout order (v0.4.0 lands FIRST)
  - Files: `tests/test_v03_enterprise_evolution.py`, all v0.4.0 files (already written)
  - Verify: `pytest` 36/36 green at the commit
- [ ] **T2 (P1, human: ~2d / CC: ~2h)** — architecture — Extract route registry from `sdk.py` (1,870 LOC monolith) into `routes/` modules BEFORE EXP-E/A add surface
  - Surfaced by: Section 1/5 WARNING — sdk.py is the coupling sink; outside review M8
  - Files: `src/agent_native_sdk/sdk.py`, new `src/agent_native_sdk/routes/`
  - Verify: all 14 `/mcp/*` routes still mounted; `pytest` + `mypy --strict` + `ruff` clean
- [ ] **T3 (P1, human: ~2d / CC: ~45min)** — auth — EXP-C: JWKS fetcher (TTL + stale-while-error, kid-miss background refresh, SSRF allowlist/TLS) + Python `[crypto]` extra adding RS256/ES256 + `public_keys_by_kid` (D15)
  - Surfaced by: D5/D15; Section 2 GAP (no synchronous in-request JWKS fetch); outside review C1
  - Files: `src/agent_native_sdk/jwt_auth.py`, new `src/agent_native_sdk/jwks.py`, `typescript/src/jwt.ts`, `pyproject.toml`
  - Verify: new tests — RS256 round-trip on both runtimes, kid-miss triggers background fetch, unknown kid fails closed
- [ ] **T4 (P1, human: ~1.5d / CC: ~30min)** — auth — EXP-B: delegation claims (`sub`+`act`) verify/propagate + `delegation_policy` host callback (default-deny) + `exp` parity contract
  - Surfaced by: D4/D10; Section 3 S-3 org-binding; outside review H4 + L13
  - Files: `src/agent_native_sdk/jwt_auth.py`, `src/agent_native_sdk/sdk.py` (middleware), `typescript/src/jwt.ts`
  - Verify: tests — malformed `act` → 401, `delegation_policy` deny → 403 audit-logged, `act` propagates to audit records, exp-less OBO token fails both runtimes
- [ ] **T5 (P2, human: ~1d / CC: ~25min)** — stores — EXP-D: asyncpg/redis.asyncio wrappers in `distributed_stores_async.py` (import isolation preserves zero-mandatory-deps)
  - Surfaced by: D6; Section 5 WARNING (optional-import boundary)
  - Files: new `src/agent_native_sdk/distributed_stores_async.py`, `pyproject.toml` extras
  - Verify: same 14-method `IdempotencyStore` contract parity tests; `pip install agent-native-sdk` still imports with no asyncpg
- [ ] **T6 (P2, human: ~2d / CC: ~40min)** — governance — EXP-E: versioned tool manifests + audit export + `iter_records_range` across 5 impls + unsigned export + SHA-256 checksum manifest
  - Surfaced by: D7/D11; Section 4 (streaming snapshot semantics); outside review M5
  - Files: `src/agent_native_sdk/store.py` (+6 backends), `src/agent_native_sdk/sdk.py` (export route, admin-scoped + org filter), `typescript/src/`
  - Verify: streaming 100k-row export memory-bound; checksum manifest recompute passes; Redis gap semantics documented + counted
- [ ] **T7 (P2, human: ~1d / CC: ~30min)** — release — EXP-F: eval report card (quantized pass/fail over `--check` thresholds) + PyPI/npm publish checklist
  - Surfaced by: D8; outside review L11 (determinism = quantized bytes only)
  - Files: `benchmarks/`, `scripts/`, release docs
  - Verify: `test_eval_report_card_deterministic_same_tree_same_score` — identical quantized card bytes across runs
- [ ] **T8 (P2, human: ~1d / CC: ~30min)** — docs — Rewrite THREAT_MODEL.md (new boundaries: JWKS egress/SSRF, `act` claim, egress client, export, plane ingestion) + ADR-006
  - Surfaced by: Section 3; outside review M8
  - Files: `THREAT_MODEL.md`, `docs/adr/006-*.md`
  - Verify: STRIDE rows cover all five new boundaries; ADR records D9–D17
- [ ] **T9 (P2, human: ~0.5d / CC: ~15min)** — docs — Rewrite TODOS.md: accepted deferrals removed, RFC 8693 + automated publish workflows stay deferred
  - Surfaced by: 0G ceremony; D10 follow-on text; spec-review launches
  - Files: `TODOS.md`
  - Verify: no stale "deferred" entries for EXP-A/C/D; JWKS overclaim already corrected this run
- [ ] **T10 (P2, human: ~1d / CC: ~30min)** — tests — PG/Redis env-parity lane (docker-compose or testcontainers) for live multi-pod verification
  - Surfaced by: Section 9 GAP; reality row P2 structural-only; required for EXP-D parity proof
  - Files: `docker-compose.test.yml` or `tests/testcontainers/`, CI config
  - Verify: integration lane runs real PG+Redis contract tests green
- [ ] **T11 (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A XL: hosted control plane (ingestion API + per-org keys + replay protection) + opt-in push egress (SQLite-sidecar buffer, `gap_marker`, bounded drop) + pull via self-hostable artifact (container/Helm) + dual-track billing (flat license no-phone-home OR metered-with-egress, D16) + Next.js UI rewrite (D17, spec rewrite incl. plane authn) + compliance terms (M10)
  - Surfaced by: D3/D9/D12/D13/D16/D17; Sections 1–11; outside review C2/M6/M7/M9/M10
  - Files: `control_plane/` or sibling (PLANE-LAYOUT pending, owner: Justin Mafie), `src/agent_native_sdk/egress.py`, `docs/designs/control-plane-ui-spec.md` (rewrite)
  - Verify: ingestion auth + replay tests; buffer survives restart; license + metered paths both function; plane container boots (self-host smoke)
- [ ] **T12 (P3, human: ~0.5d / CC: ~15min)** — design — Extract DESIGN.md from console.py design language; carry plane-UI inputs (empty states, degraded-cluster badge, dunning path) to `/plan-design-review`
  - Surfaced by: Section 11; outside review M7
  - Files: `DESIGN.md` (new), `docs/designs/control-plane-ui-spec.md`
  - Verify: DESIGN.md lists console tokens; design review ingests the flagged inputs

_No new tasks invented beyond findings; delights 2–6 remain pending opt-in (owner: Justin Mafie), EGRESS-TRANSPORT delegated to implementer._

## Eng Review — Step 0 Audit (2026-11-28, second pass)
Review target: this plan's re-review section (v0.4.0 remediation + accepted
expansion EXP-A–F). Report file: this file.

**Eng-review scope record:** feature answers: none (no cuts proposed — all scope
explicitly user-approved D3–D9); structure: A) Original arrangement (D20 — separate
ingestion API service retained for independent scaling); accepted scope: EXP-A–F +
remediation tasks, unchanged; pending remedies: PLANE-LAYOUT, route-registry
extraction depth, contract amendments from Scope Challenge findings.

### R-PLANE: control-plane code location (PLANE-LAYOUT)
Finding: SC-1, INFORMATIONAL, confidence 10/10 — decision was never asked; owner Justin Mafie
Plan baseline: unresolved — "control_plane/ (or sibling package — PLANE-LAYOUT pending)"
Runtime evidence: repo is a single package + typescript/ dir; D20 chose separate API service; T11 files listed as `control_plane/` or sibling
Comparison grid:
| Choice | Current | A | B | C |
|---|---|---|---|---|
| location | pending | in-repo control_plane/ | sibling repo | in-repo control-plane/ dir (typescript/-style) |
| version coupling | — | same semver cadence as SDK | independent | independent |
| single-repo learnability | — | yes (1-year question favors it) | no | yes |
Question D21: Where does the control-plane code live?
Header: Plane layout
Options:
A) In-repo control_plane/ — Python-package-style top-level dir, versioned with the SDK
B) Sibling repo — independent repo, own CI/versioning
C) In-repo control-plane/ — typescript/-style directory, independent toolchain in same repo

State: approved
Actual answer: C) In-repo control-plane/ — typescript/-style directory, independent toolchain, same repo (D21)
Accepted scope: control plane lives at control-plane/ (own package.json/CI lane, own versioning)
History: carried from Section 1 (PLANE-LAYOUT row, owner Justin Mafie); resolved D21 matched recommendation


Review target: this plan's re-review section (v0.4.0 remediation + accepted
expansion EXP-A–F). Report file: this file.

### Premise table (factual claims the eng review relies on)

| premise | claim | file:line receipt | verdict |
|---|---|---|---|
| Python JWT HS256-only | `allowed_algorithms: frozenset({"HS256"})` | src/agent_native_sdk/jwt_auth.py:106 | VERIFIED |
| TS JWT has RS256 + kid map | `publicKeysByKid`, RS256 branch | typescript/src/jwt.ts:79,94,131 | VERIFIED |
| No range-read primitive | only `list_recent_records(limit=50)`; `iter_records_range` grep empty | src/agent_native_sdk/store.py:175,847,1413 | VERIFIED |
| JWKS is net-new | no `jwks`/`well-known` route in sdk.py or TS index | grep both files: empty | VERIFIED |
| pyproject HAS optional-dependencies | `[project.optional-dependencies]` dev extra exists | pyproject.toml:37-43 | VERIFIED (corrects earlier "none today") |
| Delegation identity net-new | no `delegation_policy`/`may_act`/`act:` in either JWT impl | grep both files: empty | VERIFIED |
| Public surface 41 exports, 14 routes | from Step 0 audit earlier today | measured via `__all__` + route grep | VERIFIED |

unverified=0 (existing-state claims). Claims about proposed future code are
proposals, not premises.

### Reality rows

REALITY: premise-table pass — 6/6 claims verified above, unverified=0 (src/agent_native_sdk/store.py:175)
REALITY: already-done pass — no remote configured; `git log -- <named files>` clean; proposed modules (jwks, control-plane, manifest.py) absent; `list_recent_records` exists but range reader does not (src/agent_native_sdk/store.py:175)
REALITY: surface-check pass — all named existing surfaces verified (41 exports, 14 /mcp routes); `agent-native-sdk[crypto]` extra and `/.well-known/jwks.json` are proposals (pyproject has no optional-dependencies today — crypto extra is net-new)
REALITY: binding-decisions pass — plan's own `## Decision ledger` recorded set (D1–D38; gaps at D14/D18–D19/D24 are numbering artifacts of merged review rounds, not dropped decisions) is the binding set; D15–D17 override earlier defaults intentionally; zero-dep invariant carve-outs already recorded (EXP-D extras, D15 crypto extra); gstack-decision-search helper timed out → ledger read directly
REALITY: numbers pass — LOC/export/route figures `[measured: wc -l, __all__, route grep]`; benchmarks `[measured: benchmark.py run — 5363 req/s burst, −62.43% tokens]` (benchmark.py); effort roll-up `[estimated]`, flagged as such
REALITY: deferred-asks pass — no linked issue filed against this plan; nothing silently dropped
REALITY: pr-count finding — no `.gstack/ship-policy.json` → default 1 PR/wave; the rollout sequence spans many PRs (v0.4.0 commit, remediation, EXP-A–F); queue cost per extra PR is implicitly in the effort roll-up but the PR split itself isn't enumerated
REALITY: prior-art n/a — no vendored/patched deps; `cryptography` is standard
REALITY: transaction-semantics finding — control-plane Postgres + AsyncActionStorePool introduce pooled transactions; crash-robot/LIFO rollback across idle pooled connections isn't spelled out for the pool or the new plane schema
REALITY: contract-assumptions finding — Stripe webhook signature defaults, aioredis/asyncpg/`cryptography` APIs assumed from docs, not pinned; must re-check against pinned versions at implementation
REALITY: units pass — benchmark units unchanged (req/s, %); no unit change
REALITY: perf-table pass — benchmarks measured this session on this machine, 5363 req/s burst, −62.43% tokens (benchmarks/run_benchmarks.py); not interleaved base/branch — EXP-A adds a new path needing its own baseline
REALITY: dependency-fallback pass — rollout order (0I) defines what ships without each predecessor; EXP-D async extras optional
REALITY: obligation-tiers pass — T1–T12 carry P1/P2 priorities; deferred items explicitly in NOT in scope

### Eng Scope Challenge — findings & amendments (2026-11-28)

Findings (C): all INFORMATIONAL, contract-level — no feature scope cut.

| # | Finding | Severity/Confidence | Disposition |
|---|---|---|---|
| SC-1 | PLANE-LAYOUT unresolved | INFO 10/10 | RESOLVED — D21 = C) in-repo control-plane/ |
| SC-2 | Pooled-transaction semantics unspecified for AsyncActionStorePool + plane schema | INFO 8/10 | AMENDED — contract below |
| SC-3 | External-dep APIs unpinned (Stripe constructEvent, aioredis, asyncpg, cryptography) | INFO 7/10 | AMENDED — pin+verify step |
| SC-4 | PR split under 1-PR/wave default not enumerated | INFO 9/10 | AMENDED — PR cut enumerated |
| SC-5 | JWKS + Stripe webhook contracts missing canonical details | INFO 9/10 | AMENDED — contract below |

**Amendments (contract refinements inside accepted scope — no new decisions):**

1. *JWKS fetcher (EXP-C):* cache TTL (5–10min, configurable), refetch on unknown
   `kid`, rate-limited refetches (one retry per TTL window, then serve cache —
   kid-flood DoS guard). TS + Python parity.
1b. *JWKS↔verifier seam (outside review M7):* `JWTVerifier` is
   `@dataclass(frozen=True, slots=True)` (jwt_auth.py:96) — the fetcher CANNOT
   swap `_key_map` on the instance. Contract: the fetcher OWNS the key map
   (single swap point, parse-then-swap); `public_keys_by_kid` accepts
   `Mapping | Callable[[], Mapping]` — verifier reads the fetcher's snapshot
   through the callable each verify. Frozen stays.
2. *Stripe webhooks (EXP-A):* raw-body capture before JSON parse, `v1` scheme
   only, timestamp tolerance 300s, constant-time signature compare, dedupe by
   event ID, return 401 without detail.
2b. *EXP-D mechanism (D23, user):* executor-wrapped sync stores —
   AsyncIdempotencyStore wraps existing backends via run_in_executor on a
   dedicated bounded ThreadPoolExecutor (max_workers ~8, configurable);
   NO asyncpg/redis.asyncio (shared SQL/Lua verbatim). Extras [asyncio].
   NEW contract: middleware gains an await seam preferring the async store
   when configured (current call sites are sync-on-loop sdk.py:1439,1528,1653).
   `AsyncActionStorePool` corrected — no ActionStore exists; the pool wraps
   IdempotencyStore impls only.
3. *Pooled transactions (SC-2):* the async executor pool and plane Postgres schema
   use connection-scoped transactions; LIFO rollback verified against pooled +
   idle connections (crash-robot rerun on the pool path).
4. *Dependency pinning (SC-3):* pin Stripe SDK, aioredis, asyncpg, cryptography,
   Next.js versions at implementation; verify assumed APIs against pinned docs —
   contract-assumptions row.
5. *PR enumeration (SC-4):* rollout = ~7 PRs under default 1-PR/wave:
   P1 v0.4.0 diff+test fix, P2 EXP-C, P3 EXP-B, P4 EXP-D, P5 EXP-E,
   P6 EXP-F+remediation, P7 EXP-A. Queue cost: each gate adds review+CI latency;
   P7 is the multi-week tail.
6. *Actor columns + claims plumbing (outside review H4):* `sub`+`act` written
   to every record requires a schema migration — new actor fields on
   StoredIdempotencyRecord across SQLite (+_needs_v2_rebuild), PG (ALTER
   TABLE), Redis JSON, InMemory, TS record — AND claims plumbing:
   authenticate_request_org must return claims (not str) threaded through
   _resolve_bound_org → _ActionContext → commit_execution signature.
   Added to T4 scope.
6b. *Delegation seam (outside review M10):* `delegation_policy` signature is
   `(claims, action_spec) -> bool`, evaluated POST-dispatch in the middleware
   (_dispatch_*) — verify_token never sees the action; deny-closed on
   callback exception.
6c. *Pull-leg contract (outside review M11):* plane pulls
   `GET /v1/records?org_id=<id>&since_seq=<watermark>&limit=<n>` authenticated
   by the org-scoped key; watermark = last-returned seq checkpointed per org.
6d. *Export auth (outside review M10):* org-scoped key + mandatory range
   bound — there is no "admin" tier today; do not invent one.
6e. *Manifest store (outside review M10):* manifest versions persist in the
   SAME backend family as records (org-namespaced rows/tables), keeping
   export's same-backend range read consistent.
6f. *D22 sequencing (outside review M8):* the pinned-contract suite
   (test_route_mount_map.py + test_jwt_vectors.py) is its own task landing
   BEFORE routes/ extraction and JWT changes — reordered in the task list.
6g. *Asserts + shim (outside review M9):* metadata-derived __all__ count is
   impossible — asserts become required-symbol presence + src-vs-shim __all__
   parity check (python/agent_native_sdk/__init__.py shim diverges silently,
   e.g. healthcheck); env-parity lane reordered before EXP-D (L15);
   aioredis → redis-py ≥4.2 (aioredis deprecated); the index is
   (org_id, seq) matching iter_records_range(org_id, seq_lo, seq_hi);
   pyproject.toml:37 already has [project.optional-dependencies] (dev) —
   premise row corrected.
6. *PLANE-LAYOUT (D21):* plane code at `control-plane/` (typescript/-style dir,
   own toolchain + versioning); ingestion API service separate per D20.

**Scope result: scope accepted as-is** (no reduction) — MODE: FULL_REVIEW.

### R-REGRESS: regression contract for refactor + security-module changes
Finding: T-REG, CRITICAL, confidence 9/10 — sdk.py:909-996 (14 mounts) and
jwt_auth.py (zero Python test coverage) both modified by approved scope
Plan baseline: EXP-F + remediation require route extraction and JWT changes; no
regression contract specified
Runtime evidence: tests/ has 35 tests covering ~10 of 14 routes; zero jwt_auth tests
Comparison grid:
| Choice | Current | A | B | C |
|---|---|---|---|---|
| route coverage | ~10/14 tested | 14/14 mount-map golden + middleware order | mount assertion only | E2E smoke |
| jwt_auth coverage | 0 Python tests | golden-vector suite (port TS vectors) | HS256 happy path only | none new |
| when | — | before refactor lands | with refactor | after |
Question D22: What regression contract pins existing behavior before the refactor?
Header: Regression gate
Options:
A) Full pinned contract — mount-map golden (all 14 routes + middleware order +
envelope) + Python JWT golden-vector suite (port TS vectors); lands BEFORE refactor
B) Extend existing — route-mount assertion + HS256 happy-path test only
C) E2E smoke — boot app, hit key routes, compare status codes post-refactor

State: approved
Actual answer: A) Full pinned contract (D22 — matched recommendation)
Accepted scope: route mount-map golden (14 routes + middleware order + envelope)
+ Python JWT golden-vector suite (HS256, kid rotation, custom verifier, expiry/aud),
landing before the refactor
History: —

## Eng Review — Section 1: Architecture

### System diagram (post-expansion)

```
Agent (LLM)                ┌──────────────────────────── THIS REPO ────────────────────────────┐
    │                      │                                                                  │
    ▼                      │   sdk.py (1870 LOC monolith → routes/ extraction)                 │
MCP /mcp/* ──────────────► │   ├─ middleware: auth(JWT) → idempotency → dry-run → execute      │
POST /mcp/rpc ───────────► │   ├─ _run_tx: snapshot → exec → commit / abort → LIFO rollback    │
/llms.txt, /mcp/console ─► │   ├─ jwt_auth.py [+JWKS fetcher +delegation_policy +RS256 extra]  │
                           │   ├─ manifest.py (NEW: versioned manifests + checksums)          │
                           │   ├─ async_stores.py (NEW: asyncio adapters)                     │
                           │   └─ store.py/distributed_stores.py (5 backends ×2 langs         │
                           │      [+iter_records_range — contract-wide])                      │
                           │                                                                  │
                           │   egress sidecar (NEW): SQLite WAL sdk_egress_queue.db ─┐         │
                           └──────────────────────────────────────────────────────────┘        │
                                                                                          │    │
                                                     push (opt-in)                         ▼    │
                                                     pull (self-host)        ┌──────────────────┤
                                                                             ▼                  │
                                                        control-plane/ (NEW, D21 — independent │
                                                        toolchain): Next.js UI + ingestion API  │
                                                        service (D20) + Postgres + Stripe       │
                                                        + license/metered dual billing (D16)    │
                                                                             └──────────────────┘
```

### Design-twice (required — new boundaries introduced)

*Boundary under test: SDK→plane egress.* Plan shape (chosen): append-only SQLite
sidecar in the SDK process; a flush worker pushes batches to the ingestion API
with `gap_marker` on bounded drop. Alternative shape: SDK emits records onto an
internal event bus and a same-process plugin streams to the plane — no sidecar
file. The alternative hides less behind more: it couples egress durability to
process lifetime (a crash between emit and stream loses records silently) and
widens the public surface to a bus API. The sidecar shape hides durability,
batching, retry and gap-marking behind a 3-call contract
(`append`, `flush_batch`, `mark_gap`). **Pick: plan shape.**

*Red-flag screen:* (1) shallow module — none; `IdempotencyStore` is deep
(15 methods over real policy). (2) information leakage — `StoredIdempotencyRecord`
is the domain type at every backend boundary; manifest checksum format must live
in `manifest.py` only. (3) temporal decomposition — none. (4) pass-through —
async wrappers add a real semantic (executor scheduling), not pass-through.
(5) split ownership — egress buffer has one writer (flush worker); plane owns
replay protection on ingest. (6) two ways — post-EXP-C Python has builtin RS256
AND `custom_signature_verifier`; kept deliberately — custom verifier is the
documented escape hatch when `cryptography` isn't installed. (7) importable
internals — `_run_tx`/`_register_decorated_route` are private-by-convention;
the routes/ extraction must keep them internal (flag F1). (8) hand-synced list —
`iter_records_range` must land on the Protocol + all 10 impls in one PR with a
parametrized contract test (flag F0 — the protocol IS a hand-synced list).

### Findings

- `[INFORMATIONAL] (confidence: 9/10) src/agent_native_sdk/store.py:119 — IdempotencyStore Protocol is a 15-method hand-synced contract (store.py:119-192) over 5 impls (4 Python + 1 TS); iter_records_range makes it 16 and requires a parametrized contract test in the same PR or one backend silently diverges.`
- `[INFORMATIONAL] (confidence: 8/10) src/agent_native_sdk/sdk.py:909-996 — 14 add_api_route calls sit inside a 1870-LOC monolith; routes/ extraction must also keep _run_tx/_register_decorated_route internal or they become importable interface.`
- `[INFORMATIONAL] (confidence: 9/10) src/agent_native_sdk/jwt_auth.py:164 — verify_token is sync; a remote JWKS refetch on the request path blocks the event loop. Contract: request path performs ZERO remote I/O — fail-closed on unknown kid (401) + scheduled TTL background refresh; authenticate_request_org is sync inside async dispatch, so any in-request fetch blocks the whole event loop. (Outside review H2: supersedes an earlier ≤3s bounded-refetch clause that contradicted Section 2's NEVER-blocking critical rule.)`
- `[INFORMATIONAL] (confidence: 9/10) egress sidecar — PG/SQLite store commit CANNOT share a transaction with the SQLite sidecar (different DBMS); "same-tx" is unsatisfiable for the flagship deployments. Contract (outside review C1): write-ahead + reconcile — append egress event (event_id embeds idempotency_key) BEFORE commit_execution, then a plane-side idempotent reconcile drops events whose record never committed (phantom events → no overbilling). Atomicity + request-path isolation + no-phantom-events form a trilemma; this contract is the only portable pick. All "same-tx"/"MUST NOT HAPPEN" clauses deleted.`
- `[INFORMATIONAL] (confidence: 7/10) JWKS in-memory cache is per-process — multi-pod deployments tolerate revocation lag ≤ TTL; acceptable, documented.`

### Production failure per new path

| Path | Realistic failure | Coverage |
|---|---|---|
| JWKS fetch | IdP endpoint down / rotated kid flood | kid-miss bounded refetch + rate limit + serve-stale |
| Delegation claim | `act` claim w/o grant → must 403 not 401 | delegation_policy callback + tests |
| Egress push | plane ingest 5xx → retry w/ backoff; buffer full → gap_marker + bounded drop | sidecar WAL + contract |
| Stripe webhook | forged/replayed event | sig verify + 300s tolerance + event-ID dedupe |
| iter_records_range | unbounded range on PG → seq-scan | required (org_id, seq) index + LIMIT |

### Distribution architecture

`[crypto]` extra (D15 — Python only, lazy import); plane = own versioning at
`control-plane/` (D21), self-host artifact = container image + Helm (D13);
unsigned+checksum manifests (D11); release checklist in EXP-F, automated publish
deferred.

## Eng Review — Section 2: Code Quality

### Shared-code evaluation (rubric)

- *Cross-language JWT/JWKS duplication (Py↔TS):* inherent — cannot bridge
  languages; mitigated by the parity contract test (golden token vectors
  verified by both implementations) rather than extraction. Not a shared-lib
  opportunity.
- *iter_records_range per backend:* each impl is backend-native (SQL WHERE,
  Redis ZRANGEBYSCORE, in-memory filter) — no shared helper possible;
  the shared artifact is the **parametrized contract-test suite**
  (`tests/stores/test_contract.py` parametrized over all 5 backends, mirrored
  in TS): 2 verified caller sets, real net savings (one test suite instead of
  ~10 near-duplicate files), small blast radius.
- *Extraction candidates rejected:* no in-language duplication found —
  distributed_stores.py already reuses store.py helpers.

### Error handling gaps

- JWKS: fetch failure modes (DNS/timeout/invalid JWK/empty set) need typed
  errors + serve-stale; a poisoned JWKS document must never replace a valid
  cache (parse-then-swap, single swap point — amended contract).
- Egress: buffer-full policy = gap_marker + drop oldest? NO — contract says
  bounded drop with marker; clarify drop policy = stop accepting NEW records
  with gap marker, never drop unflushed records silently.
- Plane ingest: error envelope must map to the SDK's existing error contract
  (retryable vs permanent), or the flush worker can't classify.

### Debt / fragility

sdk.py monolith (remediation tasked); `jwt_auth.py` zero Python test coverage on
a security-critical module (folds into Section 3); unsigned export documented
debt (D11, accepted).

### Findings

- `[INFORMATIONAL] (confidence: 9/10) src/agent_native_sdk/jwt_auth.py — no Python test file exercises the verifier (only TS v04_features.test.ts); EXP-B/C modifies an untested security module — folded into Section 3 regression contract.`
- `[INFORMATIONAL] (confidence: 7/10) egress contract — drop policy ambiguity (drop-oldest vs stop-new) resolved: stop-new + gap_marker.`
- `[INFORMATIONAL] (confidence: 7/10) plane ingest error envelope — must reuse SDK retryable/permanent error taxonomy.`

_Dispositions: all SC/S1/S2 findings resolved by contract amendment (no new user
decisions — contract refinements inside approved scope)._

## Eng Review — Section 3: Test Review

Frameworks: pytest (`tests/`, 35 tests, 2 red on stale pins) + node
`--experimental-strip-types` (`typescript/test/`).

### Coverage diagram (new/proposed paths + regression surface)

```
CODE PATHS                                               USER FLOWS
[+] jwt_auth.py (+JWKS +delegation +RS256)               [+] Dev: pip install sdk[crypto] →
  ├── verify_token() HS256 path                          │   verify IdP RS256 token
  │   ├── [REGRESSION→D22] byte-identical HS256          │   ├── [GAP] [→E2E] extra install →
  │   ├── [REGRESSION→D22] kid rotation                  │   │   RS256 verify happy + wrong-alg
  │   └── [REGRESSION→D22] custom_signature_verifier     │   └── [GAP]      missing crypto →
  ├── JwksFetcher (NEW)                                  │       typed error w/ install hint
  │   ├── [GAP] cache hit / TTL refetch              [+] Dev: delegation_policy → agent
  │   ├── [GAP] unknown-kid bounded refetch              │   acts OBO
  │   ├── [GAP] refetch rate-limit (kid-flood)           │   ├── [GAP] [→E2E] grant → allow,
  │   ├── [GAP] serve-stale on fetch failure             │   │   audit records grant
  │   └── [GAP] poisoned-doc reject (parse-then-swap)    │   ├── [GAP] no grant → 403
  └── delegation_policy callback (NEW)                   │   └── [GAP] callback exception →
      ├── [GAP] grant → allow                                deny-closed
      ├── [GAP] no grant/deny → 403                    [+] Dev: async stack (FastAPI lifespan)
      └── [GAP] callback raises → deny-closed            │   └── [GAP] [→E2E] async ops under
[+] store contract (+iter_records_range)                 │       cancellation
  ├── [GAP] 5 backends ×2 langs: empty/boundary/all  [+] Plane operator: self-host → ingest
  ├── [GAP] PG index requirement                       │   ├── [GAP] [→E2E] push → records
  └── [GAP] parametrized contract suite                  │   │   visible in console
[+] async_stores.py (NEW)                                │   ├── [GAP] replay → reject
  ├── [GAP] call completes via executor                  │   └── [GAP] schema-version mismatch
  ├── [GAP] cancel mid-call                          [+] Plane operator: Stripe → billing
  └── [GAP] executor saturation → bounded queue          │   ├── [GAP] [→E2E] checkout →
[+] manifest.py (NEW)                                    │   │   license issued
  ├── [GAP] build + checksum verify                      │   ├── [GAP] bad sig → 401
  └── [GAP] corrupt manifest → reject                    │   ├── [GAP] old timestamp → 401
[+] egress sidecar (NEW)                                 │   └── [GAP] dup event-ID → dedupe
  ├── [GAP] append→flush happy
  ├── [GAP] buffer full → gap_marker + stop-new
  ├── [GAP] plane 5xx → bounded retry
  └── [GAP] crash → WAL recovery, no silent loss
[+] sdk.py routes/ extraction
  └── [REGRESSION→D22] all 14 mounts + order + envelope
[+] existing suite
  └── [GAP] 2 red stale-pin asserts (EXP-F task)

COVERAGE: 0/~34 new paths tested today (all proposed) |
  regression surface pinned by D22 contract |
  GAPS: ~34 (4 →E2E) | QUALITY: existing ★★ suite, ★ none counted
```

LLM/eval scope: none — no prompt or LLM-call changes.

### Test requirements added (Step 5)

All gaps above carry the D22 regression contract plus per-feature unit tests
mirroring existing conventions (`tests/test_*.py` / `typescript/test/*.test.ts`).
Critical paths + value cards:

- `tests/test_jwt_vectors.py` — HS256/kid/custom/expiry/aud golden vectors ported
  from TS. Value: protects=HS256 verify path byte-parity; fails_when=refactor or
  crypto-extra changes alter semantics; why_new=zero Python coverage today;
  seam=none; no_claim=RS256 verify (needs [crypto] env; covered separately)
- `tests/test_route_mount_map.py` — all 14 routes + middleware order + envelope.
  Value: protects=route surface; fails_when=extraction drops/reorders; why_new=
  no mount-map assertion today; seam=none; no_claim=handler internals
- `tests/stores/test_contract.py` — parametrized over 5 backends:
  iter_records_range empty/boundary/all + existing contract methods.
  Value: protects=backend parity; fails_when=one backend diverges; why_new=
  contract has 10 impls, no shared suite; seam=none; no_claim=live PG/Redis
  (env-parity lane; unit uses SQLite/InMemory)
- `tests/test_jwks.py` — TTL, kid-refetch, rate-limit, serve-stale, poison.
  Value: protects=refetch policy; fails_when=flood/no-rotation; seam=JWKS HTTP
  seam (mocked fetch); no_claim=live IdP (E2E flagged separately)
- `tests/test_delegation.py` — grant/deny/missing/callback-raise.
  Value: protects=deny-closed; fails_when=callback errors allow; seam=policy
  callback injected; no_claim=real IdP act claim (E2E)
- `tests/test_egress.py` — append→flush, buffer-full gap, WAL crash recovery.
  Value: protects=no-silent-loss ordering; fails_when=append order inverted;
  seam=none; no_claim=live plane ingest (E2E)
- `typescript/test/v04_features.test.ts` extended — JWT/RS256/delegation parity
  + `typescript/test/control_plane.test.ts` (new) — ingest authn/replay/schema.
- **Tests made obsolete by this plan:** the 2 stale version-pin asserts
  (0.3.0 pin, 37-symbol __all__ count) — replaced by EXP-F metadata-derived
  asserts; retirement card required at implementation.

**Pending:** none — D22 resolved. E2E-flagged items land in the plane/IdP
integration lane, not the unit suite.

## Eng Review — Section 4: Performance

- `[INFORMATIONAL] (confidence: 8/10) store.py (Postgres impl in distributed_stores.py:443) — iter_records_range without index → seq-scan at 10⁵+ records/org. Requires (org_id, seq) index + LIMIT cap; scale: per-query rows.`
- `[INFORMATIONAL] (confidence: 9/10) jwt_auth.py:164 — sync verify_token on async path; remote JWKS fetch in-request blocks event loop. Contract (superseded amendment corrected): request path ZERO remote I/O — fail-closed on unknown kid + scheduled TTL background refresh; in-request fetch would block the loop for ALL requests (authenticate_request_org is sync at security.py:241). Scale: every authenticated request.`
- `[INFORMATIONAL] (confidence: 7/10) async_stores.py (proposed) — run_in_executor per call on the shared default executor risks starvation under store-heavy load. Contract: dedicated bounded ThreadPoolExecutor (max_workers configurable, default ~8).`
- `[INFORMATIONAL] (confidence: 7/10) egress sidecar — fsync-per-record cost; contract batches flush (N records or T seconds, whichever first); WAL keeps write cost O(append). Scale: record rate ~ req/s.`
- `[INFORMATIONAL] (confidence: 7/10) plane ingest — dedupe/event-ID lookup must be indexed or webhook path degrades linearly with delivered events.`

_No new user decisions — all perf findings resolved by contract amendment._

## Eng Review — Suppressed findings

- `[INFORMATIONAL] (confidence: 4/10) TS jwt.ts RS256 via node:crypto — no configurable clock-skew leeway visible in review; verify at implementation.`
- `[INFORMATIONAL] (confidence: 3/10) Helm self-host packaging may need air-gap image mirroring; depends on target customers, verify before EXP-A build.`

## Outside Voice Integration #2 (Native Fallback — eng-review pass)

Outside provider: Claude Code CLI failed (subscription billing error +
unrecognized model `claude-fable-5-2`) → bounded native fallback dispatched
(read-only subagent, 5-min bound). Native findings are NOT outside coverage.

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 1 | Critical | Egress trilemma: PG/SQLite can't share tx; same-tx clause unsatisfiable; write-ahead alone → phantom billable events | **AMENDED** — write-ahead + plane-side idempotent reconcile (event_id embeds idempotency_key); same-tx clauses deleted |
| 2 | High | JWKS contradiction: ≤3s refetch violates NEVER-blocking rule; sync authn blocks whole loop | **AMENDED** — fail-closed on unknown kid + background TTL refresh; zero request-path I/O |
| 3 | High | EXP-D two mutually exclusive designs | **RESOLVED — D23** executor-wrapped sync stores; await-seam contract added; extras [asyncio] |
| 4 | High | sub+act on records = unenumerated schema migration + claims plumbing | **AMENDED** — migration across 5 impls + claims-through-context added to T4 scope |
| 5 | High | EXP-A committed before first distribution | **PRESERVE DISAGREEMENT** — re-argues D9 phasing, reheard; evidence noted (no remote, never published) |
| 6 | Medium | Fabricated/inconsistent counts: 15 methods not 14; 4 Python + 1 TS impls not "5×2" or "6 backends"; AsyncActionStore invented | **AMENDED** — counts corrected everywhere |
| 7 | Medium | frozen=True,slots=True verifier can't take _key_map swap | **AMENDED** — fetcher owns map; public_keys_by_kid accepts Mapping\|Callable |
| 8 | Medium | D22 suite unsequenced | **AMENDED** — dedicated task before refactor tasks |
| 9 | Medium | Metadata-derived asserts impossible; python/ shim diverges | **AMENDED** — required-symbol presence + src-vs-shim parity |
| 10 | Medium | Phantom "admin-scope"; manifest store unspecified; delegation_policy lacks action seam | **AMENDED** — org-scoped+range-bound export auth; same-backend manifest store; policy signature (claims, action_spec)->bool post-dispatch |
| 11 | Medium | Pull-leg contract empty | **AMENDED** — GET /v1/records?org_id&since_seq&limit + scoped key + seq watermark |
| 12 | Low | Premise errors: optional-deps exist (pyproject.toml:37), aioredis deprecated, seq≠created_at index, test count | **AMENDED** — all corrected |
| 13 | Low | "Zero mandatory runtime deps" is marketing — fastapi/pydantic/httpx are mandatory | **NOTED** — means "zero ADDITIONAL runtime deps beyond the FastAPI stack" |
| 14 | Low | CC estimate realism (EXP-A ~1.5–2.5wk for Next.js+Stripe+API+Helm+licensing) | **NOTED** — EXP-A CC estimate is the weakest number; stays [estimated] |
| 15 | Low | T10 env-parity lane ordered after EXP-D task | **AMENDED** — reordered before T5 |

**Findings verified against code before integration:** frozen+slots
(jwt_auth.py:96), TS single in-memory store (index.ts:569), pyproject
optional-deps (:37), python/ shim __all__ divergence, ActionStore absence —
all confirmed.

## Implementation Tasks (eng-review pass — supersedes ceo-review list for dispatch)

Synthesized from the eng review's findings, decisions D20–D23 and contract
amendments. D22's regression suite is sequenced FIRST per outside-review M8.

- [ ] **T-1 (P0, human: ~1h / CC: ~5min)** — baseline — Land/verify v0.4.0 + green suite before expansion code: commit the landed 32-file diff (5254f8f–d62dac0 + EXP-C 5604071–8b4754c), confirm `pytest` green both runtimes, then start T0. Rollout contract requires a green baseline first; nothing else lands on a red suite.
  - Surfaced by: autoplan eng review 2026-11-30 — rollout-order violation in ledger
  - Verify: `pytest` + `node --test` green at HEAD before T0 work begins
- [ ] **T0 (P0, human: ~4h / CC: ~20min)** — defect — JWKS transport hardening (expanded by autoplan eng 2026-11-30): Flow 1's ≤256KB body cap is not enforceable post-download (`resp.content`/`await resp.arrayBuffer()` materialize the whole body). Required: stream the body and count bytes — reject on `Content-Length > 256KB` AND on chunked/streamed overflow mid-read; pin the connect address to the validation-resolved IP (preserve SNI + Host + cert hostname validation) so a hostile resolver cannot answer public-IP-then-private-IP between check and fetch; dedicated `jwks_response_too_large` metric.
  - Surfaced by: autoplan spec-loop reviewer + eng review (memory-exhaustion + DNS-rebind TOCTOU)
  - Files: `src/agent_native_sdk/jwks.py`, `typescript/src/jwt.ts`, `tests/test_jwks_fetcher.py`, `typescript/test/v04_features.test.ts`
  - Verify: streamed oversized doc rejected (lying Content-Length + chunked overflow), rebind-then-connect fixture fails closed, keeps prior key map, metrics increment, both runtimes
- [ ] **T0.5 (P1, human: ~1d / CC: ~30min)** — defect — agent-ready error contract completion (autoplan DX 2026-11-30, 4 CAP6; semantics refined by eng review): extend `AgentErrorResponse` so EVERY rejection path carries the full contract:
  - `fix`/`hint` field populated for all 4xx codes (`428 DRY_RUN_REQUIRED` → send `X-Dry-Run: true` preview first; `409 IDEMPOTENCY_KEY_IN_FLIGHT` → safe to retry after lease; `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` → terminal, mint new key; `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` → fix-and-retry; `403 GLOBAL_ROLLBACK_DISABLED` → `enable_global_rollback=True` or per-tx `/mcp/transactions/{tx}/rollback`; `403 TENANT_MISMATCH`; `401 INVALID_AUTH_TOKEN` incl. JWKS unknown-kid)
  - `recovery` classification on the wire: `retryable: bool` + `retry_after_seconds` (or `Retry-After` header on `409 IN_FLIGHT` ≤ lease TTL) + `side_effects` with EVIDENCE-BASED semantics: `none` = validation/auth failure before dispatch only; `complete` = observed committed 2xx + store commit; `partial` = only when the action/host explicitly reports partial application; `unknown` = default for handler exceptions, timeouts, aborts, disconnects (never claim `none`/`partial` without evidence)
  - `trace` on 500s: `trace_id`/`request_id` in `DRY_RUN_FAILED`/`SNAPSHOT_FAILED`/`INTERNAL_ACTION_ERROR` bodies, echoed via `X-Agent-*` headers
  - structured `context` on rollback `partial_failure` — ADDITIVE, not replacing: keep `RollbackResult.errors: list[str]` for wire compatibility AND add `failed_steps[]{action_name, idempotency_key, error_code, message}` + `completed_steps[]`
  - JSON-RPC `-32602` error `data` names the offending param
  - redaction coverage extension: `redact_sensitive_data` applies to dry-run previews, `pre_state_snapshot`/`post_state_snapshot` rendering (console + plane diff), and `RollbackResult.errors` strings
  - `/mcp/diagnostics` unseen-org disambiguation: `known_org: bool` / `first_seen_at` (or explicit `empty` marker)
  - Files: `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/models.py` (schema), `src/agent_native_sdk/store.py`, `typescript/src/index.ts` + `types.ts` (parity), `tests/`
  - Verify: every error-code path returns `fix`+`retryable`+`side_effects`; timeout-after-partial-mutation emits `unknown` not `none`; 500 bodies carry `trace_id`; `partial_failure` enumerates failed/completed steps while `errors` still parses; parity assert both runtimes
- [ ] **T0.6 (P1, human: ~1d / CC: ~30min)** — docs — getting-started + surface expectation fixes (autoplan DX review 2026-11-30):
  - committed README quickstart (promoted delight #5): `pip install` → `AgentNativeSDK()` → `sdk.mount(app)` → `@agent_action` → curl `X-Dry-Run: true` → live call → `POST /mcp/transactions/{tx}/rollback`; covers Postgres/Redis stores + JWT federation
  - runnable copy-paste examples: dry-run→live→rollback loop, JWKS config, delegated claims (EXP-B), export verify (EXP-E/F)
  - config-unit convergence: accept duration strings/`timedelta` on both runtimes (`dry_run_ttl_seconds=900.0` vs `dryRunTtlMs=900_000` copy-paste footgun); or standardize one unit + deprecation shim
  - TS surface expectation: top-of-README + package description state `agent-native-sdk` TS is a client/registry (`AgentNativeTSRegistry`), not the governed gateway; transport tracked on roadmap
  - Node floor: document Node 22 `--experimental-strip-types` in README + `package.json` `engines`; compiled-dist fallback tracked
  - docs primary surface: pick one `import_openapi_routes` entry point (method vs module function) as documented primary
  - Files: `README.md`, `docs/`, `typescript/package.json`, examples dir
  - Verify: fresh reader runs the enumerated quickstart end-to-end; both runtimes accept duration strings; README states TS scope + Node floor
- [ ] **T0.7 (P1, human: ~1d / CC: ~30min)** — contract — reversibility wire models (accepted CEO contract, no implementation owner until now): `ActionSpec` gains `reversibility: reversible|compensatable|irreversible`, `rollback_confidence: 0.0–1.0`, `external_side_effect: bool`. Unsafe/unknown actions default to `irreversible` or `compensatable`, NEVER `reversible`. Update decorator, OpenAPI emission, dry-run previews, manifests, diagnostics, console rows, plane surfaces, and TS types in parity. ADDITIVE + schema-versioned: existing boolean reversibility fields retained or a versioned migration — no silent client break.
  - Surfaced by: autoplan eng review 2026-11-30 — accepted contract with zero task ownership
  - Files: `src/agent_native_sdk/models.py`, `sdk.py`, `openapi.py`, `console.py`, `typescript/src/types.ts` + `index.ts`, `tests/`
  - Verify: defaulted-unsafe action renders `irreversible`; previews/manifests/diagnostics show class + confidence; TS parity assert; old clients still parse responses
- [ ] **T0.8 (P1, human: ~0.5d / CC: ~15min)** — security — replay-header allowlist: stored replay currently copies every response header except a small blocklist, replaying `Set-Cookie` (session confusion), `Date`/`ETag`/`Expires` (stale validators), request IDs and hop-by-hop headers. Switch to an ALLOWLIST: deterministic content headers (`Content-Type`, `Content-Language`, `Content-Encoding`) + explicitly safe `X-*`; never replay `Set-Cookie`, `Authorization`, `WWW-Authenticate`, `Proxy-*`, `Connection`, `Keep-Alive`, `TE`, `Trailer`, `Transfer-Encoding`, `Upgrade`, `Date`, request IDs, `Retry-After`.
  - Surfaced by: autoplan eng review 2026-11-30 — header replay session-confusion
  - Files: `src/agent_native_sdk/sdk.py` (`_FILTERED_RESP_HEADERS` → allowlist), TS mirror, `tests/`
  - Verify: replayed response contains no `Set-Cookie`/volatile headers; content headers preserved; both runtimes
- [ ] **T1 (P1, human: ~0.5d / CC: ~10min)** — tests — D22 pinned contract, RESIDUAL (suite landed): `tests/test_route_mount_map.py` (14 routes + middleware order + envelope golden) and `tests/test_jwt_vectors.py` (HS256, kid rotation, custom_signature_verifier, expiry/aud) already exist — confirm they still pin the contract and extend for any D22 rows not yet covered. Must be green BEFORE T9 extraction and T0.5 wire changes.
  - Surfaced by: Section 3 — regression contract (D22); residual gap check
  - Files: `tests/test_route_mount_map.py`, `tests/test_jwt_vectors.py`
  - Verify: green before AND after T9 refactor + T0.5 wire changes
- [ ] **T9 (P2, human: ~2d / CC: ~45min)** — remediation — routes/ package extraction (keep `_run_tx`/`_register_decorated_route` private); THREAT_MODEL rewrite + ADR-006; TODOS.md rewrite (incl. autoplan-2026-11-30 deferrals: MCP 2026-07-28 compat manifest w/ adoption-side negotiation risk, JWKS hardening extras, delight items; carryover delights 2–6 opt-in stays pending, owner Justin Mafie); DESIGN.md. **Sequenced FIRST among feature work per autoplan eng review: extraction precedes all new route/surface additions (T0.5 wire fields excepted — those land inside existing routes before extraction), not after T2–T8.**
  - Surfaced by: Section 1 — monolith + importable-internals flag
  - Files: `src/agent_native_sdk/routes/`, `sdk.py`, `docs/`, `DESIGN.md`
  - Verify: T1 mount-map golden stays green through extraction
- [ ] **T2 (P1, human: ~0.5d / CC: ~10min)** — jwt — EXP-C RESIDUAL: JWKS fetcher + `[crypto]` RS256/ES256 already shipped (`jwks.py`, `jwt.ts:448-580`, `jwt_auth.py:81-173`, `pyproject.toml:37-40`). Residual: confirm fail-closed unknown-kid + zero request-path fetch invariants hold under the T0 transport changes; cover remaining vector gaps.
  - Surfaced by: autoplan eng review — already-shipped ledger correction
  - Files: `src/agent_native_sdk/jwt_auth.py`, `typescript/src/jwt.ts`
  - Verify: kid-miss → 401 never fetch; poisoned doc never replaces cache
- [ ] **T5 (P2, human: ~1d / CC: ~30min)** — test-infra — environment lanes, RESEQUENCED before store-schema changes (autoplan eng): (a) no-extra lane — package imports cleanly without `cryptography`; `RemoteJWKSFetcher`/`public_keys_by_kid` raise the documented install hint; `test_jwks_fetcher.py` uses `importorskip` or moves under a named crypto extra (currently imports unconditionally and fails collection in a no-extra env); (b) crypto lane vectors; (c) live PG/Redis contract lane — runs BEFORE T3/T4 mutate `distributed_stores.py`, not after.
  - Surfaced by: autoplan eng review M11 + outside-review L15 resequencing
  - Files: `tests/env/`, `tests/test_jwks_fetcher.py`, `pyproject.toml` (dev extra), CI lane
  - Verify: no-extra env collects+imports clean; contract suite green against live PG/Redis before T3/T4 land
- [ ] **T3 (P1, human: ~2d / CC: ~45min)** — identity — EXP-B delegation claims + actor migration: `sub`+`act` fields on StoredIdempotencyRecord across all 5 impls; claims plumbing (authenticate_request_org → _resolve_bound_org → _ActionContext → commit_execution); `delegation_policy(claims, action_spec)->bool` post-dispatch, deny-closed. Cross-process rollback hardening (autoplan eng CRITICAL 4): durable `ROLLBACK_IN_FLIGHT`/claim state or atomic per-record claim BEFORE invoking `rollback_fn` (in-process asyncio locks don't span pods); fencing token through claim→callback→mark with lease TTL + stale recovery; recheck claim immediately before each irreversible callback and final mark. Execution lease RESOLVED (gate ED-1a, 2026-11-30): require `action_timeout_seconds < in_flight_ttl_seconds` + lease renewal — the strong no-duplicate guarantee stands; actions exceeding the budget must raise their TTL or split.
  - Surfaced by: Outside review #2 findings 4,10 + autoplan eng cross-process race
  - Files: `src/agent_native_sdk/store.py`, `distributed_stores.py`, `security.py`, `sdk.py`, `jwt_auth.py`, TS mirrors
  - Verify: grant → allowed + actor recorded; no grant → 403; callback raise → deny-closed; two-store-clients-same-backend race test: no double `rollback_fn` invocation
- [ ] **T4 (P2, human: ~1.5d / CC: ~40min)** — store — `record_seq` + `iter_records_range` (expanded by autoplan eng CRITICAL 3): add `record_seq: int` to Python `StoredIdempotencyRecord` (+ `_RECORD_SELECT_SQL`) and TS `StoredRecord`; Protocol `iter_records_range(org_id, seq_lo, seq_hi) -> {records, next_since_seq, gaps}` across 4 Python impls + TS; parametrized contract suite; `(org_id, seq)` index on PG; Redis TTL-gap semantics (expired seq → explicit skipped-gap marker, not silent); TS in-memory generated sequence; document global-vs-per-org sequence semantics AND whether keyless mutations create records/events (governance-capture completeness).
  - Surfaced by: Outside review M5 + autoplan eng — pull watermark unimplementable without record_seq
  - Files: `src/agent_native_sdk/store.py`, `distributed_stores.py`, `typescript/src/index.ts` + `types.ts`, `tests/stores/test_contract.py`
  - Verify: parametrized suite green all impls; boundary/empty/TTL-gap cases; `next_since_seq` correct across gaps
- [ ] **T6 (P2, human: ~1d / CC: ~25min)** — async — EXP-D executor-wrapped stores (D23) + cancellation semantics (autoplan eng H10): AsyncIdempotencyStore via run_in_executor on bounded ThreadPoolExecutor (~8 workers) + middleware await seam; extras `[asyncio]`. Cancellation contract: cancel before dispatch → never enqueued; cancel after dispatch → shield to completion and return committed outcome, or explicit fenced abort that cannot race the worker — NEVER a compensating abort while the worker may still mutate; bounded queue/backpressure + dedicated executor lifecycle.
  - Surfaced by: D23 + autoplan eng cancellation-ambiguity
  - Files: `src/agent_native_sdk/async_stores.py` (new), `sdk.py`, `pyproject.toml`
  - Verify: cancel-before-start / cancel-during-commit / executor saturation / shutdown tests; post-cancel state defined and asserted
- [ ] **T7 (P2, human: ~1.5d / CC: ~35min)** — governance — EXP-E versioned manifests + audit export; manifest store = same backend family as records; export auth = org-scoped key + range bound; unsigned + SHA-256 checksums (D11)
  - Surfaced by: Outside review #2 finding 10 — phantom admin tier dropped
  - Files: `src/agent_native_sdk/manifest.py` (new), `sdk.py`
  - Verify: build + checksum verify; corrupt manifest rejected; export honors range bound
- [ ] **T8 (P2, human: ~2d / CC: ~45min)** — egress — SQLite WAL sidecar + OUTBOX CONTRACT (rewritten by autoplan eng CRITICAL 2): `sdk_egress_queue.db` write-ahead queue. Envelope: durable `record_id`/`event_uuid` generated independently of `idempotency_key` (nullable — never a phantom-key collision), `schema_version`, `cluster_instance_id` (immutable instance identity, NOT the display `cluster_id`), `org_id`, backend-issued `record_seq`, `occurred_at`. State machine `PENDING -> COMMIT_CONFIRMED -> FLUSHED` with commit marker/tombstone event; plane reconciles by quarantining PENDING events until marker or bounded timeout — never infers absence. Failure isolation: sidecar append failure is best-effort degradation — record commit proceeds, emit `egress_append_lost`/`gap_marker`, recover on restart; egress can never fail or block gateway handling (no request-path SPOF). Multi-worker: atomic `claim_batch(worker_id, fencing_token)` for flusher ownership + restart recovery. gap_marker + stop-new on full.
  - Surfaced by: autoplan eng 2026-11-30 — phantom-event + SPOF + multi-worker gaps in trilemma resolution
  - Files: `src/agent_native_sdk/egress.py` (new), `store.py`, TS mirror
  - Verify: crash matrix — append-ok/record-fails, record-commits/flush-fails, duplicate flush, sidecar unavailable, multi-worker claim race, restart recovery; no silent loss, no phantom billed event
- [ ] **T10 (P3, human: ~1d / CC: ~25min)** — packaging — EXP-F partner docs + release checklist + asserts: required-symbol presence + src-vs-shim `__all__` parity (replaces impossible metadata-derived count; python/ shim)
  - Surfaced by: Outside review #2 finding 9
  - Files: `tests/test_smoke.py` (asserts), `python/agent_native_sdk/__init__.py`, `docs/`
  - Verify: 2 stale asserts replaced; parity check fails build on divergence
- [ ] **T10.5 (P2, human: ~1d / CC: ~25min)** — eval — EXP-F EvalReportCard implementation (accepted scope, unowned until autoplan eng): quantized eval output honoring the report-card credibility contract (partner-supplied + blind workflows, irreversibility + partial-recovery cases, external-API runs, confidence intervals, published methodology); artifact format per T11a spec (self-contained HTML recommended); `INCOMPLETE` emission on crash.
  - Surfaced by: autoplan eng review 2026-11-30 — EXP-F had docs/checklist tasks but no report-card build task
  - Files: `src/agent_native_sdk/eval_report.py` (new), `tests/`
  - Verify: report card emits quantized scores + CIs; INCOMPLETE on mid-run failure; artifact matches T11a format spec
- [ ] **T11 (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A control plane at `control-plane/` (D21): separate ingestion API service (D20) + Next.js UI (D17) + Postgres + Stripe dual-track (D16) + pull endpoint `GET /v1/records?org_id&since_seq&limit` (requires T4 `record_seq`/`next_since_seq`) + self-host container/Helm (D13) + compliance terms (M10). **D38 split: T11a = control-plane-ui-spec.md rewrite + DESIGN.md + authn contract (gates T11b); T11b = plane build per amended spec, DECOMPOSED (autoplan eng M12) into T11b.1 service skeleton + versioned OpenAPI · T11b.2 Postgres schema/migrations · T11b.3 operator authn/RBAC/session lifecycle · T11b.4 ingestion auth/replay/dedupe · T11b.5 pull ingest-read + control-actuate · T11b.6 billing/license paths · T11b.7 Next.js UI per T11a · T11b.8 Helm/container/self-host smoke. Autoplan 2026-11-30: T11a must additionally include (a) competitive matrix, (b) security/operations spec — data inventory+classification, controller/processor roles, retention/deletion/residency, key mgmt+tenant boundaries, incident/disclosure, backup/restore+tenant deletion, SLO/on-call/abuse, plane schema+migration lifecycle, billing reconciliation — PLUS pull-credential boundary spec (eng H9): hashed-at-rest or KMS-encrypted `control-actuate` credential storage, rotate-on-leave + customer-visible scope, default-off + per-action allowlist + complete audit events + customer kill switch, and redacted-minimal pull envelope by default with raw snapshots behind a separate explicitly-authorized scope, and (c) egress envelope `schema_version` + forward/backward compat + deprecation/migration policy. T11b demand-gate RESOLVED (gate TD-2a, 2026-11-30): T11b build requires a demand signal — design partners / paid LOI / narrower MVP slice — before starting; T11a spec proceeds unconditionally. Revenue wedge RESOLVED (gate TD-3a): self-host flat license is the primary billing track (ships with Helm/container); hosted metered is secondary pending demand.**
  - Surfaced by: EXP-A + D20/D21 + pull-contract amendment + autoplan eng decomposition
  - Files: `control-plane/`, `docs/designs/control-plane-ui-spec.md` (rewrite)
  - Verify: ingest authn + replay reject + schema-version; Stripe webhook raw-body/300s/dedupe; pull watermark resumes across `record_seq` gaps; wrong-scope/cross-org pull rejected

## Eng Review — Approval readiness & completion summary

**Approval readiness: PASS** — every accepted remedy cites an actual answer:
D20 (structure), D21 (plane layout), D22 (regression contract), D23 (EXP-D
mechanism); all other findings resolved as contract amendments — required
mechanism/proof inside already-approved scope (no separate approval needed).
Unresolved in this review: none. Prior-review carryover: delights 2–6 (opt-in,
owner Justin Mafie) — PLANE-LAYOUT now resolved by D21.

**Eng Completion Summary:**
- Step 0 Scope Challenge: scope accepted as-is (FULL_REVIEW)
- Reality rows: 7/7 tier-1 + 8 tier-2 emitted, PLAN_REALITY verdict=complete, 0 unverified
- Architecture Review: 5 issues found
- Code Quality Review: 3 findings
- Test Review: diagram produced, ~34 gap paths, D22 regression contract approved
- Performance Review: 5 issues found
- NOT in scope: unchanged (RFC 8693, publish automation, issuance endpoint, signed exports)
- TODOS.md: no new TODO proposals (remediation tasked)
- Failure modes: 0 critical gaps (egress/JWKS contradictions amended to non-silent contracts)
- Unresolved decisions: 0 in this review; 1 carryover (delights 2–6)
- Outside voice: claude-code CLI failed (subscription billing) → native fallback, 15 findings, 13 amended + D23 + 1 preserved disagreement
- Parallelization: sequential lanes (store-contract edits serialize; plane independent)
- Lake Score: 1/1 completeness-scored answers picked the 10/10 option (D22)

## Design Review — `plan-design-review` (2026-11-29)

**Scope:** plan's UI surfaces — EXP-A control plane (new product), embedded `/mcp/console` (unchanged), eval report card. External mockup generation unavailable (no image API key); review ran text-only on plan + spec + console.py evidence. Outside voice: claude-code skipped (provider failed earlier today); bounded in-host design subagent ran → 14 findings (2 critical), all resolved below.

### Decision ledger (D25–D38)

| # | Finding (in-host reviewer) | Severity | Decision |
|---|---------------------------|----------|----------|
| D25 | Envelope `(type, org_id, seq, payload, occurred_at)` has no cluster identity — fleet view unbuildable | critical | `cluster_id` added to egress envelope; SDK stamps configured identity; survives key rotation |
| D26 | IA contradiction: "org/tenant drill-down" vs "Cluster Detail" second level | high | **Fleet → Cluster → Org → Records**; org = cross-cluster filter |
| D27 | Mutation affordances (Rollback Confirm, replay-request) impossible in push topology — one-way egress | critical | **Pull-only controls**: mutation buttons gated on pull connectivity; push clusters read-only + deep-link to embedded console; self-host (in-VPC pull) gets full control |
| D28 | TTL=900s approvals — only decaying object — buried at IA level 3 | medium | Fleet-level pending-approval badges (amber <120s) + top-level Approvals queue ordered by expiry |
| D29 | Egress buffer (revenue path) missing from state map; gap_marker has no view | high | Buffer surface: filling/draining/saturated(gap_marker)/breaker-open/recovered + reconciliation view tied to billing under-counts |
| D30 | Batched push = always stale; approvals can show expired | medium | Freshness contract: per-cluster "last ingest Ns ago" + approval TTL countdowns + stale banner when lag >2× flush |
| D31 | Connect ceremony (magic moment) undesigned; push/pull differ; X-Org-Id binding undefined | high | 6-step ceremony: topology picker → key mint (copy-once) → config snippet → live "listening…" → first-event confirm → name cluster; org-binding incl. `default` handling specified |
| D32 | Dual-track billing (D16) = two products in one row; no track-selection surface | high | Two spec sections: flat = license-install ceremony + entitlement states (no Stripe); metered = meters/invoice/dunning; + pricing/track-select page (PERSUADE) |
| D33 | Font fork: spec (Plex Sans/Mono, 13px) vs shipped console (system-ui, 15px) | medium | Spec stack canonical for plane; console's system-ui = documented zero-build constraint in DESIGN.md |
| D34 | Keyboard contract fork (spec 7-key vs console R+/) | low | Spec map forward; Enter + Cmd+Z marked pull-gated (disabled w/ tooltip on push clusters); console R+/ documented as embedded subset |
| D35 | Mobile pass assigned to billing/settings; approvals queue is the mobile-critical surface | medium | Approvals queue + billing/settings get responsive pass; 44px touch targets; fleet/records desktop-primary |
| D36 | Operator authn contractually empty (M7 follow-through) — gates first renderable screen | high | Topology-split: hosted = SSO/OIDC (email + Google/GitHub, SAML-ready); self-host = local admin bootstrap + optional OIDC. Server-side sessions, email invites, RBAC Owner/Operator/Auditor (AgentRuntime stays API-key role). + THREAT_MODEL row for operator auth |
| D37 | Alert conditions defined, no delivery channel | medium | Email + webhook destination config wired to buffer>80% / breaker / delegation-spike conditions |
| D38 | Spec rewrite ungated inside T11 — build could start with no spec | low | T11a (spec rewrite + DESIGN.md + authn contract) gates T11b (plane build) |

### Direct amendments (factual corrections, no decision needed)

- State map baseline row corrected: console.py ships `aria-busy` + loading rollback preview + banner states (console.py:250-252, 625) — was "loading: n/a".
- AI-slop risk rating: MODERATE → MODERATE-HIGH until DESIGN.md lands.
- Surface classification: Fleet/records/approvals/keys = OPERATE; connect ceremony + login + license install = EXPERIENCE (threshold moments); meters/invoice = READ; track-selection/pricing + report card = PERSUADE.

### NOT in scope (deferred with rationale)

- Live Next.js build visual QA → `/design-review` post-implementation (plan already notes).
- Mockup generation for the new views — requires image API key (`$D setup --provider gemini`); spec rewrite can proceed on tokens + wireframe conventions.
- Slack/PagerDuty alert integrations — webhook covers v1 (D37).
- `AgentRuntime` as a login role — remains an API-key role only (D36).
- Mobile for fleet/records tables — desktop-primary per D35.

### What already exists (reuse)

- `console.py` token set: 9 slate-palette CSS vars identical to spec §3.1 — the verified canonical palette.
- Status-badge vocabulary (IN_FLIGHT/COMMITTED/ROLLED_BACK colored chips) — reuse on cluster rows + record states.
- Spec's 4 detailed views (dry-run diff, LIFO timeline, telemetry, RBAC matrix) — remain valid at cluster-detail level under D26.
- Spec keyboard map — carried forward per D34.
- WCAG console test suite — the a11y bar the plane inherits.
- `paper.design`-distilled direction: dark canvas, hairline borders, tabular-nums metrics.

### Design Review — Implementation Tasks

- [ ] **T11a (P1 gate, human: ~3d / CC: ~1h)** — `docs/designs/` — Rewrite `control-plane-ui-spec.md` for EXP-A topology: full view inventory (Login, Connect ceremony, Fleet Health, Approvals queue, Cluster Detail, Records, Org Keys, Egress/Buffer+reconcile, Billing×2, Settings), per-view first/second/third hierarchy + state rows, D25–D38 contracts, pull-gated affordances
  - Surfaced by: design review — all 14 findings
  - Files: `docs/designs/control-plane-ui-spec.md`
  - Verify: spec covers every row of the amended state map + user flow diagram; **spec-quality gate (autoplan 2026-11-30): re-run `/plan-design-review` on the rewritten spec before T11b unlocks**
  - **Required spec deliverables (autoplan design review 2026-11-30 — all must be specified in T11a, not left to implementer discretion):**
    - Empty-fleet first-run routing: the connect ceremony IS the empty-fleet state (auto-presented with fleet-grid skeleton behind); ceremony becomes nav-accessible only after ≥1 cluster. RESOLVED (gate, 2026-11-30): provisional default committed — ceremony-as-empty-state.
    - Connect-ceremony dead-air/timeout state: after ~60–120s listening with no first event → diagnostic checklist state (verify env var / egress flag / URL reachability / key validity) + "send test event" affordance + skip-to-explore escape.
    - Pull-connectivity-loss mid-session state: cluster badge flips to read-only/degraded, in-flight mutation affordances disabled with tooltip, alert fired (ties D37).
    - `pullRequired` affordance registry: single enumerated matrix element → gated behavior (disabled+tooltip / hidden / read-only render), one shared disabled-treatment component, role × topology interaction (effective permission = min(role, topology)). Topology default RESOLVED (gate DD-1a, 2026-11-30): pull is the visually-defaulted capable option + capability-asymmetry copy ('push = observe-only; pull = full control'). Under-count visibility RESOLVED (gate DD-4a): customer-visible reconciliation under-count line items — honest posture, never silent correction.
    - Stale-data mutation rule: mutation affordances require a fresh-read confirm round-trip (re-fetch on actuation), or are blocked when last-ingest exceeds the D30 threshold.
    - `cluster_id` identity contract: ceremony step 6 writes the chosen identity into the emitted config snippet/SDK config (identity lives at the SDK; name is a plane-side display label); multi-`"default"` collisions render as an ungrouped warning state prompting rename-at-source.
    - Reversibility-class rendering: every preview/record/plan-delta surface shows `reversible | compensatable | irreversible` + `rollback_confidence` per action; fleet/diagnostics rollups report coverage by class — never a flat "self-healed %" (old wireframe superseded).
    - Alert → deep-link triage path: every alert destination resolves to the specific cluster + surface (buffer view for gap_marker, approvals queue for TTL, cluster health for offline), never a generic dashboard.
    - Expired-approval-at-click transition: row flips to expired treatment (not silently removed), action returns typed error with copy, queue re-sorts.
    - Fleet-row badge precedence: TTL-expiring approvals > buffer-saturated/breaker > stale-ingest, or a fixed multi-badge row layout.
    - Metered-track billing-egress degraded state: grace window → banner → documented entitlement behavior on customer-side egress failure.
    - Rollback-preview diff format spec: side-by-side JSON vs field-level table; behavior on non-JSON snapshots.
    - PERSUADE track-selection content spec: named objections + proof + risk reversal; $149–499/mo tiers mapped to flat-vs-metered tracks. Billing-select position RESOLVED (gate DD-2a, 2026-11-30): late in ceremony — value shown (cluster connected, first rollback preview) before the paywall.
    - Dunning journey spec row: failed payment → grace → downgrade → data-retention behavior per M10.
    - Plane ↔ embedded-console context-transition treatment: deep link carries record context and shows a location banner ("cluster's embedded console") across the D33 font fork.
    - Zero-data Fleet state as first-class designed view. Seeded demo-cluster RESOLVED (gate DD-3a, 2026-11-30): offer the seeded demo-cluster option in empty-fleet — clearly labeled demo data, never fabricated as real.
    - First-event confirmation payoff beat: confirmation micro-interaction + immediate deep-link into that first record.
    - Report-card shareable artifact format decision for EXP-F (self-contained HTML recommended; spec in T7/T10).
- [ ] **T11a.2 (P1 gate, human: ~0.5d / CC: ~15min)** — `DESIGN.md` — Extract canonical system: console.py 9-token palette + spec typography (D33) + keyboard map (D34) + density + badge vocabulary + copy voice; name console's system-ui a zero-build constraint
  - Surfaced by: design review D33/D34 + slop-risk upgrade
  - Files: `DESIGN.md` (new)
  - Verify: `test -f DESIGN.md` and tokens match console.py `:root` values
- [ ] **T11a.3 (P1 gate, human: ~0.5d / CC: ~15min)** — `docs/THREAT_MODEL.md` — Operator-authn STRIDE rows + A-08 (operator session/invite) per D36 topology-split contract
  - Surfaced by: design review D36
  - Files: `docs/THREAT_MODEL.md`
  - Verify: STRIDE table has operator-auth rows
- [ ] **T11b (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A build per amended T11; blocked on T11a/11a.2/11a.3
- [ ] **T11c (P2, human: ~0.5d / CC: ~15min)** — `src/agent_native_sdk/egress.py`, `control-plane/` — Add `cluster_id` to egress envelope + SDK config plumbing (D25)
  - Verify: emitted events carry configured cluster_id; ingestion stores it

### Design Review Completion Summary

```
  +====================================================================+
  |         DESIGN PLAN REVIEW — COMPLETION SUMMARY                    |
  +====================================================================+
  | System Audit         | no DESIGN.md; UI scope = plane + console    |
  | Step 0               | 4/10; all 7 dimensions (user choice)        |
  | Pass 1  (Info Arch)  | 3/10 → 8/10 (D25-D28)                       |
  | Pass 2  (States)     | 4/10 → 8/10 (D29-D30 + baseline fix)        |
  | Pass 3  (Journey)    | 3/10 → 8/10 (D31-D32)                       |
  | Pass 4  (AI Slop)    | 5/10 → 8/10 (D33 + risk upgrade)            |
  | Pass 5  (Design Sys) | 5/10 → 8/10 (D34 + canonical system)        |
  | Pass 6  (Responsive) | 6/10 → 8/10 (D35)                           |
  | Pass 7  (Decisions)  | 14 resolved, 0 deferred                     |
  +--------------------------------------------------------------------+
  | NOT in scope         | written (5 items)                           |
  | What already exists  | written (6 items)                           |
  | TODOS.md updates     | 0 deferred proposals — all findings resolved|
  | Approved Mockups     | 0 generated (no image API key), 0 approved  |
  | Decisions made       | 14 added to plan (D25-D38)                  |
  | Decisions deferred   | 0 this review; 1 carryover (delights 2-6)   |
  | Overall design score | 3/10 → 8/10 (lowest of six rated passes)    |
  +====================================================================+
```

### Design Review — Unresolved Decisions

None new. Carryover from prior reviews: Delights 2–6 opt-in (owner: Justin Mafie). Coverage note: no rendered mockups this run (image key absent) — Pass-4 litmus applied to plan text, not pixels; a follow-up `/plan-design-review` re-rate or `/design-shotgun` is worthwhile once an image key exists and the spec is rewritten.

## Eng Review — Incremental Pass 2 (design-amendment verification, 2026-11-29)

Scoped re-run verifying design decisions D25–D38 against eng contracts blessed in pass 1. Four decisions touched eng surfaces; amendments applied:

| # | Design decision | Eng check result | Amendment |
|---|----------------|------------------|-----------|
| D25 | `cluster_id` in egress envelope | **Additive but has a schema tail** | `sdk_egress_queue.db` sidecar gets `cluster_id` column (same migration class as sub+act in T4); SDK `cluster_id` config field with `"default"` fallback (org_id convention); stamped at enqueue; T11c carries the plumbing |
| D27 | Pull-gated mutation controls | **Widens pull-leg authority** | Pull credential splits into two scopes: `ingest-read` (GET /v1/records, as contracted) vs `control-actuate` (POST /mcp/rollback*, opt-in per cluster, OFF by default). Plane-held control key can trigger destructive compensating rollbacks in customer VPC → new THREAT_MODEL row (high-value bearer credential, rotate-on-leave, scope-visible in UI) |
| D30 | Freshness/TTL countdowns | **Needs TTL in event payload** | `dry_run_approval` events carry `expires_at`; plane renders countdown from payload, not local clock guess |
| D37 | Email+webhook alert delivery | **Creates SSRF vector on plane** | Webhook destinations: https-only, block RFC1918/loopback/link-local unless self-host flag set; dedup + bounded retry (3, exponential); destination changes audit-logged |

D26, D28, D31–D36, D38 verified consistent with existing contracts — no changes required. No new critical gaps. Design amendments are additive; the rollout order (v0.4.0 → EXP-C → B → D → E → F → A) is unchanged.

**Verification additions carried to tasks:** T11a (spec+DESIGN.md+authn) gates T11b per D38 — eng sequencing accepts the split; T11c (cluster_id plumbing) sequenced with EXP-A egress work, not earlier (envelope consumer doesn't exist until plane lands).

## GSTACK REVIEW REPORT

| Review | Trigger | Why | Runs | Status | Findings |
|--------|---------|-----|------|--------|----------|
| CEO Review | `/plan-ceo-review` | Scope & strategy | 4 | ISSUES OPEN | 6 proposals, 6 accepted, 0 deferred |
| Outside Review | claude-code CLI (default-on) | Independent 2nd opinion | 2 | unavailable | provider failed both runs (codex MODEL_UNUSABLE; claude-code subscription billing) — native fallback: 13+15 findings integrated |
| Eng Review | `/plan-eng-review` | Architecture & tests (required) | 2 | ISSUES OPEN | 47 issues + 4 design-amendment checks, 0 critical gaps |
| Design Review | `/plan-design-review` | UI/UX gaps | 1 | ISSUES OPEN | score: 3/10 → 8/10, 14 decisions (D25–D38) |
| DX Review | `/plan-devex-review` | Developer experience gaps | 0 | — | — |

**OUTSIDE COVERAGE:** claude-code plan-review — unavailable on all runs:
Codex `gpt-6.2-astra` returned MODEL_UNUSABLE; Claude Code CLI rejected the
subscription (billing) with unrecognized `claude-fable-5-2`. Bounded native
fallbacks ran on all reviews (in-host read-only subagents) — findings
integrated but never count as outside coverage. Design phase outside voice
skipped by user (provider known down). Missing coverage ≠ clean credit.

**CROSS-MODEL:** n/a — no completed external review exists to compare.

**VERDICT:** NOT CLEARED — eng review ISSUES OPEN (47 issues + incremental
pass over D25–D38: 4 contract amendments — pull-credential scope split,
sidecar cluster_id column, approval-event TTL, webhook SSRF guards — all
additive, rollout order unchanged). Design review complete: 14 findings →
D25–D38, 3/10 → 8/10; T11a gates T11b. Open state = unimplemented task list
+ 1 carryover decision. Eng review required and re-verified post-amendment.

**UNRESOLVED DECISIONS:**
- Delights 2–6: opt-in pending (owner: Justin Mafie; carried from CEO review)

<!-- autoplan-accepted:ceo -->
- T0 (P0): enforce JWKS response body cap ≤256KB before JSON parse in `src/agent_native_sdk/jwks.py` and `typescript/src/jwt.ts`; reject oversized docs, keep prior key map, increment metric; tests both runtimes.
- Ledger claim corrected: binding set = recorded D1–D38; D14/D18–D19/D24 annotated numbering artifacts.
- T9 scope: TODOS.md rewrite includes autoplan deferrals (MCP 2026-07-28 compat manifest with negotiation risk, JWKS hardening extras, delight items) and carryover delights 2–6 opt-in stays pending.
- Layer-2 moat text corrected: in-SDK zero-dep posture + open reversibility contract replaces outdated "unique rollback" claim; competitive matrix is required T11a input.
- EXP-B renamed: delegated-claims verification + propagation (sub+act); not OBO parity; issuance/consent/scopes remain IdP-side; RFC 8693 deferred.
- EXP-D naming: async-compatible executor adapters (run_in_executor-wrapped sync stores, bounded pools); not native asyncpg/redis.asyncio; contention vs native unmeasured until T5.
- Reversibility contract: ActionSpec gains `reversibility` (reversible|compensatable|irreversible), `rollback_confidence`, `external_side_effect`; previews/console/plane show what cannot be undone; rollback metrics report by class.
- T11a additionally gates on: competitive matrix; security/operations spec (data inventory, controller/processor roles, retention/residency, key mgmt, incident/disclosure, backup/tenant-deletion, SLO/on-call, plane schema+migration lifecycle, billing reconciliation); egress envelope `schema_version` + forward/backward compat + deprecation policy.
- EXP-F report-card credibility contract: partner-supplied + blind workflows, irreversibility + partial-recovery cases, external-API runs, confidence intervals, published methodology.
- Unsigned audit export repositioned as integrity-verifiable diagnostic export; signing/hash-chain/timestamping deferred to TODOS.
- EXP-A effort figures flagged as estimates, not commitments; T11b demand-gate RESOLVED (gate TD-2a, 2026-11-30): demand signal required before T11b.
<!-- /autoplan-accepted:ceo -->

<!-- autoplan-accepted:design -->
- T11a required spec deliverables added (18 items): empty-fleet→ceremony routing, ceremony dead-air/timeout diagnostics, pull-loss mid-session state, pullRequired affordance registry + role×topology matrix, stale-data mutation fresh-read rule, cluster_id identity contract, reversibility-class rendering on all preview/KPI surfaces, alert→deep-link triage, expired-at-click transition, fleet-row badge precedence, metered-egress degraded state, rollback-preview diff format spec, PERSUADE content spec (tier→track mapping), dunning journey row, plane↔console context-transition treatment, zero-data Fleet view, confirmation payoff beat, report-card artifact format.
- Stale Waves 1–2 wireframe annotated as superseded (D26 IA + reversibility-by-class KPI rule).
- T11a spec-quality gate added: /plan-design-review re-run on rewritten spec before T11b.
- Provisional defaults recorded for gate: ceremony-as-empty-state, customer-visible under-count reconciliation recommended, self-contained HTML report card recommended.
<!-- /autoplan-accepted:design -->

<!-- autoplan-accepted:dx -->
- T0.5 added: agent-ready error contract completion — `fix`/`hint` on all 4xx codes; `retryable`+`retry_after_seconds`+`side_effects` on all error paths; `trace_id`/`request_id` on 500 bodies; structured `failed_steps[]`/`completed_steps[]` on rollback `partial_failure`; `-32602` `data` param naming; redaction extension to all snapshot-display surfaces + `RollbackResult.errors`; `known_org`/`first_seen_at` on `/mcp/diagnostics`.
- T0.6 added: committed README quickstart (delight #5 promoted), runnable examples for dry-run→live→rollback/JWKS/delegation/export, duration-string config acceptance both runtimes, TS registry-scope loudness, Node 22 engines documentation, `import_openapi_routes` docs-primary.
- Delight #5 (README quickstart) promoted from opt-in pending to committed.
- Provisional defaults recorded for gate: ≤10-min TTHW target, error-contract loop as magical moment, TRIAGE minimum commitment.
<!-- /autoplan-accepted:dx -->

<!-- autoplan-accepted:eng -->
- Task ledger rebuilt: T-1 green-baseline gate added; T1/T2 marked residual (D22 suite + JWKS/crypto shipped); T9 routes-extraction resequenced before surface work; T5 env lanes (no-extra + crypto + live PG/Redis) resequenced before T3/T4 store mutations.
- T0 expanded to transport hardening: streamed ≤256KB byte-count cap (lying Content-Length + chunked overflow), DNS-rebind-resistant pinned connect address (SNI+Host preserved), `jwks_response_too_large` metric.
- T0.5 amended: evidence-based `side_effects` (`none`=pre-dispatch, `complete`=observed commit, `partial`=explicit report only, `unknown`=default); `RollbackResult.errors` retained + additive `failed_steps[]`/`completed_steps[]`.
- T0.7 added: reversibility wire contract (`reversibility`/`rollback_confidence`/`external_side_effect`, unsafe defaults never `reversible`, additive+versioned, full parity).
- T0.8 added: replay-header allowlist (no Set-Cookie/volatile/hop-by-hop replay).
- T3 expanded: durable cross-process rollback claim + fencing token + recheck-before-callback; execution-lease guarantee deferred to ED-1.
- T4 expanded: `record_seq` cross-runtime + `iter_records_range` returning `next_since_seq`+gaps + TTL-gap/global-vs-org/keyless-capture semantics.
- T6 expanded: executor cancellation contract (pre-dispatch cancel, post-dispatch shield-or-fenced-abort, no compensating abort vs live worker).
- T8 rewritten: egress outbox contract (independent event_uuid, PENDING→COMMIT_CONFIRMED→FLUSHED, commit marker, plane quarantine, best-effort append-failure degrade, claim_batch fencing, immutable cluster_instance_id).
- T10.5 added: EXP-F EvalReportCard implementation (quantized scores + CIs, INCOMPLETE on crash, artifact per T11a).
- T11 expanded: T11b decomposed into T11b.1–8; T11a security spec gains pull-credential boundary (encrypted storage, rotation, allowlist, audit, kill switch, redacted-minimal envelope).
- Provisional default recorded for gate: execution-lease recommendation = require `action_timeout_seconds < in_flight_ttl_seconds`.
<!-- /autoplan-accepted:eng -->
## Review record

### Autoplan phase 1 — CEO review record (RUN_ID main-autoplan-20261130-103048, 2026-11-30)

**Voices:** native subagent completed (INPUT `ceo 6798333…` matches voice snapshot). Outside Claude Code: `unavailable` — OAuth session expired + `claude-fable-5-2` unrecognized on this account; single-voice coverage, flagged per policy (missing coverage is never clean credit). Spec-loop reviewer: 2 MEDIUM + 3 LOW + 3 INFO concerns, all dispositioned (T0 added, ledger-claim corrected, T9 scope amended, summary fixed).

```
CEO DUAL VOICES — CONSENSUS TABLE:
  Dimension                           Native (in-host)  Claude Code  Consensus
  1. Premises valid?                  partial           —            N/A
  2. Right problem to solve?          yes               —            N/A
  3. Scope calibration correct?       no (EXP-A timing) —            N/A
  4. Alternatives sufficiently explored? partial        —            N/A
  5. Competitive/market risks covered? no               —            N/A
  6. 6-month trajectory sound?        conditional       —            N/A
CONFIRMED = n/a — outside unavailable; 2 single-voice criticals flagged below.
```

**Sections 1–11 (this run):**
1. Problem & tenets — core problem holds; moat premise corrected (F1); repositioning = taste.
2. Security & tenant isolation — org_id scoping, SSRF allowlist, fail-closed JWKS verified; reversibility contract accepted; no new findings.
3. Concurrency, persistence & rescue — fencing + BEGIN IMMEDIATE intact; pooled-tx semantics already a REALITY finding → T5 scope.
4. API & contract surface — mount-map + dual-init parity pinned; **JWKS ≤256KB body-cap contract gap vs shipped code → T0** (committed contract, unimplemented).
5. Data flow — Flow 1–4 enumerated; egress envelope `schema_version`/compat folded into T11a.
6. Failure modes — egress/JWKS contradiction classes previously amended; universal-undo implication removed by reversibility contract.
7. Testing & regression — D22 suite green (66 pytest); T5 live lane stays before EXP-D; report-card credibility contract added.
8. Performance & cost — executor-adapter naming corrected; contention vs native drivers unmeasured until T5 (marked).
9. DX & docs — deferred to DX phase; T9 TODOS-rewrite scope amended.
10. Rollout, ops & estimates — EXP-A estimate flagged as weakest number; T11a security/ops checklist accepted; canonical-ledger note added.
11. Design — UI scope detected; D25–D38 stand; depth deferred to Phase 2.

**Findings disposition (native voice):** F1 crit moat → accepted text fix + T11a matrix; reposition = TD-1. F2 crit EXP-A inversion → gates folded to T11a; demand-gate = TD-2. F3 high wedge = TD-3. F4 high ops spec → accepted (T11a). F5 high EXP-B naming → accepted. F6 high unsigned export → repositioned as integrity-verifiable diagnostic; signing → deferred TODOS. F7 high benchmark → accepted credibility contract. F8 high reversibility → accepted contract. F9 high async → accepted naming fix. F10 high ledger → accepted canonical note. F11 med estimate → accepted flag. F12 med envelope → accepted (T11a).

**TASTE DECISIONS → gate (not auto-decided):**
- TD-1: Moat repositioning — "own the open reversibility contract/SDK, integrate with gateways" vs current hosted-plane-competes path.
- TD-2: EXP-A demand gate — require design partners / paid LOI / narrower MVP slice before T11b, or proceed on spec-gate alone.
- TD-3: Revenue wedge — choose ONE track (self-host flat license vs hosted metered) as primary before building both billing surfaces.

REALITY: premise-table pass — 6/6 claims verified with file:line receipts; benchmark numbers measured; strategic differentiation claim corrected by landscape evidence (premise text amended) docs/designs/ceo-and-eng-review-plan.md:988
REALITY: already-done finding — historical rows stale in places: v0.4.0 landed (5254f8f–d62dac0), EXP-C landed (5604071–8b4754c), suite green (66 pytest); JWKS `jwks.py` now EXISTS but lacks committed ≤256KB cap → T0; canonical dispatch ledger = eng T0–T11 + design T11a–c (CEO T1–T12 list superseded) git:HEAD
REALITY: surface-check pass — jwks.py/jwt.ts exports verified; `[crypto]` extra in pyproject; `/mcp` routes unchanged src/agent_native_sdk/jwks.py:1
REALITY: binding-decisions pass — recorded ledger D1–D38 binding (gaps D14/D18–19/D24 annotated artifacts); stale "D1–D19" claim corrected docs/designs/ceo-and-eng-review-plan.md:1759
REALITY: numbers pass — LOC/exports/routes `[measured]`; benchmarks `[measured]` but single-workload internal (credibility contract added); EXP-A effort `[estimated]` flagged weakest docs/designs/ceo-and-eng-review-plan.md:2194
REALITY: deferred-asks pass — nothing silently dropped; carryover delights 2–6 + new deferrals all enumerated in T9 scope docs/designs/ceo-and-eng-review-plan.md:2180
REALITY: pr-count finding — no .gstack/ship-policy.json; rollout ~7+ PRs (v0.4.0+EXP-C done); PR split not enumerated per wave

### NOT in scope (CEO phase)
- MCP `2026-07-28` compat manifest — deferred TODOS (adoption-side risk noted).
- JWKS extras beyond committed scope: OIDC discovery doc, per-host circuit breaker, kid cardinality bound — deferred.
- RFC 8693 issuance/exchange, export signing, automated publish — remain deferred.
- Delights 2–6 — carryover opt-in pending (owner Justin Mafie).
- Gateway-integration product strategy — RESOLVED (gate TD-1a, 2026-11-30): own the open reversibility/idempotency contract + SDK; integrate with gateways (Kong/Stalwart-class) rather than compete head-on.

### What already exists (mapping)
- Idempotency/dry-run/rollback: `sdk.py` routes + `store.py` (lease fencing); org_id scoping shipped T1-era.
- JWT/JWKS: `jwt_auth.py` (HS256+verify), `jwks.py` RemoteJWKSFetcher (background TTL, SSRF guard, fail-closed) — cap missing → T0.
- Parity: `typescript/src/jwt.ts`; dual-init shim `python/agent_native_sdk/__init__.py` (manual export parity).
- Reversibility/rollback metrics: `benchmarks/` + console rows (pre-contract; upgrade = T-scope).

### Error & Rescue Registry (Section 2 delta)
| Path | Contract | Status |
|---|---|---|
| JWKS oversized body | reject >256KB, keep prior map, metric | MISSING → T0 |
| JWKS nil/empty/malformed | keep prior map + metric | shipped |
| kid unknown post-refresh | 401, never in-request fetch | shipped |
| delegation_policy raise | deny-closed 403 | planned T3 |
| egress buffer full | gap_marker + stop-new | planned T8 |

### Failure Modes Registry (delta)
| Mode | Handling | Status |
|---|---|---|
| Universal-undo overclaim | reversibility classes on ActionSpec | accepted, unimplemented |
| Stale-key 401 storm | background TTL + stale-while-error | shipped |
| Envelope version drift | schema_version + compat policy | accepted → T11a |
| Unsigned-export repudiation | checksum manifest (integrity only) | accepted risk D11; signing deferred |

### Dream-state delta
12-month ideal = trust layer + revenue plane. After this phase: SDK safety primitives land first (EXP-C done; T0/B/D/E/F ahead); EXP-A now carries a competitive matrix, ops/security spec, envelope versioning, and a pending demand gate — narrower but survivable vs prior "build whole hosted company" shape.

### CEO Completion Summary
- Mode: SELECTIVE EXPANSION (autoplan); plan's recorded D2 SCOPE EXPANSION honored (no accepted scope removed).
- Spec loop: 1 dispatch, 2 MEDIUM + 3 LOW concerns → all resolved as amendments.
- Voices: native completed (2 critical, 7 high, 2 medium); outside unavailable (single-voice).
- Accepted amendments: 11 (T0 task, moat correction, EXP-B/EXP-D naming, reversibility contract, T11a additions ×3, report-card contract, canonical-ledger note, T9 scope).
- Deferred: 4 items to TODOS; taste: 3 to gate (TD-1/2/3).
- REALITY: 7 tier-1 rows emitted; verdict target complete.

<!-- autoplan-accepted:ceo -->
- T0 (P0): enforce JWKS response body cap ≤256KB before JSON parse in `src/agent_native_sdk/jwks.py` and `typescript/src/jwt.ts`; reject oversized docs, keep prior key map, increment metric; tests both runtimes.
- Ledger claim corrected: binding set = recorded D1–D38; D14/D18–D19/D24 annotated numbering artifacts.
- T9 scope: TODOS.md rewrite includes autoplan deferrals (MCP 2026-07-28 compat manifest with negotiation risk, JWKS hardening extras, delight items) and carryover delights 2–6 opt-in stays pending.
- Layer-2 moat text corrected: in-SDK zero-dep posture + open reversibility contract replaces outdated "unique rollback" claim; competitive matrix is required T11a input.
- EXP-B renamed: delegated-claims verification + propagation (sub+act); not OBO parity; issuance/consent/scopes remain IdP-side; RFC 8693 deferred.
- EXP-D naming: async-compatible executor adapters (run_in_executor-wrapped sync stores, bounded pools); not native asyncpg/redis.asyncio; contention vs native unmeasured until T5.
- Reversibility contract: ActionSpec gains `reversibility` (reversible|compensatable|irreversible), `rollback_confidence`, `external_side_effect`; previews/console/plane show what cannot be undone; rollback metrics report by class.
- T11a additionally gates on: competitive matrix; security/operations spec (data inventory, controller/processor roles, retention/residency, key mgmt, incident/disclosure, backup/tenant-deletion, SLO/on-call, plane schema+migration lifecycle, billing reconciliation); egress envelope `schema_version` + forward/backward compat + deprecation policy.
- EXP-F report-card credibility contract: partner-supplied + blind workflows, irreversibility + partial-recovery cases, external-API runs, confidence intervals, published methodology.
- Unsigned audit export repositioned as integrity-verifiable diagnostic export; signing/hash-chain/timestamping deferred to TODOS.
- EXP-A effort figures flagged as estimates, not commitments; T11b demand-gate RESOLVED (gate TD-2a, 2026-11-30): demand signal required before T11b.
<!-- /autoplan-accepted:ceo -->
<!-- autoplan-baseline-edits:ceo {"sourceSha256":"5a9f997925af21886e6a831f711d67b1e07618e44914c27137e81ee69e5bd490","replacements":[{"oldText":"REALITY: deferred-asks pass TODOS.md tracks 3 deferrals (asyncpg/redis.asyncio stores P3, remote JWKS fetcher P3, hosted control plane + Stripe P2); TASKS.md Wave 5 unchecked TODOS.md:1-34","newText":"REALITY: deferred-asks pass TODOS.md tracks 3 deferrals (asyncpg/redis.asyncio stores P3, remote JWKS fetcher P3, hosted control plane + Stripe P2); TASKS.md Wave 5 unchecked TODOS.md:1-25"},{"oldText":"- [Layer 2] Nobody in the results ships transactional dry-run previews + compensating LIFO rollback as a primitive — still this SDK's moat. Two visible gaps vs the field: OAuth 2.0 on-behalf-of delegated identity and versioned tool provisioning + compliance audit export.","newText":"- [Layer 2 — corrected 2026-11-30 autoplan] The original \"nobody ships dry-run + LIFO rollback\" moat claim is outdated: Saga Gateway (deterministic dry-runs + guaranteed rollbacks), ChronoMCP (impact preview + approval + rollback + tamper-evident audit), Reversi (tool manifests + saga rollback + hash-chained ledger), ForgeCrux (dry-run/shadow + policy) now advertise adjacent primitives; Okta Agent Gateway/Auth0/Solo cover delegated identity more completely than verify-only claims. Restated moat: **in-SDK zero-added-dependency posture, FastAPI/Pydantic-native integration, typed self-healing error hints, local/offline operation, and an open reversibility contract** — the defensible position is owning the SDK-side safety contract, not claiming unique rollback. A competitive matrix (deployment model, integration depth, reversibility semantics, pricing/topology, SIEM, delegated-identity completeness) is required T11a input. Two visible gaps vs the field remain: delegated-claims verification (EXP-B, partial) and versioned tool provisioning + compliance audit export (EXP-E)."},{"oldText":"| `EXP-B` | OAuth 2.0 on-behalf-of delegated identity (extends `jwt_auth.py`) | Agent acts *as* the human who triggered it; tenant permissions follow the user, not a god-mode service key | M-L (human ~3d / CC ~1h) | medium — token exchange edge cases | closes the visible gap vs Arcade/CIO-pattern competitors |","newText":"| `EXP-B` | Delegated-claims verification + propagation (`sub`+`act`, extends `jwt_auth.py`) — NOT OBO parity: issuance/consent/scopes stay with the IdP; RFC 8693 exchange deferred | Agent carries the triggering user's identity; tenant permissions follow `delegation_policy`, not a god-mode service key | M-L (human ~3d / CC ~1h) | medium — claim-shape edge cases | partially closes the gap vs Arcade/Auth0-class delegated identity |"},{"oldText":"| `EXP-D` | Async store wrappers (asyncpg / redis.asyncio) (TODOS P3) | High-concurrency single-process users stop paying sync socket waits | S (human ~1d / CC ~25m) | low | removes the last sync bottleneck for edge runtimes |","newText":"| `EXP-D` | Async-compatible executor adapters — run_in_executor-wrapped sync stores on bounded pools (D23; NOT native asyncpg/redis.asyncio) (TODOS P3) | High-concurrency single-process users stop paying sync socket waits | S (human ~1d / CC ~25m) | low | removes most sync waiting; contention vs native drivers unmeasured until T5 live lane |"},{"oldText":"                          - Eval report card scoring rubric (what makes a partner \"pass\").","newText":"                          - Eval report card scoring rubric (what makes a partner \"pass\").\n                          - Report-card credibility contract (autoplan 2026-11-30): partner-supplied +\n                            blind workflows, irreversibility + partial-recovery cases, external-API\n                            runs beyond the local CRM, confidence intervals + reported failure modes;\n                            published task-selection methodology. Evidence for design-partner\n                            conversations, not proof of universal reliability."},{"oldText":"**Rollback posture:** every new component is additive/opt-in — JWKS fetcher (config flag off = static keys), egress client (flag off = zero outbound), async stores (separate classes), export/manifests (new routes only). Rollback = config flip, not data migration. Only irreversible piece: EXP-A plane's own store of provisioned keys (its own problem space).","newText":"**Rollback posture:** every new component is additive/opt-in — JWKS fetcher (config flag off = static keys), egress client (flag off = zero outbound), async stores (separate classes), export/manifests (new routes only). Rollback = config flip, not data migration. Only irreversible piece: EXP-A plane's own store of provisioned keys (its own problem space).\n\n**Reversibility contract (autoplan 2026-11-30, accepted):** `ActionSpec` gains `reversibility: reversible | compensatable | irreversible`, `rollback_confidence: float`, and `external_side_effect: bool`; dry-run previews, console rows and plane surfaces display what *cannot* be undone — no universal-undo implication (email sends, card charges, third-party side effects are `irreversible`/`compensatable`). Rollback metrics must report coverage by class, not a flat `exact_restore` claim."},{"oldText":"REALITY: binding-decisions pass — plan's own `## Decision ledger` D1–D19 is the binding set; D15–D17 override earlier defaults intentionally; zero-dep invariant carve-outs already recorded (EXP-D extras, D15 crypto extra); gstack-decision-search helper timed out → ledger read directly","newText":"REALITY: binding-decisions pass — plan's own `## Decision ledger` recorded set (D1–D38; gaps at D14/D18–D19/D24 are numbering artifacts of merged review rounds, not dropped decisions) is the binding set; D15–D17 override earlier defaults intentionally; zero-dep invariant carve-outs already recorded (EXP-D extras, D15 crypto extra); gstack-decision-search helper timed out → ledger read directly"},{"oldText":"amendments. D22's regression suite is sequenced FIRST per outside-review M8.\n","newText":"amendments. D22's regression suite is sequenced FIRST per outside-review M8.\n\n- [ ] **T0 (P0, human: ~2h / CC: ~10min)** — defect — JWKS `body cap (≤256KB)` contract-completion: Flow 1 commits a response-size cap but shipped `src/agent_native_sdk/jwks.py` + `typescript/src/jwt.ts` fetchers omit it; enforce cap before JSON parse in both runtimes, metric on rejection\n  - Surfaced by: autoplan spec-loop reviewer (2026-11-30) — committed contract vs shipped code gap\n  - Files: `src/agent_native_sdk/jwks.py`, `typescript/src/jwt.ts`, `tests/test_jwks_fetcher.py`, `typescript/test/v04_features.test.ts`\n  - Verify: oversized JWKS doc rejected + keeps prior key map + metric increments, both runtimes"},{"oldText":"- [ ] **T9 (P2, human: ~2d / CC: ~45min)** — remediation — routes/ package extraction (keep `_run_tx`/`_register_decorated_route` private); THREAT_MODEL rewrite + ADR-006; TODOS.md rewrite; DESIGN.md","newText":"- [ ] **T9 (P2, human: ~2d / CC: ~45min)** — remediation — routes/ package extraction (keep `_run_tx`/`_register_decorated_route` private); THREAT_MODEL rewrite + ADR-006; TODOS.md rewrite (incl. autoplan-2026-11-30 deferrals: MCP 2026-07-28 compat manifest w/ adoption-side negotiation risk, JWKS hardening extras, delight items; carryover delights 2–6 opt-in stays pending, owner Justin Mafie); DESIGN.md"},{"oldText":"- [ ] **T11 (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A control plane at `control-plane/` (D21): separate ingestion API service (D20) + Next.js UI (D17) + Postgres + Stripe dual-track (D16) + pull endpoint `GET /v1/records?org_id&since_seq&limit` + self-host container/Helm (D13) + compliance terms (M10). **D38 split: T11a = control-plane-ui-spec.md rewrite + DESIGN.md + authn contract (gates T11b); T11b = plane build per amended spec**","newText":"- [ ] **T11 (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A control plane at `control-plane/` (D21): separate ingestion API service (D20) + Next.js UI (D17) + Postgres + Stripe dual-track (D16) + pull endpoint `GET /v1/records?org_id&since_seq&limit` + self-host container/Helm (D13) + compliance terms (M10). **D38 split: T11a = control-plane-ui-spec.md rewrite + DESIGN.md + authn contract (gates T11b); T11b = plane build per amended spec. Autoplan 2026-11-30: T11a must additionally include (a) the competitive matrix, (b) a security/operations spec — data inventory+classification, controller/processor roles, retention/deletion/residency, key mgmt+tenant boundaries, incident/disclosure process, backup/restore+tenant deletion, SLO/on-call/abuse ownership, plane schema+migration lifecycle, billing reconciliation, and (c) the egress event-envelope `schema_version` + forward/backward compat + deprecation/migration policy. T11b demand-gate RESOLVED (gate TD-2a, 2026-11-30): T11b build requires a demand signal — design partners / paid LOI / narrower MVP slice — before starting; T11a spec proceeds unconditionally. Revenue wedge RESOLVED (gate TD-3a): self-host flat license is the primary billing track (ships with Helm/container); hosted metered is secondary pending demand.**"}]} -->

### Autoplan phase 2 — Design review record (RUN_ID main-autoplan-20261130-103048, 2026-11-30)

**Voices:** native subagent completed (INPUT `design d068de2b…` matches voice snapshot; verdict: implementable only because T11a gates the build — 0 Critical, 7 High, ~15 Medium, 2 Low). Outside Claude Code: `unavailable` — OAuth session still expired (rechecked this phase); single-voice coverage, highs flagged per policy. DESIGN SETUP: DESIGN_READY but mockups stayed opted-out (no image API key — plan's own deferred decision honored; text-only per Step 0.5 skip rule).

```
DESIGN DUAL VOICES — LITMUS SCORECARD:
  Check                                  Native  Claude Code  Consensus
  1. Brand unmistakable first screen?    —       —            N/A
  2. One strong visual anchor?           —       —            N/A
  3. Scannable by headlines only?        —       —            N/A
  4. Each section one job?               —       —            N/A
  5. Cards necessary?                    —       —            N/A
  6. Motion improves hierarchy?          —       —            N/A
  7. Premium sans decorative shadows?    —       —            N/A
  Hard rejections triggered:             0       —            N/A
```
(Single-voice: plan contains no implemented pixels; litmus cells deferred to the T11a spec-quality gate + post-build /design-review.)

**Pass ratings (initial → post-fix, autoplan auto-decided):**
| Pass | Score | Note |
|---|---|---|
| Step 0 initial | 3/10 | strong on system states, thin on human states + first-run routing |
| P1 Info architecture | 5 → 8 | empty-fleet routing + badge precedence + stale wireframe now specified |
| P2 Interaction states | 4 → 8 | 6 missing states now required T11a deliverables (dead-air, pull-loss, expired-at-click, egress-degraded, role×topology, zero-data) |
| P3 Journey | 4 → 7 | alert→deep-link + payoff beat specified; billing-select position + topology default = taste |
| P4 Specificity | 5 → 8 | diff-format + PERSUADE content + card-format specs now required; no hard rejections |
| P5 Design system | 3 → 7 | no DESIGN.md (T11a.2 already scheduled); token vocabulary now explicit |
| P6 Responsive/a11y | 4 → 7 | D33/D35 cover type/targets; per-viewport intent now T11a-required |
| P7 Decisions | — | 4 taste decisions deferred to gate |
| **Overall (min P1–P6)** | **3 → 7** | sub-8 → status `issues_open` |

**Findings disposition:** all 7 High + 10 Medium auto-decided → folded into T11a required spec deliverables (see amended task row) + stale-wireframe supersede annotation; 5 Low items batched into T11a coverage requirement. Nothing dropped.

**Taste decisions held for the gate (unresolved):**
- DD-1: topology-picker default + capability-asymmetry copy — should pull be the visually-defaulted capable option ("push = observe-only; pull = full control")? Reviewer recommends explicit copy at minimum.
- DD-2: billing-track selection position — keep before first rollback preview (commitment-first) or move after (value-first conversion)? Reviewer recommends value-first or a trial/evaluation state.
- DD-3: seeded demo-cluster first-run vs zero-data-first-class Fleet view — demo data helps evaluation but risks dishonest-looking product data.
- DD-4: billing under-count visibility — customer-visible reconciliation line items (recommended, honest-posture consistent) vs operator-side silent correction.

**Reality check:** findings grounded on plan text + shipped console.py surface; D25–D38 contracts and state-map amendments verified in-file. T11a expansion is spec debt, not new build scope — the build stays gated on the T11a→T11b chain.

<!-- autoplan-accepted:design -->
- T11a required spec deliverables added (18 items): empty-fleet→ceremony routing, ceremony dead-air/timeout diagnostics, pull-loss mid-session state, pullRequired affordance registry + role×topology matrix, stale-data mutation fresh-read rule, cluster_id identity contract, reversibility-class rendering on all preview/KPI surfaces, alert→deep-link triage, expired-at-click transition, fleet-row badge precedence, metered-egress degraded state, rollback-preview diff format spec, PERSUADE content spec (tier→track mapping), dunning journey row, plane↔console context-transition treatment, zero-data Fleet view, confirmation payoff beat, report-card artifact format.
- Stale Waves 1–2 wireframe annotated as superseded (D26 IA + reversibility-by-class KPI rule).
- T11a spec-quality gate added: /plan-design-review re-run on rewritten spec before T11b.
- Provisional defaults recorded for gate: ceremony-as-empty-state, customer-visible under-count reconciliation recommended, self-contained HTML report card recommended.
<!-- /autoplan-accepted:design -->
<!-- autoplan-baseline-edits:design {"sourceSha256":"1fd64f7a22e1f3f1ee4155cdd1a8d04e63ab89c8660bd60fe2c8414d4b4135e9","replacements":[{"oldText":"| /llms.txt | /mcp/rpc | [ Approve Dry-Run (Enter) ]          [ Execute LIFO Rollback (Cmd+Z) ]    |\n+----------------------+---------------------------------------------------------------------------+\n```\n\n---\n\n## Answered Decisions","newText":"| /llms.txt | /mcp/rpc | [ Approve Dry-Run (Enter) ]          [ Execute LIFO Rollback (Cmd+Z) ]    |\n+----------------------+---------------------------------------------------------------------------+\n```\n\n> **Superseded (autoplan design review, 2026-11-30):** this Waves 1–2 wireframe predates the EXP-A IA (D26 Fleet → Cluster → Org → Records); its sidebar items are embedded-console views, not plane views. Its `Self-Healed: 100%` header KPI is an anti-pattern — per the reversibility contract, every KPI/preview surface must report rollback coverage **by class** (`reversible | compensatable | irreversible`), never a flat success percentage. T11a replaces it.\n\n---\n\n## Answered Decisions"},{"oldText":"  - Verify: spec covers every row of the amended state map + user flow diagram\n- [ ] **T11a.2","newText":"  - Verify: spec covers every row of the amended state map + user flow diagram; **spec-quality gate (autoplan 2026-11-30): re-run `/plan-design-review` on the rewritten spec before T11b unlocks**\n  - **Required spec deliverables (autoplan design review 2026-11-30 — all must be specified in T11a, not left to implementer discretion):**\n    - Empty-fleet first-run routing: the connect ceremony IS the empty-fleet state (auto-presented with fleet-grid skeleton behind); ceremony becomes nav-accessible only after ≥1 cluster. RESOLVED (gate, 2026-11-30): provisional default committed — ceremony-as-empty-state.\n    - Connect-ceremony dead-air/timeout state: after ~60–120s listening with no first event → diagnostic checklist state (verify env var / egress flag / URL reachability / key validity) + \"send test event\" affordance + skip-to-explore escape.\n    - Pull-connectivity-loss mid-session state: cluster badge flips to read-only/degraded, in-flight mutation affordances disabled with tooltip, alert fired (ties D37).\n    - `pullRequired` affordance registry: single enumerated matrix element → gated behavior (disabled+tooltip / hidden / read-only render), one shared disabled-treatment component, role × topology interaction (effective permission = min(role, topology)). Topology default RESOLVED (gate DD-1a, 2026-11-30): pull is the visually-defaulted capable option + capability-asymmetry copy ('push = observe-only; pull = full control'). Under-count visibility RESOLVED (gate DD-4a): customer-visible reconciliation under-count line items — honest posture, never silent correction.\n    - Stale-data mutation rule: mutation affordances require a fresh-read confirm round-trip (re-fetch on actuation), or are blocked when last-ingest exceeds the D30 threshold.\n    - `cluster_id` identity contract: ceremony step 6 writes the chosen identity into the emitted config snippet/SDK config (identity lives at the SDK; name is a plane-side display label); multi-`\"default\"` collisions render as an ungrouped warning state prompting rename-at-source.\n    - Reversibility-class rendering: every preview/record/plan-delta surface shows `reversible | compensatable | irreversible` + `rollback_confidence` per action; fleet/diagnostics rollups report coverage by class — never a flat \"self-healed %\" (old wireframe superseded).\n    - Alert → deep-link triage path: every alert destination resolves to the specific cluster + surface (buffer view for gap_marker, approvals queue for TTL, cluster health for offline), never a generic dashboard.\n    - Expired-approval-at-click transition: row flips to expired treatment (not silently removed), action returns typed error with copy, queue re-sorts.\n    - Fleet-row badge precedence: TTL-expiring approvals > buffer-saturated/breaker > stale-ingest, or a fixed multi-badge row layout.\n    - Metered-track billing-egress degraded state: grace window → banner → documented entitlement behavior on customer-side egress failure.\n    - Rollback-preview diff format spec: side-by-side JSON vs field-level table; behavior on non-JSON snapshots.\n    - PERSUADE track-selection content spec: named objections + proof + risk reversal; $149–499/mo tiers mapped to flat-vs-metered tracks. Billing-select position RESOLVED (gate DD-2a, 2026-11-30): late in ceremony — value shown (cluster connected, first rollback preview) before the paywall.\n    - Dunning journey spec row: failed payment → grace → downgrade → data-retention behavior per M10.\n    - Plane ↔ embedded-console context-transition treatment: deep link carries record context and shows a location banner (\"cluster's embedded console\") across the D33 font fork.\n    - Zero-data Fleet state as first-class designed view. Seeded demo-cluster RESOLVED (gate DD-3a, 2026-11-30): offer the seeded demo-cluster option in empty-fleet — clearly labeled demo data, never fabricated as real.\n    - First-event confirmation payoff beat: confirmation micro-interaction + immediate deep-link into that first record.\n    - Report-card shareable artifact format decision for EXP-F (self-contained HTML recommended; spec in T7/T10).\n- [ ] **T11a.2"}]} -->

---

### Phase 2.5 — DX Review (`plan-devex-review`) — autoplan 2026-11-30

**Voices:** native subagent completed (INPUT `dx 4aa42b02…` matches voice snapshot; verdict NOT CLEARED — issues open: 0 Critical / no CAP4, 4 CAP6 High, 6 Medium, 5 Low). Outside Claude Code: `unavailable` — model-catalog miss on `claude-fable-5-2`, OAuth session also expired (rechecked this phase); single-voice coverage, highs flagged per policy.

**Step 0:** persona = agent-developer integrating governed actions into a FastAPI service (reused from plan's own positioning; no correction needed). Competitive benchmark: error-hint DX vs PyJWKClient/jwks-client sync-fetch norms held (no-in-request-fetch stays differentiated); self-healing `field_hints`/`retry_example` is the signature feature — and the source of the CAP6 findings when only half-wired. TTHW target + magical-moment vehicle deferred to gate (DX-1, DX-2). Mode: TRIAGE vs POLISH deferred to gate (DX-3).

**Criterion scores (native):** getting-started/TTHW 4/10, API/CLI ergonomics 7/10, error handling 6/10 (CAP6-capped), documentation 4/10, escape hatches 8/10.

**Findings disposition (native voice):**
- CAP6 #1 `fix`/`hint` missing on all non-422 4xx codes → accepted → T0.5
- CAP6 #2 `recovery` (`retryable`/`retry_after`/`side_effects`) unspecified on all error paths → accepted → T0.5
- CAP6 #3 `trace`/`trace_id` missing on 500 bodies (T5 logs it, response doesn't) → accepted → T0.5
- CAP6 #4 rollback `partial_failure` `errors=[str]` loses which step failed → accepted → T0.5 (`failed_steps[]`/`completed_steps[]`)
- F-5 no committed quickstart/copy-paste examples; TTHW unmeasurable; only onboarding lives in a pending delight → accepted → T0.6 + delight #5 promoted to committed
- F-6 s-vs-ms config-unit divergence Py↔TS → accepted → T0.6 (duration strings both runtimes)
- F-7 TS ships registry-only, no transport — silent expectation break → accepted → T0.6 (README/package loudness)
- F-8 Node 22 `--experimental-strip-types` floor undocumented → accepted → T0.6
- F-9 redaction gap on snapshot/display surfaces + `RollbackResult.errors` → accepted → T0.5
- F-10 zeroed `/mcp/diagnostics` for unseen orgs ambiguous → accepted → T0.5 (`known_org` marker)
- L-1 dual `import_openapi_routes` surfaces → accepted → T0.6 docs-primary
- L-2 41 flat `__all__` exports → noted, deferred (namespaced submodules when surface grows)
- L-3 JSON-RPC `-32602` missing `data` naming offending param → accepted → T0.5
- L-4 `python/` vs `src/` shim divergence → noted, parity assert covers detection
- L-5 fixed defaults without opt-outs → noted, config candidates

**Taste decisions held for the gate (unresolved):**
- DX-1: TTHW target — proposed ≤10 min to first governed action (install→mount→action→dry-run); reviewer scored current path 4/10 unmeasurable until T0.6 lands.
- DX-2: magical-moment vehicle — proposed: the dry-run→self-healed-4xx→live→rollback loop as onboarding centerpiece (signature DX feature as the wow moment) vs a plane-first demo-cluster moment (interacts with DD-3).
- DX-3: DX mode — TRIAGE (only the T0.5/T0.6 gate tasks) vs POLISH (also commit L-2 namespace surface + L-5 opt-outs now).

**Reality check:** findings grounded on plan text; CAP4 triggers checked against every error path — none found (redaction applied to export+`/mcp/records`; `partial_failure`→500 already fixed; hints are non-destructive; no TTY-blocking flow). T0.5/T0.6 are contract/doc completion tasks, not new scope.

<!-- autoplan-accepted:dx -->
- T0.5 added: agent-ready error contract completion — `fix`/`hint` on all 4xx codes; `retryable`+`retry_after_seconds`+`side_effects` on all error paths; `trace_id`/`request_id` on 500 bodies; structured `failed_steps[]`/`completed_steps[]` on rollback `partial_failure`; `-32602` `data` param naming; redaction extension to all snapshot-display surfaces + `RollbackResult.errors`; `known_org`/`first_seen_at` on `/mcp/diagnostics`.
- T0.6 added: committed README quickstart (delight #5 promoted), runnable examples for dry-run→live→rollback/JWKS/delegation/export, duration-string config acceptance both runtimes, TS registry-scope loudness, Node 22 engines documentation, `import_openapi_routes` docs-primary.
- Delight #5 (README quickstart) promoted from opt-in pending to committed.
- Provisional defaults recorded for gate: ≤10-min TTHW target, error-contract loop as magical moment, TRIAGE minimum commitment.
<!-- /autoplan-accepted:dx -->
<!-- autoplan-baseline-edits:dx {"sourceSha256":"32c3a58240c7bf8412cf46c05950803147e9102b96bc263e62d44db44d3509d4","replacements":[{"oldText":"5. README quickstart for Postgres/Redis stores + JWT federation. **[opt-in pending — owner: Justin Mafie, decided at next delight opt-in ceremony]**","newText":"5. README quickstart for Postgres/Redis stores + JWT federation. **[COMMITTED — promoted by autoplan DX review 2026-11-30 → T0.6; an opt-in delight cannot carry the only getting-started path for six shipped workstreams]**"},{"oldText":"  - Verify: oversized JWKS doc rejected + keeps prior key map + metric increments, both runtimes\n","newText":"  - Verify: oversized JWKS doc rejected + keeps prior key map + metric increments, both runtimes\n- [ ] **T0.5 (P1, human: ~1d / CC: ~30min)** — defect — agent-ready error contract completion (autoplan DX review 2026-11-30, 4 CAP6): the plan's signature self-healing-error feature is only half-specified — `field_hints`+`retry_example` exist only on `422 SCHEMA_VALIDATION_FAILED`. Extend `AgentErrorResponse` so EVERY rejection path carries the full contract:\n  - `fix`/`hint` field populated for all 4xx codes (`428 DRY_RUN_REQUIRED` → send `X-Dry-Run: true` preview first; `409 IDEMPOTENCY_KEY_IN_FLIGHT` → safe to retry after lease; `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` → terminal, mint new key; `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` → fix-and-retry; `403 GLOBAL_ROLLBACK_DISABLED` → `enable_global_rollback=True` or per-tx `/mcp/transactions/{tx}/rollback`; `403 TENANT_MISMATCH`; `401 INVALID_AUTH_TOKEN` incl. JWKS unknown-kid)\n  - `recovery` classification on the wire: `retryable: bool` + `retry_after_seconds` (or `Retry-After` header on `409 IN_FLIGHT` ≤ lease TTL) + `side_effects: none|partial|complete|unknown`\n  - `trace` on 500s: `trace_id`/`request_id` in `DRY_RUN_FAILED`/`SNAPSHOT_FAILED`/`INTERNAL_ACTION_ERROR` bodies, echoed via the existing `X-Agent-*` header wiring (joins caller-visible failures to T5 log traces)\n  - structured `context` on rollback `partial_failure`: `RollbackResult.errors=[str]` → `failed_steps[]{action_name, idempotency_key, error_code, message}` + `completed_steps[]` (the documented \"retry k..N\" recovery must be actionable from the payload)\n  - JSON-RPC `-32602` error `data` names the offending param\n  - redaction coverage extension: `redact_sensitive_data` applies to dry-run previews, `pre_state_snapshot`/`post_state_snapshot` rendering (console + plane diff), and `RollbackResult.errors` strings — no raw-snapshot PII/secret leakage on any display surface\n  - `/mcp/diagnostics` unseen-org disambiguation: `known_org: bool` / `first_seen_at` (or explicit `empty` marker) so \"org doesn't exist\" ≠ \"healthy tenant, zero traffic\"\n  - Files: `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/models.py` (schema), `src/agent_native_sdk/store.py`, `typescript/src/index.ts` + `types.ts` (parity), `tests/`\n  - Verify: every error-code path returns `fix`+`retryable`+`side_effects`; 500 bodies carry `trace_id`; `partial_failure` payload enumerates failed/completed steps; snapshot surfaces render redacted; parity assert passes both runtimes\n- [ ] **T0.6 (P1, human: ~1d / CC: ~30min)** — docs — getting-started + surface expectation fixes (autoplan DX review 2026-11-30):\n  - committed README quickstart (promoted delight #5): enumerated zero-to-hello path — `pip install` → `AgentNativeSDK()` → `sdk.mount(app)` → `@agent_action` → curl `X-Dry-Run: true` → live call → `POST /mcp/transactions/{tx}/rollback`; covers Postgres/Redis stores + JWT federation. TTHW target RESOLVED (gate DX-1a, 2026-11-30): ≤10 minutes to first governed action — measured and published in the README. Magical-moment vehicle RESOLVED (gate DX-2a): the dry-run→self-healed-4xx→live→rollback error-contract loop is the onboarding centerpiece. DX mode RESOLVED (gate DX-3a): TRIAGE — T0.5/T0.6 gate tasks only; L-2/L-5 opt-outs stay opt-in.\n  - runnable copy-paste examples: dry-run→live→rollback loop, JWKS config, delegated claims (EXP-B), export verify (EXP-E/F) — EXP-B/C/D/E/F currently ship with zero user-facing docs (T8 covers internals only)\n  - config-unit convergence: accept duration strings/`timedelta` on both runtimes (Python `dry_run_ttl_seconds=900.0` vs TS `dryRunTtlMs=900_000` is a copy-paste footgun — pass `60`, get 60ms); or standardize one unit + deprecation shim\n  - TS surface expectation: top-of-README + package description state `agent-native-sdk` TS is a client/registry (`AgentNativeTSRegistry`), not the governed gateway; transport tracked on roadmap\n  - Node floor: document Node 22 `--experimental-strip-types` requirement in README + `package.json` `engines`; compiled-dist fallback tracked\n  - docs primary surface: pick one `import_openapi_routes` entry point (method vs module function) as documented primary\n  - Files: `README.md`, `docs/`, `typescript/package.json`, examples dir\n  - Verify: a fresh reader can run the enumerated quickstart end-to-end; both runtimes accept duration strings; README states TS scope + Node floor\n"}]} -->

---

### Phase 3 — Eng Review (`plan-eng-review`) — autoplan 2026-11-30

**Voices:** native subagent completed (INPUT `eng 00280c69…` matches voice snapshot; verdict NOT CLEARED — blocked until corrections: 5 Critical, 5 High, 2 Medium). Outside Claude Code: `unavailable` — model-catalog miss on `claude-fable-5-2`, OAuth session also expired; single-voice coverage, criticals flagged per policy.

**Findings disposition (native voice):**
- C1 stale ledger (drops green-baseline task, omits EvalReportCard build, violates rollout order, lists shipped work as future) → accepted → ledger rebuilt: T-1 baseline verify added, T1/T2 marked residual, T9 resequenced before surface work, T5 lanes resequenced before store mutations, T10.5 EvalReportCard added
- C2 egress write-ahead non-atomic + sidecar SPOF + phantom events + multi-worker ownership → accepted → T8 rewritten as full outbox contract (durable event_uuid independent of idempotency_key, PENDING→COMMIT_CONFIRMED→FLUSHED + commit marker, plane quarantine, best-effort-degrade on append failure, claim_batch fencing)
- C3 pull watermark unimplementable (no record_seq on records/Protocol/TS) → accepted → T4 expanded (record_seq cross-runtime, iter_records_range returns next_since_seq+gaps, index, TTL-gap + global-vs-org + keyless-capture semantics)
- C4 cross-process duplicate rollback/mutation (asyncio locks, lease-expiry reclaim) → accepted → T3 expanded (durable rollback claim + fencing token + recheck-before-callback); execution-lease guarantee choice → ED-1
- C5 JWKS cap unenforceable post-download + DNS-rebind TOCTOU → accepted → T0 rewritten (streamed byte-count cap, lying-Content-Length + chunked overflow, pinned connect address w/ SNI+Host preserved, jwks_response_too_large metric)
- H6 reversibility contract unowned → accepted → T0.7 (wire models, additive+versioned, unsafe defaults never `reversible`)
- H7 replay-header session confusion → accepted → T0.8 (allowlist; never replay Set-Cookie/volatile/hop-by-hop)
- H8 side_effects unsafe semantics + RollbackResult wire break → accepted → T0.5 amended (evidence-based classes, `unknown` default; `errors` retained + additive structured steps)
- H9 pull/control credential boundary under-specified → accepted → T11a security spec gains: encrypted control-actuate storage, rotate-on-leave, default-off + per-action allowlist + audit + kill switch, redacted-minimal pull envelope w/ separately-scoped raw access
- H10 executor cancellation semantics undefined → accepted → T6 expanded (pre-dispatch cancel / post-dispatch shield-or-fenced-abort / never compensating abort vs live worker)
- M11 env lanes incomplete + missequenced → accepted → T5 rewritten (no-extra import lane + crypto lane + live PG/Redis before store mutations)
- M12 T11b monolithic → accepted → T11b decomposed into T11b.1–T11b.8

**Taste decisions held for the gate (unresolved):**
- ED-1: execution-lease guarantee — require `action_timeout_seconds < in_flight_ttl_seconds` + lease renewal (strong, constrains slow actions) vs document downgraded guarantee (metadata-safe, external effect may duplicate on reclaim).

**Reality check:** criticals grounded on shipped code (`store.py:687` keyless no-persist, `sdk.py:859-860` in-process locks, `jwks.py:70-73` whole-body fetch, `store.py:83-105` no seq field) — all verified against tree. Ledger now matches shipped state (T1/T2 residual, T-1 gate).

<!-- autoplan-accepted:eng -->
- Task ledger rebuilt: T-1 green-baseline gate added; T1/T2 marked residual (D22 suite + JWKS/crypto shipped); T9 routes-extraction resequenced before surface work; T5 env lanes (no-extra + crypto + live PG/Redis) resequenced before T3/T4 store mutations.
- T0 expanded to transport hardening: streamed ≤256KB byte-count cap (lying Content-Length + chunked overflow), DNS-rebind-resistant pinned connect address (SNI+Host preserved), `jwks_response_too_large` metric.
- T0.5 amended: evidence-based `side_effects` (`none`=pre-dispatch, `complete`=observed commit, `partial`=explicit report only, `unknown`=default); `RollbackResult.errors` retained + additive `failed_steps[]`/`completed_steps[]`.
- T0.7 added: reversibility wire contract (`reversibility`/`rollback_confidence`/`external_side_effect`, unsafe defaults never `reversible`, additive+versioned, full parity).
- T0.8 added: replay-header allowlist (no Set-Cookie/volatile/hop-by-hop replay).
- T3 expanded: durable cross-process rollback claim + fencing token + recheck-before-callback; execution-lease guarantee deferred to ED-1.
- T4 expanded: `record_seq` cross-runtime + `iter_records_range` returning `next_since_seq`+gaps + TTL-gap/global-vs-org/keyless-capture semantics.
- T6 expanded: executor cancellation contract (pre-dispatch cancel, post-dispatch shield-or-fenced-abort, no compensating abort vs live worker).
- T8 rewritten: egress outbox contract (independent event_uuid, PENDING→COMMIT_CONFIRMED→FLUSHED, commit marker, plane quarantine, best-effort append-failure degrade, claim_batch fencing, immutable cluster_instance_id).
- T10.5 added: EXP-F EvalReportCard implementation (quantized scores + CIs, INCOMPLETE on crash, artifact per T11a).
- T11 expanded: T11b decomposed into T11b.1–8; T11a security spec gains pull-credential boundary (encrypted storage, rotation, allowlist, audit, kill switch, redacted-minimal envelope).
- Provisional default recorded for gate: execution-lease recommendation = require `action_timeout_seconds < in_flight_ttl_seconds`.
<!-- /autoplan-accepted:eng -->
<!-- autoplan-baseline-edits:eng {"sourceSha256":"cf0edcc44c1b04335b1f7869d496e92a878b2ff54bb7aef408964656d70eddc2","replacements":[{"oldText":"- [ ] **T0 (P0, human: ~2h / CC: ~10min)** — defect — JWKS `body cap (≤256KB)` contract-completion: Flow 1 commits a response-size cap but shipped `src/agent_native_sdk/jwks.py` + `typescript/src/jwt.ts` fetchers omit it; enforce cap before JSON parse in both runtimes, metric on rejection\n  - Surfaced by: autoplan spec-loop reviewer (2026-11-30) — committed contract vs shipped code gap\n  - Files: `src/agent_native_sdk/jwks.py`, `typescript/src/jwt.ts`, `tests/test_jwks_fetcher.py`, `typescript/test/v04_features.test.ts`\n  - Verify: oversized JWKS doc rejected + keeps prior key map + metric increments, both runtimes\n- [ ] **T0.5 (P1, human: ~1d / CC: ~30min)** — defect — agent-ready error contract completion (autoplan DX review 2026-11-30, 4 CAP6): the plan's signature self-healing-error feature is only half-specified — `field_hints`+`retry_example` exist only on `422 SCHEMA_VALIDATION_FAILED`. Extend `AgentErrorResponse` so EVERY rejection path carries the full contract:\n  - `fix`/`hint` field populated for all 4xx codes (`428 DRY_RUN_REQUIRED` → send `X-Dry-Run: true` preview first; `409 IDEMPOTENCY_KEY_IN_FLIGHT` → safe to retry after lease; `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` → terminal, mint new key; `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` → fix-and-retry; `403 GLOBAL_ROLLBACK_DISABLED` → `enable_global_rollback=True` or per-tx `/mcp/transactions/{tx}/rollback`; `403 TENANT_MISMATCH`; `401 INVALID_AUTH_TOKEN` incl. JWKS unknown-kid)\n  - `recovery` classification on the wire: `retryable: bool` + `retry_after_seconds` (or `Retry-After` header on `409 IN_FLIGHT` ≤ lease TTL) + `side_effects: none|partial|complete|unknown`\n  - `trace` on 500s: `trace_id`/`request_id` in `DRY_RUN_FAILED`/`SNAPSHOT_FAILED`/`INTERNAL_ACTION_ERROR` bodies, echoed via the existing `X-Agent-*` header wiring (joins caller-visible failures to T5 log traces)\n  - structured `context` on rollback `partial_failure`: `RollbackResult.errors=[str]` → `failed_steps[]{action_name, idempotency_key, error_code, message}` + `completed_steps[]` (the documented \"retry k..N\" recovery must be actionable from the payload)\n  - JSON-RPC `-32602` error `data` names the offending param\n  - redaction coverage extension: `redact_sensitive_data` applies to dry-run previews, `pre_state_snapshot`/`post_state_snapshot` rendering (console + plane diff), and `RollbackResult.errors` strings — no raw-snapshot PII/secret leakage on any display surface\n  - `/mcp/diagnostics` unseen-org disambiguation: `known_org: bool` / `first_seen_at` (or explicit `empty` marker) so \"org doesn't exist\" ≠ \"healthy tenant, zero traffic\"\n  - Files: `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/models.py` (schema), `src/agent_native_sdk/store.py`, `typescript/src/index.ts` + `types.ts` (parity), `tests/`\n  - Verify: every error-code path returns `fix`+`retryable`+`side_effects`; 500 bodies carry `trace_id`; `partial_failure` payload enumerates failed/completed steps; snapshot surfaces render redacted; parity assert passes both runtimes\n- [ ] **T0.6 (P1, human: ~1d / CC: ~30min)** — docs — getting-started + surface expectation fixes (autoplan DX review 2026-11-30):\n  - committed README quickstart (promoted delight #5): enumerated zero-to-hello path — `pip install` → `AgentNativeSDK()` → `sdk.mount(app)` → `@agent_action` → curl `X-Dry-Run: true` → live call → `POST /mcp/transactions/{tx}/rollback`; covers Postgres/Redis stores + JWT federation.\n  - runnable copy-paste examples: dry-run→live→rollback loop, JWKS config, delegated claims (EXP-B), export verify (EXP-E/F) — EXP-B/C/D/E/F currently ship with zero user-facing docs (T8 covers internals only)\n  - config-unit convergence: accept duration strings/`timedelta` on both runtimes (Python `dry_run_ttl_seconds=900.0` vs TS `dryRunTtlMs=900_000` is a copy-paste footgun — pass `60`, get 60ms); or standardize one unit + deprecation shim\n  - TS surface expectation: top-of-README + package description state `agent-native-sdk` TS is a client/registry (`AgentNativeTSRegistry`), not the governed gateway; transport tracked on roadmap\n  - Node floor: document Node 22 `--experimental-strip-types` requirement in README + `package.json` `engines`; compiled-dist fallback tracked\n  - docs primary surface: pick one `import_openapi_routes` entry point (method vs module function) as documented primary\n  - Files: `README.md`, `docs/`, `typescript/package.json`, examples dir\n  - Verify: a fresh reader can run the enumerated quickstart end-to-end; both runtimes accept duration strings; README states TS scope + Node floor\n- [ ] **T1 (P1, human: ~1d / CC: ~30min)** — tests — D22 pinned contract: `tests/test_route_mount_map.py` (all 14 routes + middleware order + envelope golden) + `tests/test_jwt_vectors.py` (HS256, kid rotation, custom_signature_verifier, expiry/aud — ported TS vectors)\n  - Surfaced by: Section 3 — regression contract (D22); jwt_auth.py zero Python coverage\n  - Files: `tests/test_route_mount_map.py`, `tests/test_jwt_vectors.py`\n  - Verify: `pytest tests/test_route_mount_map.py tests/test_jwt_vectors.py` green before AND after refactor\n- [ ] **T2 (P1, human: ~1.5d / CC: ~40min)** — jwt — EXP-C JWKS fetcher + `[crypto]` RS256/ES256 (D15); fetcher owns key map (frozen+slots seam, `Mapping | Callable` contract); fail-closed unknown-kid + background TTL refresh (zero request-path I/O)\n  - Surfaced by: Outside review #2 findings 2, 7 — contradicted contract text\n  - Files: `src/agent_native_sdk/jwt_auth.py`, `typescript/src/jwt.ts`, `pyproject.toml`\n  - Verify: `pytest tests/test_jwks.py`; kid-miss → 401 never fetch; poisoned doc never replaces cache\n- [ ] **T3 (P1, human: ~2d / CC: ~45min)** — identity — EXP-B delegation claims + actor migration: `sub`+`act` fields on StoredIdempotencyRecord across all 5 impls; claims plumbing (authenticate_request_org → _resolve_bound_org → _ActionContext → commit_execution); `delegation_policy(claims, action_spec)->bool` post-dispatch, deny-closed\n  - Surfaced by: Outside review #2 finding 4, 10 — unenumerated migration + seam\n  - Files: `src/agent_native_sdk/store.py`, `distributed_stores.py`, `security.py`, `sdk.py`, `jwt_auth.py`, TS mirrors\n  - Verify: grant → allowed + actor recorded; no grant → 403; callback raise → deny-closed\n- [ ] **T4 (P2, human: ~1d / CC: ~30min)** — store — `iter_records_range(org_id, seq_lo, seq_hi)` as 16th Protocol method across 4 Python impls + TS; parametrized contract suite; `(org_id, seq)` index on PG; Redis TTL gap semantics documented\n  - Surfaced by: Outside review M5 + #2 finding 6 (corrected counts)\n  - Files: `src/agent_native_sdk/store.py`, `distributed_stores.py`, `typescript/src/index.ts`, `tests/stores/test_contract.py`\n  - Verify: parametrized suite green on all impls\n- [ ] **T5 (P2, human: ~1d / CC: ~30min)** — test-infra — env-parity lane (live PG/Redis) — sequenced BEFORE EXP-D per outside-review L15\n  - Surfaced by: Outside review #2 finding 15\n  - Files: `tests/env/`, CI lane\n  - Verify: contract suite runs against live PG/Redis\n- [ ] **T6 (P2, human: ~1d / CC: ~25min)** — async — EXP-D executor-wrapped stores (D23): AsyncIdempotencyStore via run_in_executor on bounded ThreadPoolExecutor (~8 workers) + middleware await seam; extras `[asyncio]`\n  - Surfaced by: D23 — contradictory designs resolved\n  - Files: `src/agent_native_sdk/async_stores.py` (new), `sdk.py`, `pyproject.toml`\n  - Verify: async ops complete; cancel mid-call; saturation bounded\n- [ ] **T7 (P2, human: ~1.5d / CC: ~35min)** — governance — EXP-E versioned manifests + audit export; manifest store = same backend family as records; export auth = org-scoped key + range bound; unsigned + SHA-256 checksums (D11)\n  - Surfaced by: Outside review #2 finding 10 — phantom admin tier dropped\n  - Files: `src/agent_native_sdk/manifest.py` (new), `sdk.py`\n  - Verify: build + checksum verify; corrupt manifest rejected; export honors range bound\n- [ ] **T8 (P2, human: ~1d / CC: ~30min)** — egress — SQLite WAL sidecar `sdk_egress_queue.db`; write-ahead + reconcile contract (event_id embeds idempotency_key); gap_marker + stop-new on full; plane dedupe drops phantom events\n  - Surfaced by: Outside review #2 finding 1 — trilemma resolution\n  - Files: `src/agent_native_sdk/egress.py` (new)\n  - Verify: crash mid-commit → no silent loss, no phantom billed event\n- [ ] **T9 (P2, human: ~2d / CC: ~45min)** — remediation — routes/ package extraction (keep `_run_tx`/`_register_decorated_route` private); THREAT_MODEL rewrite + ADR-006; TODOS.md rewrite (incl. autoplan-2026-11-30 deferrals: MCP 2026-07-28 compat manifest w/ adoption-side negotiation risk, JWKS hardening extras, delight items; carryover delights 2–6 opt-in stays pending, owner Justin Mafie); DESIGN.md\n  - Surfaced by: Section 1 — monolith + importable-internals flag\n  - Files: `src/agent_native_sdk/routes/`, `sdk.py`, `docs/`, `DESIGN.md`\n  - Verify: T1 mount-map golden stays green through extraction\n- [ ] **T10 (P3, human: ~1d / CC: ~25min)** — packaging — EXP-F partner docs + release checklist + asserts: required-symbol presence + src-vs-shim `__all__` parity (replaces impossible metadata-derived count; python/ shim)\n  - Surfaced by: Outside review #2 finding 9\n  - Files: `tests/test_smoke.py` (asserts), `python/agent_native_sdk/__init__.py`, `docs/`\n  - Verify: 2 stale asserts replaced; parity check fails build on divergence\n- [ ] **T11 (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A control plane at `control-plane/` (D21): separate ingestion API service (D20) + Next.js UI (D17) + Postgres + Stripe dual-track (D16) + pull endpoint `GET /v1/records?org_id&since_seq&limit` + self-host container/Helm (D13) + compliance terms (M10). **D38 split: T11a = control-plane-ui-spec.md rewrite + DESIGN.md + authn contract (gates T11b); T11b = plane build per amended spec. Autoplan 2026-11-30: T11a must additionally include (a) the competitive matrix, (b) a security/operations spec — data inventory+classification, controller/processor roles, retention/deletion/residency, key mgmt+tenant boundaries, incident/disclosure process, backup/restore+tenant deletion, SLO/on-call/abuse ownership, plane schema+migration lifecycle, billing reconciliation, and (c) the egress event-envelope `schema_version` + forward/backward compat + deprecation/migration policy. T11b demand-gate RESOLVED (gate TD-2a, 2026-11-30): T11b build requires a demand signal — design partners / paid LOI / narrower MVP slice — before starting; T11a spec proceeds unconditionally. Revenue wedge RESOLVED (gate TD-3a): self-host flat license is the primary billing track (ships with Helm/container); hosted metered is secondary pending demand.**\n  - Surfaced by: EXP-A + D20/D21 + pull-contract amendment\n  - Files: `control-plane/`, `docs/designs/control-plane-ui-spec.md` (rewrite)\n  - Verify: ingest authn + replay reject + schema-version; Stripe webhook raw-body/300s/dedupe; pull watermark resumes\n","newText":"- [ ] **T-1 (P0, human: ~1h / CC: ~5min)** — baseline — Land/verify v0.4.0 + green suite before expansion code: commit the landed 32-file diff (5254f8f–d62dac0 + EXP-C 5604071–8b4754c), confirm `pytest` green both runtimes, then start T0. Rollout contract requires a green baseline first; nothing else lands on a red suite.\n  - Surfaced by: autoplan eng review 2026-11-30 — rollout-order violation in ledger\n  - Verify: `pytest` + `node --test` green at HEAD before T0 work begins\n- [ ] **T0 (P0, human: ~4h / CC: ~20min)** — defect — JWKS transport hardening (expanded by autoplan eng 2026-11-30): Flow 1's ≤256KB body cap is not enforceable post-download (`resp.content`/`await resp.arrayBuffer()` materialize the whole body). Required: stream the body and count bytes — reject on `Content-Length > 256KB` AND on chunked/streamed overflow mid-read; pin the connect address to the validation-resolved IP (preserve SNI + Host + cert hostname validation) so a hostile resolver cannot answer public-IP-then-private-IP between check and fetch; dedicated `jwks_response_too_large` metric.\n  - Surfaced by: autoplan spec-loop reviewer + eng review (memory-exhaustion + DNS-rebind TOCTOU)\n  - Files: `src/agent_native_sdk/jwks.py`, `typescript/src/jwt.ts`, `tests/test_jwks_fetcher.py`, `typescript/test/v04_features.test.ts`\n  - Verify: streamed oversized doc rejected (lying Content-Length + chunked overflow), rebind-then-connect fixture fails closed, keeps prior key map, metrics increment, both runtimes\n- [ ] **T0.5 (P1, human: ~1d / CC: ~30min)** — defect — agent-ready error contract completion (autoplan DX 2026-11-30, 4 CAP6; semantics refined by eng review): extend `AgentErrorResponse` so EVERY rejection path carries the full contract:\n  - `fix`/`hint` field populated for all 4xx codes (`428 DRY_RUN_REQUIRED` → send `X-Dry-Run: true` preview first; `409 IDEMPOTENCY_KEY_IN_FLIGHT` → safe to retry after lease; `409 IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK` → terminal, mint new key; `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` → fix-and-retry; `403 GLOBAL_ROLLBACK_DISABLED` → `enable_global_rollback=True` or per-tx `/mcp/transactions/{tx}/rollback`; `403 TENANT_MISMATCH`; `401 INVALID_AUTH_TOKEN` incl. JWKS unknown-kid)\n  - `recovery` classification on the wire: `retryable: bool` + `retry_after_seconds` (or `Retry-After` header on `409 IN_FLIGHT` ≤ lease TTL) + `side_effects` with EVIDENCE-BASED semantics: `none` = validation/auth failure before dispatch only; `complete` = observed committed 2xx + store commit; `partial` = only when the action/host explicitly reports partial application; `unknown` = default for handler exceptions, timeouts, aborts, disconnects (never claim `none`/`partial` without evidence)\n  - `trace` on 500s: `trace_id`/`request_id` in `DRY_RUN_FAILED`/`SNAPSHOT_FAILED`/`INTERNAL_ACTION_ERROR` bodies, echoed via `X-Agent-*` headers\n  - structured `context` on rollback `partial_failure` — ADDITIVE, not replacing: keep `RollbackResult.errors: list[str]` for wire compatibility AND add `failed_steps[]{action_name, idempotency_key, error_code, message}` + `completed_steps[]`\n  - JSON-RPC `-32602` error `data` names the offending param\n  - redaction coverage extension: `redact_sensitive_data` applies to dry-run previews, `pre_state_snapshot`/`post_state_snapshot` rendering (console + plane diff), and `RollbackResult.errors` strings\n  - `/mcp/diagnostics` unseen-org disambiguation: `known_org: bool` / `first_seen_at` (or explicit `empty` marker)\n  - Files: `src/agent_native_sdk/sdk.py`, `src/agent_native_sdk/models.py` (schema), `src/agent_native_sdk/store.py`, `typescript/src/index.ts` + `types.ts` (parity), `tests/`\n  - Verify: every error-code path returns `fix`+`retryable`+`side_effects`; timeout-after-partial-mutation emits `unknown` not `none`; 500 bodies carry `trace_id`; `partial_failure` enumerates failed/completed steps while `errors` still parses; parity assert both runtimes\n- [ ] **T0.6 (P1, human: ~1d / CC: ~30min)** — docs — getting-started + surface expectation fixes (autoplan DX review 2026-11-30):\n  - committed README quickstart (promoted delight #5): `pip install` → `AgentNativeSDK()` → `sdk.mount(app)` → `@agent_action` → curl `X-Dry-Run: true` → live call → `POST /mcp/transactions/{tx}/rollback`; covers Postgres/Redis stores + JWT federation\n  - runnable copy-paste examples: dry-run→live→rollback loop, JWKS config, delegated claims (EXP-B), export verify (EXP-E/F)\n  - config-unit convergence: accept duration strings/`timedelta` on both runtimes (`dry_run_ttl_seconds=900.0` vs `dryRunTtlMs=900_000` copy-paste footgun); or standardize one unit + deprecation shim\n  - TS surface expectation: top-of-README + package description state `agent-native-sdk` TS is a client/registry (`AgentNativeTSRegistry`), not the governed gateway; transport tracked on roadmap\n  - Node floor: document Node 22 `--experimental-strip-types` in README + `package.json` `engines`; compiled-dist fallback tracked\n  - docs primary surface: pick one `import_openapi_routes` entry point (method vs module function) as documented primary\n  - Files: `README.md`, `docs/`, `typescript/package.json`, examples dir\n  - Verify: fresh reader runs the enumerated quickstart end-to-end; both runtimes accept duration strings; README states TS scope + Node floor\n- [ ] **T0.7 (P1, human: ~1d / CC: ~30min)** — contract — reversibility wire models (accepted CEO contract, no implementation owner until now): `ActionSpec` gains `reversibility: reversible|compensatable|irreversible`, `rollback_confidence: 0.0–1.0`, `external_side_effect: bool`. Unsafe/unknown actions default to `irreversible` or `compensatable`, NEVER `reversible`. Update decorator, OpenAPI emission, dry-run previews, manifests, diagnostics, console rows, plane surfaces, and TS types in parity. ADDITIVE + schema-versioned: existing boolean reversibility fields retained or a versioned migration — no silent client break.\n  - Surfaced by: autoplan eng review 2026-11-30 — accepted contract with zero task ownership\n  - Files: `src/agent_native_sdk/models.py`, `sdk.py`, `openapi.py`, `console.py`, `typescript/src/types.ts` + `index.ts`, `tests/`\n  - Verify: defaulted-unsafe action renders `irreversible`; previews/manifests/diagnostics show class + confidence; TS parity assert; old clients still parse responses\n- [ ] **T0.8 (P1, human: ~0.5d / CC: ~15min)** — security — replay-header allowlist: stored replay currently copies every response header except a small blocklist, replaying `Set-Cookie` (session confusion), `Date`/`ETag`/`Expires` (stale validators), request IDs and hop-by-hop headers. Switch to an ALLOWLIST: deterministic content headers (`Content-Type`, `Content-Language`, `Content-Encoding`) + explicitly safe `X-*`; never replay `Set-Cookie`, `Authorization`, `WWW-Authenticate`, `Proxy-*`, `Connection`, `Keep-Alive`, `TE`, `Trailer`, `Transfer-Encoding`, `Upgrade`, `Date`, request IDs, `Retry-After`.\n  - Surfaced by: autoplan eng review 2026-11-30 — header replay session-confusion\n  - Files: `src/agent_native_sdk/sdk.py` (`_FILTERED_RESP_HEADERS` → allowlist), TS mirror, `tests/`\n  - Verify: replayed response contains no `Set-Cookie`/volatile headers; content headers preserved; both runtimes\n- [ ] **T1 (P1, human: ~0.5d / CC: ~10min)** — tests — D22 pinned contract, RESIDUAL (suite landed): `tests/test_route_mount_map.py` (14 routes + middleware order + envelope golden) and `tests/test_jwt_vectors.py` (HS256, kid rotation, custom_signature_verifier, expiry/aud) already exist — confirm they still pin the contract and extend for any D22 rows not yet covered. Must be green BEFORE T9 extraction and T0.5 wire changes.\n  - Surfaced by: Section 3 — regression contract (D22); residual gap check\n  - Files: `tests/test_route_mount_map.py`, `tests/test_jwt_vectors.py`\n  - Verify: green before AND after T9 refactor + T0.5 wire changes\n- [ ] **T9 (P2, human: ~2d / CC: ~45min)** — remediation — routes/ package extraction (keep `_run_tx`/`_register_decorated_route` private); THREAT_MODEL rewrite + ADR-006; TODOS.md rewrite (incl. autoplan-2026-11-30 deferrals: MCP 2026-07-28 compat manifest w/ adoption-side negotiation risk, JWKS hardening extras, delight items; carryover delights 2–6 opt-in stays pending, owner Justin Mafie); DESIGN.md. **Sequenced FIRST among feature work per autoplan eng review: extraction precedes all new route/surface additions (T0.5 wire fields excepted — those land inside existing routes before extraction), not after T2–T8.**\n  - Surfaced by: Section 1 — monolith + importable-internals flag\n  - Files: `src/agent_native_sdk/routes/`, `sdk.py`, `docs/`, `DESIGN.md`\n  - Verify: T1 mount-map golden stays green through extraction\n- [ ] **T2 (P1, human: ~0.5d / CC: ~10min)** — jwt — EXP-C RESIDUAL: JWKS fetcher + `[crypto]` RS256/ES256 already shipped (`jwks.py`, `jwt.ts:448-580`, `jwt_auth.py:81-173`, `pyproject.toml:37-40`). Residual: confirm fail-closed unknown-kid + zero request-path fetch invariants hold under the T0 transport changes; cover remaining vector gaps.\n  - Surfaced by: autoplan eng review — already-shipped ledger correction\n  - Files: `src/agent_native_sdk/jwt_auth.py`, `typescript/src/jwt.ts`\n  - Verify: kid-miss → 401 never fetch; poisoned doc never replaces cache\n- [ ] **T5 (P2, human: ~1d / CC: ~30min)** — test-infra — environment lanes, RESEQUENCED before store-schema changes (autoplan eng): (a) no-extra lane — package imports cleanly without `cryptography`; `RemoteJWKSFetcher`/`public_keys_by_kid` raise the documented install hint; `test_jwks_fetcher.py` uses `importorskip` or moves under a named crypto extra (currently imports unconditionally and fails collection in a no-extra env); (b) crypto lane vectors; (c) live PG/Redis contract lane — runs BEFORE T3/T4 mutate `distributed_stores.py`, not after.\n  - Surfaced by: autoplan eng review M11 + outside-review L15 resequencing\n  - Files: `tests/env/`, `tests/test_jwks_fetcher.py`, `pyproject.toml` (dev extra), CI lane\n  - Verify: no-extra env collects+imports clean; contract suite green against live PG/Redis before T3/T4 land\n- [ ] **T3 (P1, human: ~2d / CC: ~45min)** — identity — EXP-B delegation claims + actor migration: `sub`+`act` fields on StoredIdempotencyRecord across all 5 impls; claims plumbing (authenticate_request_org → _resolve_bound_org → _ActionContext → commit_execution); `delegation_policy(claims, action_spec)->bool` post-dispatch, deny-closed. Cross-process rollback hardening (autoplan eng CRITICAL 4): durable `ROLLBACK_IN_FLIGHT`/claim state or atomic per-record claim BEFORE invoking `rollback_fn` (in-process asyncio locks don't span pods); fencing token through claim→callback→mark with lease TTL + stale recovery; recheck claim immediately before each irreversible callback and final mark. Execution lease RESOLVED (gate ED-1a, 2026-11-30): require `action_timeout_seconds < in_flight_ttl_seconds` + lease renewal — the strong no-duplicate guarantee stands; actions exceeding the budget must raise their TTL or split.\n  - Surfaced by: Outside review #2 findings 4,10 + autoplan eng cross-process race\n  - Files: `src/agent_native_sdk/store.py`, `distributed_stores.py`, `security.py`, `sdk.py`, `jwt_auth.py`, TS mirrors\n  - Verify: grant → allowed + actor recorded; no grant → 403; callback raise → deny-closed; two-store-clients-same-backend race test: no double `rollback_fn` invocation\n- [ ] **T4 (P2, human: ~1.5d / CC: ~40min)** — store — `record_seq` + `iter_records_range` (expanded by autoplan eng CRITICAL 3): add `record_seq: int` to Python `StoredIdempotencyRecord` (+ `_RECORD_SELECT_SQL`) and TS `StoredRecord`; Protocol `iter_records_range(org_id, seq_lo, seq_hi) -> {records, next_since_seq, gaps}` across 4 Python impls + TS; parametrized contract suite; `(org_id, seq)` index on PG; Redis TTL-gap semantics (expired seq → explicit skipped-gap marker, not silent); TS in-memory generated sequence; document global-vs-per-org sequence semantics AND whether keyless mutations create records/events (governance-capture completeness).\n  - Surfaced by: Outside review M5 + autoplan eng — pull watermark unimplementable without record_seq\n  - Files: `src/agent_native_sdk/store.py`, `distributed_stores.py`, `typescript/src/index.ts` + `types.ts`, `tests/stores/test_contract.py`\n  - Verify: parametrized suite green all impls; boundary/empty/TTL-gap cases; `next_since_seq` correct across gaps\n- [ ] **T6 (P2, human: ~1d / CC: ~25min)** — async — EXP-D executor-wrapped stores (D23) + cancellation semantics (autoplan eng H10): AsyncIdempotencyStore via run_in_executor on bounded ThreadPoolExecutor (~8 workers) + middleware await seam; extras `[asyncio]`. Cancellation contract: cancel before dispatch → never enqueued; cancel after dispatch → shield to completion and return committed outcome, or explicit fenced abort that cannot race the worker — NEVER a compensating abort while the worker may still mutate; bounded queue/backpressure + dedicated executor lifecycle.\n  - Surfaced by: D23 + autoplan eng cancellation-ambiguity\n  - Files: `src/agent_native_sdk/async_stores.py` (new), `sdk.py`, `pyproject.toml`\n  - Verify: cancel-before-start / cancel-during-commit / executor saturation / shutdown tests; post-cancel state defined and asserted\n- [ ] **T7 (P2, human: ~1.5d / CC: ~35min)** — governance — EXP-E versioned manifests + audit export; manifest store = same backend family as records; export auth = org-scoped key + range bound; unsigned + SHA-256 checksums (D11)\n  - Surfaced by: Outside review #2 finding 10 — phantom admin tier dropped\n  - Files: `src/agent_native_sdk/manifest.py` (new), `sdk.py`\n  - Verify: build + checksum verify; corrupt manifest rejected; export honors range bound\n- [ ] **T8 (P2, human: ~2d / CC: ~45min)** — egress — SQLite WAL sidecar + OUTBOX CONTRACT (rewritten by autoplan eng CRITICAL 2): `sdk_egress_queue.db` write-ahead queue. Envelope: durable `record_id`/`event_uuid` generated independently of `idempotency_key` (nullable — never a phantom-key collision), `schema_version`, `cluster_instance_id` (immutable instance identity, NOT the display `cluster_id`), `org_id`, backend-issued `record_seq`, `occurred_at`. State machine `PENDING -> COMMIT_CONFIRMED -> FLUSHED` with commit marker/tombstone event; plane reconciles by quarantining PENDING events until marker or bounded timeout — never infers absence. Failure isolation: sidecar append failure is best-effort degradation — record commit proceeds, emit `egress_append_lost`/`gap_marker`, recover on restart; egress can never fail or block gateway handling (no request-path SPOF). Multi-worker: atomic `claim_batch(worker_id, fencing_token)` for flusher ownership + restart recovery. gap_marker + stop-new on full.\n  - Surfaced by: autoplan eng 2026-11-30 — phantom-event + SPOF + multi-worker gaps in trilemma resolution\n  - Files: `src/agent_native_sdk/egress.py` (new), `store.py`, TS mirror\n  - Verify: crash matrix — append-ok/record-fails, record-commits/flush-fails, duplicate flush, sidecar unavailable, multi-worker claim race, restart recovery; no silent loss, no phantom billed event\n- [ ] **T10 (P3, human: ~1d / CC: ~25min)** — packaging — EXP-F partner docs + release checklist + asserts: required-symbol presence + src-vs-shim `__all__` parity (replaces impossible metadata-derived count; python/ shim)\n  - Surfaced by: Outside review #2 finding 9\n  - Files: `tests/test_smoke.py` (asserts), `python/agent_native_sdk/__init__.py`, `docs/`\n  - Verify: 2 stale asserts replaced; parity check fails build on divergence\n- [ ] **T10.5 (P2, human: ~1d / CC: ~25min)** — eval — EXP-F EvalReportCard implementation (accepted scope, unowned until autoplan eng): quantized eval output honoring the report-card credibility contract (partner-supplied + blind workflows, irreversibility + partial-recovery cases, external-API runs, confidence intervals, published methodology); artifact format per T11a spec (self-contained HTML recommended); `INCOMPLETE` emission on crash.\n  - Surfaced by: autoplan eng review 2026-11-30 — EXP-F had docs/checklist tasks but no report-card build task\n  - Files: `src/agent_native_sdk/eval_report.py` (new), `tests/`\n  - Verify: report card emits quantized scores + CIs; INCOMPLETE on mid-run failure; artifact matches T11a format spec\n- [ ] **T11 (P3, human: ~8–12wk / CC: ~1.5–2.5wk)** — platform — EXP-A control plane at `control-plane/` (D21): separate ingestion API service (D20) + Next.js UI (D17) + Postgres + Stripe dual-track (D16) + pull endpoint `GET /v1/records?org_id&since_seq&limit` (requires T4 `record_seq`/`next_since_seq`) + self-host container/Helm (D13) + compliance terms (M10). **D38 split: T11a = control-plane-ui-spec.md rewrite + DESIGN.md + authn contract (gates T11b); T11b = plane build per amended spec, DECOMPOSED (autoplan eng M12) into T11b.1 service skeleton + versioned OpenAPI · T11b.2 Postgres schema/migrations · T11b.3 operator authn/RBAC/session lifecycle · T11b.4 ingestion auth/replay/dedupe · T11b.5 pull ingest-read + control-actuate · T11b.6 billing/license paths · T11b.7 Next.js UI per T11a · T11b.8 Helm/container/self-host smoke. Autoplan 2026-11-30: T11a must additionally include (a) competitive matrix, (b) security/operations spec — data inventory+classification, controller/processor roles, retention/deletion/residency, key mgmt+tenant boundaries, incident/disclosure, backup/restore+tenant deletion, SLO/on-call/abuse, plane schema+migration lifecycle, billing reconciliation — PLUS pull-credential boundary spec (eng H9): hashed-at-rest or KMS-encrypted `control-actuate` credential storage, rotate-on-leave + customer-visible scope, default-off + per-action allowlist + complete audit events + customer kill switch, and redacted-minimal pull envelope by default with raw snapshots behind a separate explicitly-authorized scope, and (c) egress envelope `schema_version` + forward/backward compat + deprecation/migration policy. T11b demand-gate RESOLVED (gate TD-2a, 2026-11-30): T11b build requires a demand signal — design partners / paid LOI / narrower MVP slice — before starting; T11a spec proceeds unconditionally. Revenue wedge RESOLVED (gate TD-3a): self-host flat license is the primary billing track (ships with Helm/container); hosted metered is secondary pending demand.**\n  - Surfaced by: EXP-A + D20/D21 + pull-contract amendment + autoplan eng decomposition\n  - Files: `control-plane/`, `docs/designs/control-plane-ui-spec.md` (rewrite)\n  - Verify: ingest authn + replay reject + schema-version; Stripe webhook raw-body/300s/dedupe; pull watermark resumes across `record_seq` gaps; wrong-scope/cross-org pull rejected\n"}]} -->

---

### Phase 4 — Final Approval Gate — autoplan 2026-11-30

**Reply:** `rec` — all recommendations taken, plan changes applied (gate_rev=1, decisions at `.gstack/tmp/autoplan/decisions.jsonl`).

**Resolutions committed into the plan:**
- TD-1a: moat repositioning — own the open reversibility/idempotency contract + SDK; integrate with gateways rather than compete head-on (recorded in CEO record)
- TD-2a: T11b demand-gated — design partners / paid LOI / narrower MVP slice required before build (committed in T11)
- TD-3a: self-host flat license is the primary billing track; hosted metered secondary pending demand (committed in T11)
- DD-1a: pull is the visually-defaulted topology + capability-asymmetry copy (committed in T11a deliverables)
- DD-2a: billing-select late in ceremony — value-first (committed in T11a deliverables)
- DD-3a: seeded demo-cluster option offered in empty-fleet, clearly labeled (committed in T11a deliverables)
- DD-4a: customer-visible reconciliation under-count line items (committed in T11a deliverables)
- Ceremony-as-empty-state provisional default committed (T11a deliverables)
- DX-1a: ≤10-min TTHW target, measured + published in README (committed in T0.6)
- DX-2a: error-contract loop is the magical-moment vehicle (committed in T0.6)
- DX-3a: TRIAGE mode — T0.5/T0.6 gate tasks only (committed in T0.6)
- ED-1a: execution lease enforced — `action_timeout_seconds < in_flight_ttl_seconds` + renewal (committed in T3)
- p1b: plan approved with the recommended changes (this commit)

**Final task graph:** T-1 (baseline gate) → T0 (JWKS transport) → T0.5 (error contract) → T0.6 (quickstart/docs) → T0.7 (reversibility wire) → T0.8 (replay allowlist) → T1 residual (D22 verify) → T9 (routes/ extraction) → T5 (env lanes) → T2 residual (EXP-C confirm) → T3 (delegation + rollback fencing) → T4 (record_seq) → T6 (async stores) → T7 (manifests/export) → T8 (egress outbox) → T10 (packaging asserts) → T10.5 (EvalReportCard) → T11a/T11a.2/T11a.3 (spec gates) → T11b.1–8 (plane build, demand-gated).

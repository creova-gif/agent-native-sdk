# Phase 2 Design Specification: AgentNativeSDK Hosted Control Plane UI

- **Status:** Specification Complete (`v0.2.0` ships the zero-build single-host `GET /mcp/console` inspector per [ADR-003](../adr/003-zero-build-governance-console-and-zero-trust-tenant-auth.md); Multi-Cluster Hosted Next.js 15 Web App Scheduled for Phase 2 in [TODOS.md](../../TODOS.md))
- **Owner:** Justin Mafie
- **Commercial Tier:** Open-Core MIT SDK (includes single-host `/mcp/console`) + Hosted Multi-Cluster Agent Analytics, Diff Approval & RBAC Control Plane (`$149-$499/mo`)
- **Backend Surface:** `GET /mcp/console`, `GET /mcp/records`, `GET /mcp/approvals`, `GET /mcp/diagnostics`, `GET /mcp/tools.json`, `GET /llms.txt`, `POST /mcp/rpc`, `POST /mcp/rollback/{idempotency_key}`, and `POST /mcp/transactions/{transaction_id}/rollback`

## 1. Purpose & Operator Goals

While `AgentNativeSDK` runs headlessly inside a host FastAPI or TypeScript application, enterprise SaaS operators and security teams need an inspection and intervention console to:

1. Review `X-Dry-Run: true` `state_diff` previews and approve high-risk destructive mutations (`DELETE`, bulk stage changes, billing writes).
2. Visualize multi-step `X-Agent-Transaction-Id` execution timelines per tenant (`X-Org-Id`) and trigger LIFO compensating rollbacks when an agent workflow misbehaves or halts at `partial_failure`.
3. Measure `4xx -> 2xx` self-healing recovery rates, token savings, and retry reductions across action endpoints.
4. Issue tenant-scoped API keys, enforce role-based access control (RBAC), and lock global rollback policies (`enable_global_rollback=False`).

## 2. 8-Company AI-Native Benchmark & Production Stack Matrix

### 2.1 Reference Product Distillation

We audited eight production AI-native engineering and agent platforms to ground visual density, latency budgets, and interaction patterns:

| Reference Company | Key Surface Audited | Distilled UX & Systems Pattern Adopted |
| :--- | :--- | :--- |
| **`linear.app`** | Issue triage & command bar | Sub-50ms keyboard-first navigation (`Cmd+K`, `J`/`K`), high-density single-line rows, zero modal clutter. |
| **`conductor.build`** | Parallel workspace orchestrator | Multi-lane status badges (`IN_FLIGHT`, `COMMITTED`, `ROLLED_BACK`) and explicit diff-before-merge gating. |
| **`capy.ai`** | Autonomous software agent console | Step-by-step action timeline pairing raw tool arguments with live side-effect badges. |
| **`factory.com`** | Enterprise Droid governance | Strict tenant boundary selector (`org_id`) pinned in top chrome + RBAC audit trail per mutation. |
| **`cognition.com`** | Enterprise reliability & security | Explicit blast-radius indicators (`destructiveHint`, `reversible`) and deterministic state-restore receipts. |
| **`devin.ai`** | Interactive session replay | Split-pane state inspector comparing `pre_state_snapshot` (`BEFORE`) against proposed payload (`AFTER`). |
| **`langchain.com`** | LangSmith trace & latency waterfall | W3C `traceparent` / `trace_id` correlation waterfall with `4xx -> 2xx` self-healed span linking. |
| **`paper.design`** | Crisp dark-canvas inspector | High-contrast slate canvas (`#0F172A`), hairline `#334155` borders, and tabular monospace metrics. |

### 2.2 Selected Control Plane Stack Matrix

| Layer | Choice | Rationale |
| :--- | :--- | :--- |
| **Framework & Bundler** | **Next.js 15 (App Router) + React 19 + Turbopack** | Server Components for initial `/mcp/tools.json` and diagnostics hydration; React 19 actions for rollback mutations; Turbopack for sub-second local HMR. |
| **Styling & Primitives** | **Tailwind CSS v4 + `shadcn/ui` (Radix UI) + `lucide-react`** | Accessible keyboard focus traps, dialog confirmations for destructive rollbacks, and zero-runtime CSS token variables. |
| **Analytics & Errors** | **PostHog + Sentry** | PostHog tracks operator funnel events (dry-run approvals, `Cmd+Z` rollbacks); Sentry captures client/RSC boundary errors with `trace_id` tags. |
| **Edge & Delivery** | **Vercel Edge + Cloudflare HTTP/3 CDN** | TLS 1.3 / QUIC termination, tenant-scoped edge auth middleware, and low-latency streaming of JSON-RPC logs. |

## 3. Design Tokens & Typography

### 3.1 Color Tokens (Dark-First Slate Palette)

| Token | Hex | Usage |
| :--- | :--- | :--- |
| `--bg-canvas` | `#0F172A` | Primary application viewport background (Slate 900). |
| `--bg-panel` | `#1E293B` | Cards, split-diff panes, command palette, and sidebar surface (Slate 800). |
| `--border-subtle` | `#334155` | Hairline 1px panel dividers and table row borders (Slate 700). |
| `--fg-primary` | `#F8FAFC` | Primary headings, action names, and active values (Slate 50). |
| `--fg-muted` | `#94A3B8` | Secondary timestamps, SHA-256 prefixes, and inactive labels (Slate 400). |
| `--accent-sky` | `#38BDF8` | `X-Dry-Run` badges, `IN_FLIGHT` leases, and MCP JSON-RPC indicators. |
| `--accent-emerald` | `#10B981` | `COMMITTED` status, `4xx -> 2xx` self-healed recoveries, and `100%` state restore badges. |
| `--accent-amber` | `#F59E0B` | `428 DRY_RUN_REQUIRED`, `409` conflicts, and expiring dry-run TTL countdowns (`< 120s`). |
| `--accent-rose` | `#F43F5E` | `destructive=True` warnings, `500 partial_failure` rollback alerts, and revoked API keys. |

### 3.2 Typography Scale

- **UI Prose & Controls:** `IBM Plex Sans` (`400`, `500`, `600`), `13px` base table density (`line-height: 1.45`).
- **Code, Payloads, Keys & Metrics:** `JetBrains Mono` (`400`, `600`) with `font-variant-numeric: tabular-nums` for all JSON diffs, `Idempotency-Key` strings, `lease_token` UUIDs, W3C `trace_id`s, and millisecond latencies.

## 4. Core View Wireframes (4 Views)

### 4.1 View 1: Dry-Run Diff Inspector (`/orgs/[orgId]/dry-runs`)

Displays pending single-use `agent_dry_run_approvals` (`TTL=900s`) alongside `pre_state_snapshot` vs proposed mutation diffs and declared side effects.

```text
+------------------------------------------------------------------------------------------------------+
| [AgentNativeSDK]  Org: org_acme [v]    [Cmd+K Search Actions / Keys / Trace]    [MCP: 2025-03-26 OK] |
+-----------------------+------------------------------------------------------------------------------+
| > 1. Dry-Run Diff     | ACTION: archive_contact (DELETE /crm/contacts/c_102)   [DESTRUCTIVE] [TTL 812s]
|   2. LIFO Timeline    | Fingerprint: sha256:9f84c2...d10a   Reversible: YES (rollback_fn registered)  |
|   3. Error Telemetry  +--------------------------------------+---------------------------------------+
|   4. Org RBAC & Keys  | BEFORE (pre_state_snapshot)          | PROPOSED DIFF & SIDE EFFECTS          |
| --------------------- | {                                    | {                                     |
| PENDING PREVIEWS (2)  |   "contact_id": "c_102",             |   "contact_id": "c_102",              |
| * archive_contact     |   "status": "active",                | - "status": "active",                 |
|   advance_deal_stage  |   "open_deals": ["deal_7", "deal_9"] | + "status": "archived",               |
|                       | }                                    | + "reassign_open_deals_to": "c_101"   |
| MANIFEST ENDPOINTS    |                                      | }                                     |
| - GET /llms.txt       | Side Effects: [archives_contact, reassigns_deals]                            |
| - POST /mcp/rpc       | [ Approve Live Execution (Enter) ]   [ Copy cURL w/ Idempotency-Key (C) ]    |
+-----------------------+------------------------------------------------------------------------------+
```

### 4.2 View 2: Tenant LIFO Transaction Timeline (`/orgs/[orgId]/transactions/[txId]`)

Visualizes every action bound to `X-Agent-Transaction-Id` in reverse sequence (`seq DESC`) order, exposing `lease_token` fencing and prefix-safe recovery if a rollback step raises an error.

```text
+------------------------------------------------------------------------------------------------------+
| [AgentNativeSDK]  Org: org_acme [v]    Transaction: tx_crm_batch_42           [Status: COMMITTED (3)]|
+-----------------------+------------------------------------------------------------------------------+
|   1. Dry-Run Diff     | LIFO EXECUTION & COMPENSATION ORDER (Reverse seq: 104 -> 103 -> 101)         |
| > 2. LIFO Timeline    |                                                                              |
|   3. Error Telemetry  | [seq:104] [COMMITTED 200] advance_deal_stage     Key: idem_03   Latency: 1.4ms|
|   4. Org RBAC & Keys  |    |-- lease_token: 6d2a...91f0 (fenced) | X-Dry-Run-Executed: false          |
| --------------------- |    +--Undo target: stage "closed_won" -> "proposal"                          |
| ACTIVE TRANSACTIONS   |           |                                                                  |
| * tx_crm_batch_42 (3) |           v (LIFO step 1)                                                    |
|   tx_onboard_19   (2) | [seq:103] [COMMITTED 200] create_deal            Key: idem_02   Latency: 1.6ms|
|   tx_cleanup_04  [RB] |    +--Undo target: DELETE deal_88                                            |
|                       |           |                                                                  |
| LEASE MONITOR         |           v (LIFO step 2)                                                    |
| IN_FLIGHT: 0 active   | [seq:101] [COMMITTED 200] create_contact         Key: idem_01   Latency: 1.2ms|
| Lease TTL: 60.0s      |    +--Undo target: DELETE contact c_501                                      |
|                       +------------------------------------------------------------------------------+
|                       | [ Execute Tenant LIFO Rollback (Cmd+Z) ]   (Scopes strictly to org_acme)     |
+-----------------------+------------------------------------------------------------------------------+
```

### 4.3 View 3: Self-Healing Error Telemetry (`/orgs/[orgId]/telemetry`)

Streams `GET /mcp/diagnostics` counters and structured W3C `traceparent` JSON events showing how agents self-correct `400`/`409`/`422` `AgentErrorResponse` payloads into `2xx` commits.

```text
+------------------------------------------------------------------------------------------------------+
| [AgentNativeSDK]  Org: org_acme [v]    Window: Last 24h                        [Trace Filter (/): _] |
+-----------------------+------------------------------------------------------------------------------+
|   1. Dry-Run Diff     | +-----------------+ +-----------------+ +-----------------+ +---------------+ |
|   2. LIFO Timeline    | | Total Requests  | | Self-Healed 4xx | | Dry-Run Previews| | Idem Replays  | |
| > 3. Error Telemetry  | |     14,820      | |  312 (98.4% OK) | |      4,105      | |     628       | |
|   4. Org RBAC & Keys  | +-----------------+ +-----------------+ +-----------------+ +---------------+ |
| --------------------- +------------------------------------------------------------------------------+
| BENCHMARK DELTA       | SELF-HEALING TRACE CORRELATION STREAM (traceparent -> org_id + tx_id)        |
| Tokens:  -62.29%      |                                                                              |
| Retries: -87.88%      | 13:24:08.112  trace=4bf92f35  tx=tx_09  archive_contact                      |
| Restore: 100.0%       |   [409 ACTIVE_DEALS_EXIST] -> Hint: set reassign_open_deals_to ("c_101")     |
|                       | 13:24:08.115  trace=4bf92f35  tx=tx_09  archive_contact                      |
| FIFO TELEMETRY BOUNDS |   [200 OK] -> SELF-HEALED in 1 retry (+1 self_healed_count, 1.8ms)           |
| max_orgs:        1000 |                                                                              |
| max_pending:     4096 | 13:21:44.009  trace=8a10bc22  tx=tx_08  advance_deal_stage                   |
|                       |   [422 SCHEMA_VALIDATION_FAILED] -> [200 OK] via retry_example (1.3ms)       |
+-----------------------+------------------------------------------------------------------------------+
```

### 4.4 View 4: Org RBAC & API Keys (`/orgs/[orgId]/settings/security`)

Governs tenant API credentials, role permissions, and high-blast-radius safety locks (`enable_global_rollback`).

```text
+------------------------------------------------------------------------------------------------------+
| [AgentNativeSDK]  Org: org_acme [v]    Security, RBAC & Tenant Governance                            |
+-----------------------+------------------------------------------------------------------------------+
|   1. Dry-Run Diff     | ROLE-BASED ACCESS MATRIX                                                     |
|   2. LIFO Timeline    | Role          | Discovery/Diag | Dry-Run/Live RPC | Tx Rollback | Org Admin  |
|   3. Error Telemetry  | --------------+----------------+------------------+-------------+----------- |
| > 4. Org RBAC & Keys  | Owner         | ALLOW          | ALLOW            | ALLOW       | ALLOW      |
| --------------------- | Operator      | ALLOW          | ALLOW            | ALLOW       | DENY       |
| TENANT BOUNDARY       | AgentRuntime  | ALLOW          | ALLOW (Scoped)   | OWN TX ONLY | DENY       |
| Header: X-Org-Id      | Auditor       | ALLOW          | DENY             | DENY        | DENY       |
| Blank -> "default"    +------------------------------------------------------------------------------+
|                       | SCOPED API KEYS (Bound to X-Org-Id: org_acme)          [ + Mint Key (Cmd+N) ]|
| SAFETY POLICY LOCKS   | ansdk_live_acme_91a...  Role: AgentRuntime   Last used: 2s ago    [Revoke]   |
| [x] Block rolled-back | ansdk_ops_acme_44c...   Role: Operator       Last used: 14m ago   [Revoke]   |
|     key reuse (409)   +------------------------------------------------------------------------------+
| [ ] Global Rollback   | GLOBAL ROLLBACK LOCK: DISABLED (POST /mcp/rollback-all -> 403)               |
|     (Locked: 403)     | Reason: Enforces transaction-scoped undo per docs/THREAT_MODEL.md.           |
+-----------------------+------------------------------------------------------------------------------+
```

## 5. Keyboard Shortcuts

| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Cmd+K` / `Ctrl+K` | Global | Open command palette to jump to any `action_name`, `X-Org-Id`, `Idempotency-Key`, or `trace_id`. |
| `Enter` | Dry-Run Inspector | Approve selected dry-run preview and dispatch live execution with generated `Idempotency-Key`. |
| `Cmd+Z` / `Ctrl+Z` | LIFO Timeline | Open confirmation modal for `POST /mcp/transactions/{tx_id}/rollback` (requires explicit `Enter` confirm). |
| `J` / `K` | Lists & Timelines | Move selection down / up across preview rows, transaction steps, or telemetry events. |
| `D` | Dry-Run Inspector | Toggle between unified JSON diff view and side-by-side `pre_state_snapshot` raw view. |
| `/` | Error Telemetry | Focus the `trace_id` / `error_code` / `action_name` filter input. |
| `Esc` | Global | Close active modal, command palette, or side drawer without mutating state. |

## 6. Backend API Data Contracts

The Control Plane consumes the exact v0.2.0 endpoints mounted by `AgentNativeSDK.mount(app)`. All requests supply `X-Org-Id: <tenant_id>`.

### 6.1 Tenant Diagnostics (`GET /mcp/diagnostics`)

- **Request:** `GET /mcp/diagnostics` with header `X-Org-Id: org_acme` (read-only lookup; querying an unseen `org_id` returns zeroed counters without evicting active entries from the `max_orgs=1000` FIFO map).
- **Response (`200 OK`, `MCPDiagnosticsResponse`):**

```json
{
  "org_id": "org_acme",
  "total_requests": 14820,
  "dry_runs": 4105,
  "idempotent_replays": 628,
  "validation_errors": 317,
  "self_healed_count": 312,
  "rollbacks": 18
}
```

### 6.2 Tool & Governance Manifest (`GET /mcp/tools.json`)

- **Deployment Note:** `v0.2.0` ships the embedded zero-build single-host governance UI directly at `GET /mcp/console` (backed by `GET /mcp/records`, `GET /mcp/approvals`, and `GET /mcp/diagnostics`), while Phase 2 builds the hosted multi-cluster Next.js 15 control plane against these identical Pydantic wire models (`src/agent_native_sdk/models.py`).
- **Request:** `GET /mcp/tools.json` with optional `X-Org-Id: org_acme`
- **Response (`200 OK`, `MCPToolsManifest`):**

```json
{
  "schema_version": "2025-03-26",
  "app_name": "AcmeCRM",
  "app_version": "0.2.0",
  "base_url": "https://api.acmecrm.io",
  "llms_txt_url": "/llms.txt",
  "rollback_endpoint": "/mcp/rollback/{idempotency_key}",
  "transaction_rollback_endpoint": "/mcp/transactions/{transaction_id}/rollback",
  "rpc_endpoint": "/mcp/rpc",
  "diagnostics_endpoint": "/mcp/diagnostics",
  "console_endpoint": "/mcp/console",
  "global_rollback_endpoint": null,
  "tools": [
    {
      "name": "archive_contact",
      "description": "Archive a CRM contact after dry-run preview.",
      "method": "DELETE",
      "path": "/crm/contacts/{contact_id}",
      "inputSchema": {
        "type": "object",
        "properties": {
          "contact_id": { "type": "string" },
          "reassign_open_deals_to": { "type": "string" }
        },
        "required": ["contact_id"]
      },
      "outputSchema": null,
      "annotations": {
        "readOnlyHint": false,
        "destructiveHint": true,
        "idempotentHint": true,
        "openWorldHint": false,
        "supportsDryRun": true,
        "supportsRollback": true
      },
      "requiredHeaders": [
        "X-Dry-Run (required prior to live mutation)"
      ],
      "optionalHeaders": [
        "Idempotency-Key",
        "X-Org-Id",
        "X-Dry-Run",
        "X-Agent-Transaction-Id"
      ],
      "examplePayload": {
        "contact_id": "c_102",
        "reassign_open_deals_to": "c_101"
      }
    }
  ]
}
```

### 6.3 Tenant Transaction Rollback (`POST /mcp/transactions/{transaction_id}/rollback`)

- **Request:** `POST /mcp/transactions/tx_crm_batch_42/rollback` with header `X-Org-Id: org_acme`
- **Success Response (`200 OK`, `RollbackResult`):**

```json
{
  "status": "rolled_back",
  "idempotency_key": null,
  "transaction_id": "tx_crm_batch_42",
  "rolled_back_actions": [
    "advance_deal_stage",
    "create_deal",
    "create_contact"
  ],
  "restored_snapshots": [
    { "deal_id": "deal_88", "restored_stage": "proposal" },
    { "deleted_deal": "deal_88" },
    { "deleted_contact": "c_501" }
  ],
  "errors": []
}
```

- **Partial Failure Response (`500 Internal Server Error`, `RollbackResult`):** Returned when step `k` raises an error after steps `1..k-1` have already been committed as `rolled_back = 1`. The UI highlights failed step `k` in `--accent-rose` (`#F43F5E`) and offers a safe retry button that re-runs only remaining `COMMITTED` steps `k..N`:

```json
{
  "status": "partial_failure",
  "idempotency_key": null,
  "transaction_id": "tx_crm_batch_42",
  "rolled_back_actions": [
    "advance_deal_stage",
    "create_deal"
  ],
  "restored_snapshots": [
    { "deal_id": "deal_88", "restored_stage": "proposal" },
    { "deleted_deal": "deal_88" }
  ],
  "errors": [
    "create_contact: downstream foreign key lock timeout"
  ]
}
```

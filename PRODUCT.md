# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Two first-class audiences, confirmed equal weight:
- **Org owners/operators** — operators at customer orgs that adopted the SDK. They manage agent-action grants, review actuate executions, watch billing/reconciliation, alerts, approvals, and org governance.
- **Platform admins** — the hosted control-plane operator running orgs, licenses, onboarding, ingest, and retention across customers.

## Product Purpose
AgentNativeSDK turns existing FastAPI and TypeScript apps into multi-tenant, agent-safe interfaces (`/llms.txt`, `/mcp/tools.json`, JSON-RPC `POST /mcp/rpc`, dry-run previews, idempotency, compensating rollbacks, per-tenant rate limits). The control plane is the hosted governance, billing, and actuation layer; the embedded console is its zero-build operator UI. Success means enterprises present a reliable, governed surface to autonomous AI agents instead of failing them on raw REST.

## Positioning
Zero-added-dependency self-host SDK plus an open reversibility wire contract, against hosted gateways. The durable mechanism is the compensating-execution engine — single-use `X-Dry-Run` previews, pluggable `IdempotencyStore`, LIFO rollback — combined with an agent-ready structured error contract and self-healing telemetry. See `docs/strategy/moat-register.yaml`.

## Operating Context
The SDK mounts middleware into a customer's FastAPI/TS app. The control plane ingests redacted governance metadata (push/pull), mints and rotates actuate grants, proxies invoke calls, bills per org, and delivers alerts via webhooks. The console is served embedded from the app — no build step, strict CSP — used on desktop and phone-sized viewports.

## Capabilities and Constraints
- Python 3.12+ / FastAPI / Pydantic v2; `mypy --strict`, `ruff`; TypeScript client package; SQLite and Postgres stores behind one protocol with parity tests.
- Console is zero-build HTML/CSS/JS in the Python package: no framework, strict CSP, keyboard-navigable dialogs, `>= 44px` targets, card-list table collapse under 768px, WCAG 2.1 AA target.
- Derived-at-read posture: approvals, dunning, rotation overlap, billing reconciliation, and stale-cluster detection are computed at read; nothing is stored that can be derived.
- Terminology: org, cluster, grant, actuate, invoke, ingest, pull/push, license, dunning, reconciliation, reversibility classes (`rev`, `comp`, `irrev`).

## Brand Commitments
Name: AgentNativeSDK. `DESIGN.md` is the incumbent design-system record; the console's existing dark ops-console aesthetic is the baseline to refine, not replace.

## Evidence on Hand
`PROJECT_SPEC.md`, `README.md`, `docs/` (API_REFERENCE, MOAT, THREAT_MODEL, OPERATIONS_RUNBOOK, RELEASE_CHECKLIST, `adr/`, `designs/`, `strategy/moat-register.yaml`), benchmarks, and 400+ automated tests. No testimonials, case studies, or public pricing page exist — do not fabricate them.

## Product Principles
1. Agent-first contracts over UI chrome — previews, idempotency, and rollback are the product; the console renders them faithfully.
2. Derived-at-read — compute state at read time; never persist what can be derived.
3. Zero-build, zero-dependency surfaces — embedded, CSP-strict, framework-free.
4. Accessibility is release-blocking — WCAG 2.1 AA, keyboard parity, visible focus, reduced motion.
5. Honest claims — UI and marketing state only what is implemented and verified.

## Accessibility & Inclusion
Embedded console targets WCAG 2.1 AA: focus trapping and restoration in dialogs, `>= 40px`/`44px` targets, `aria-live` regions for async updates, visible `:focus-visible` outlines, mobile card-list tables with column labels.

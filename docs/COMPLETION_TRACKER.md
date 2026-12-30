# Product Completion Tracker — agent-native-sdk

Autonomous completion loop per the product-completion directive. One product:
this repository (Python SDK + TypeScript client + control plane + embedded
console). Tracks Gate A–E evidence; keep current as slices land.

## Release Gates

| Gate | Scope | Status | Evidence |
|------|-------|--------|----------|
| A — Product functionality | Primary workflows, persistence, no critical mocks | Passing (local evidence) | Mock/demo scan clean (2025-12-29): no fake data, dead controls, or placeholder impls; all console CTAs wired + browser-verified; 138 plane + 278 SDK + 8 live-PG tests green; spec §5–§7 through ADR-027 |
| B — UI/UX excellence | Console audit, Impeccable + Unslop passes, responsive, a11y | Detector-clean | `impeccable detect` 0 findings over 15 seeded views (2025-12-29); audit fixes in ADR-028: AA contrast floor (`--faint`→`#7C8B83`, `--err-deep`), sentence-case labels, copy punctuation, inset/square-off fixes; unslop visual review clean — remaining judgment calls noted below |
| C — Engineering | Build/lint/typecheck/tests green, security | Passing (local evidence) | Secrets scan clean; CI runs ruff + mypy --strict + pytest (SDK, plane, TS) + benchmark check; THREAT_MODEL.md exists |
| D — Operations | Config, logging, monitoring, deploy docs, backup | Deploy-validated | control-plane image builds clean (2025-12-30); compose stack (plane+PG) booted, health-gated, non-root uid 10001; full smoke run on deployed container — /v1/health on PostgresPlaneStore, bootstrap→login→rotate→authed reads→console all green; post-deploy smoke checklist added to OPERATIONS_RUNBOOK §5; §7.8 self-host surface shipped (/status + /v1/status, ingest_outage → mailto: via PLANE_SMTP_*, runbooks); live hosted deployment on Render+Neon (2025-12-30): blueprint deploy of Docker web service, Neon PG16 — health PostgresPlaneStore, bootstrap→login→rotate→authed reads→console green |
| E — Commercial readiness | Marketing site, onboarding, docs, demo, feedback | Substantially landed | `site/` marketing homepage (Split Console, seed 20b7397130faffda) + privacy/terms; impeccable finish-review `ship` after fix round; detect 0 findings, first-viewport green at 1440px + 390px; live on GitHub Pages (creova-gif.github.io/agent-native-sdk); docs/ONBOARDING.md + docs/DEMO.md shipped; §7.8 self-host surface shipped (status page, ingest_outage mail channel, runbooks); residual: hosted pilot endpoint |

## Known findings (audit baseline — audited 2025-12-29)

- No mock/demo/placeholder production code found (scan clean).
- No dead UI controls; all console CTAs have wired listeners.

- DESIGN.md canonical format merged (colors/typography/components sections,
  YAML tokens synced to shipped CSS incl. `--faint`/`--err-deep`).
- DESIGN.md sprawl: `impeccable design-compact` offered but requires consent.
- Gate B residual judgment items (unslop): audit-table detail column renders
  raw stored JSON — honest data, acceptable for ops console; long mono tokens
  wrap mid-string in mobile card mode (acceptable). Mobile 375px pass done:
  card-mode `td::before` labels verified, nav scrolls horizontally, detect
  0 findings.
- §7.8 shipped for self-host: `/status` + `/v1/status` (coarse public
  rollup), `ingest_outage` alert at the 15-min notification threshold,
  `mailto:` destinations via `PLANE_SMTP_*`, runbook templates in
  `control-plane/runbooks/`. Hosted plane is live: Render web service `agent-native-plane`
  (blueprint `render.yaml`) + Neon Postgres `frosty-sun-40882442`;
  status surface public at /status + /v1/status. Free-tier caveats:
  web sleeps on idle (~cold starts); Neon free = 0.5GB. Residual:
  hosted-product org-contact capture (orgs carry no contact email
  today — mailto destinations are operator-configured).
- Rate limits are single-process (ADR-026); multi-replica deploy needs store.
- Bootstrap is single-use by design; reseed flow must reset state.
- Marketing site shipped (site/index.html + privacy/terms); pilot request is a link band, not a hosted signup flow — no backend endpoint yet.

## Backlog (prioritized)

1. ~~Deep audit baseline~~ done: scans clean, CI/deploy verified.
2. Incumbent design-system capture (`impeccable document`) → DESIGN.md
   colors/type/components.
3. ~~Gate B audit~~ done: detect 0 findings at 1440px + 375px; unslop
   pass applied (ADR-028).
4. ~~Gate E core~~ done: site/ shipped through impeccable code-led
   workflow (structure roll → Split Console locked → build → detect 0 →
   finish-review fix round → ship verdict); ONBOARDING.md + DEMO.md landed.
   Site live on GitHub Pages (creova-gif.github.io/agent-native-sdk).
   Residual: hosted pilot-request endpoint (GitHub-issues funnel today).
5. ~~Gate D validation~~ done: image build + compose boot + container
   smoke green; runbook §5 post-deploy checklist. §7.8 self-host half
   shipped: status surface + ingest_outage email channel + runbooks.
   ~~Live hosted deployment~~ done 2025-12-30: Render blueprint
   (render.yaml) + Neon PG; smoke green on PostgresPlaneStore.

## Verification gates (every slice)

`ruff check` + `mypy --strict` + `pytest control-plane/tests` (138) +
`pytest control-plane/tests/env` live-PG (8) + SDK suite (278) +
Playwright browser check where UI changed.

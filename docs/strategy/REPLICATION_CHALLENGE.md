# Replication Challenge — AgentNativeSDK moat audit

- **Date:** 2026-12-10
- **Method:** directive §8 — assume a competitor has frontier models, AI
  coding agents, OSS, experienced engineers, funding, and full access to our
  public repo/docs. Estimate reproduction horizon per capability.
- **Scope:** shipped code on `main` @ `b914a2c` (v0.4.0 expansion complete;
  179 pytest + TS suites green).
- **Rule:** horizons measure *working, tested* reproduction — not a demo.
  Edge-case correctness, dual-runtime parity, and eval rigor are where the
  time actually goes.

## Horizon summary

| Capability | 24h | 1 week | 1 month | 6 months | Years |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Dry-run + idempotency-key middleware | scaffold | — | — | — | — |
| Lease fencing + 4-store protocol + LIFO rollback | — | core shape | edge cases | — | — |
| Agent-ready error contract (schema) | copy | — | — | — | — |
| Self-heal telemetry counters | — | — | plausible | — | — |
| Egress outbox state machine | — | shape | crash matrix | — | — |
| Benchmark harness + EvalReportCard | — | — | plausible | methodology depth | credibility history |
| Full dual-runtime parity (Py+TS) | — | — | — | plausible | — |
| Published eval/benchmark track record | — | — | — | — | **yes** |
| Design-partner workflows + governance history | — | — | — | — | **yes (M4+)** |

## Per-moat findings

### MOAT-P1 — Compensating-execution engine (M3)

**What a competitor reproduces quickly:** the *shape* — `@agent_action`,
dry-run preview endpoint, idempotency table, `POST /rollback/{key}`. A
strong FastAPI team scaffolds this in days.

**What takes real time:** the correctness envelope. `lease_token` fencing
across four store backends (SQLite WAL, InMemory FIFO, Postgres, Redis Lua),
single-use dry-run approvals with restore-on-abort semantics, `504
ACTION_TIMEOUT` lease release, replay-header allowlist, rolled-back-key
`409`, cross-process claim release (T3), crash-orphan reconcile (T8).
Each is individually simple; the *interaction matrix* is what 179 tests
pin down. Estimated honest reproduction: **4–8 weeks** for a funded team
to reach parity, longer to reach equivalent edge coverage.

**Verdict:** real process power, not a 24h copy — but **not durable alone**.
Saga/gateway competitors (ChronoMCP, Reversi) already approximate pieces.
Durability comes only if the contract becomes the thing others integrate
against (feeds MOAT-F1) or if edge-case correctness becomes load-bearing
for design partners (M4 evidence).

### MOAT-P2 — Agent-ready error contract (M2)

**Replication:** the wire schema is copyable in an hour; the discipline —
every 4xx carrying `fix`/`hint`/`retryable`/`side_effects`, evidence-based
`side_effects` (`unknown` by default, never fabricated), redaction on every
display surface — is a convention, not an invention.

**Honest gap:** `benchmark_baseline: none yet — turn-count impact
unmeasured`. The moat claim ("shortens agent recovery loops") is
**unverified**. Until an eval measures recovery-turn delta, this is a
well-engineered hypothesis at M2 — correctly registered.

### MOAT-P3 — Self-healing telemetry (M2)

**Replication:** traceparent-correlated 4xx→2xx counters are a clever but
simple signal — **1–2 weeks** for a competent observability engineer.
Reversibility-coverage-by-class in diagnostics is a reporting choice any
gateway could adopt.

**Verdict:** differentiated *today* because nobody else ships it in-SDK,
but it's the thinnest process-power moat. Its value compounds only when
the plane (T11b, demand-gated) turns it into fleet-level heal analytics.

### MOAT-B1 — Reproducible evaluation harness (M3)

**Replication:** the *harness* (10-task CRM benchmark, burst gate,
EvalReportCard with quantized scores + Wilson CIs + INCOMPLETE-on-crash) is
reproducible in ~1 month by a team that cares about eval rigor. Most
competitors won't bother — that's the point.

**What's NOT replicable quickly:** the *track record*. A published,
rerunnable methodology with versioned artifacts accrues credibility
linearly with time and can't be backdated. `INCOMPLETE`-on-crash honesty
is a trust signal that only means something because it's enforced in
code, not marketing.

**Verdict:** the strongest *credibility* asset in the repo. M3 is correct
— verified by deterministic `--check`, not yet M4 (no external validation).

### MOAT-C1 — Accumulated governance history (M2)

**Replication:** N/A — this moat is per-customer data, not code. Its
strength is adoption, not secrecy. The audit export (T7) is deliberately
*portable* — honest switching-cost design: value compounds through
utility, not hostage data.

**Verdict:** correctly M2. Cannot rise until customers exist. The egress
outbox (T8) is the pipe that makes the plane-side compounding possible —
it's necessary infrastructure, not yet a moat.

### MOAT-D1 — Open contract + zero-dep self-host (M2)

**Replication:** any OSS project can copy the dependency posture. What
competitors *can't* easily copy is the **incentive structure**: hosted
MCP gateways (ChronoMCP, Okta Agent Gateway, Auth0) monetize the control
plane — giving away zero-dep in-SDK governance with an open wire contract
cannibalizes their model. This is genuine counter-positioning.

**Weakness:** a new entrant or an existing gateway's OSS tier could match
it. The defense is being *first with the contract others build against*
(T7 manifests + T0.7 reversibility classes are the seeds).

### MOAT-E1 — Honest-verification brand (M2)

**Replication:** copyable in principle — publish benchmarks, admit
unknowns. Not copyable in *history*: trust compounds through repeated
verified claims over time. `side_effects=unknown` by default and
`known_org=false` semantics are enforced in code, which is what makes the
brand claim real rather than aspirational.

### MOAT-F1 — Ecosystem network effects (M1)

**Replication:** N/A pre-ecosystem. Versioned manifests + OpenAPI import
are the seed primitives; there are **zero external consumers**. M1 is
honest — this is a hypothesis, not a moat. Directive §4 correctly warns
against building marketplace mechanics before demand; T11b is gated for
the same reason.

### MOAT-G1 — Tiered store economics (M2)

**Replication:** a store protocol with four backends is standard
engineering — **2–4 weeks**. The executor-wrapped async face (T6) and
`record_seq` range primitive (T4) are quality details, not secrets.

**Correction (audit finding):** register listed "live PG/Redis contract
lane pending" — stale. T5 landed (`3bf2fc5`): `tests/env/test_live_stores.py`
+ `docker-compose.yml` run the contract suite against real Postgres/Redis
(env-gated; the 2 suite skips are those lanes without docker services).
Lane exists; live verification is an ops step, not missing code.

## Cross-cutting verdict

**What survives a replication challenge:**

1. **The edge-case correctness envelope** (~4–8 weeks to parity) — the
   interaction matrix of fencing/leases/approvals/abort semantics across
   four stores and two languages.
2. **The eval credibility track record** — non-backdateable; grows with
   every published verified result.
3. **Counter-positioning incentive structure** — hosted competitors
   can't match zero-dep self-host without cannibalizing.

**What does NOT survive scrutiny alone:**

1. **Every moat is M2–M3, zero are M4+.** No paying customer has validated
   any of them. The entire defensibility thesis currently rests on
   *engineering quality + honest positioning*, not demonstrated demand.
   TD-2a (T11b demand gate) is the correct expression of this — the audit
   confirms it should stay gated.
2. **Code is not the moat — the contract is.** A funded competitor
   rebuilds ~80% in 1–3 months. The durable asset is becoming the
   *standard* others integrate against (MOAT-F1 trajectory), which
   requires adoption, not more code.
3. **Thinnest moats:** P3 telemetry (1–2 week replication), P2 error
   contract (unmeasured claim), G1 stores (commodity pattern). None are
   load-bearing alone; they're table stakes that make P1 credible.

## Weakest assumptions to watch

| Assumption | Falsifier | Current status |
| :--- | :--- | :--- |
| Agents prefer self-healing errors enough to matter | recovery-turn eval shows no delta | unmeasured (MOAT-P2 gap) |
| Zero-dep self-host is valued over hosted convenience | design partners choose hosted anyway | unvalidated (TD gates) |
| Governance history compounds faster than export churn | partners export and leave | no customers yet |
| Eval methodology is trusted by buyers | partners dismiss Wilson-CI report card | unvalidated externally |
| Plane demand exists at all | TD-2a stays unsatisfied | **the binding constraint** |

## Recommended actions (no new scope — feeds existing gates)

1. **Keep TD-2a gated.** This audit is the evidence for it: without a
   demand signal, T11b adds plane surface but zero moat maturity — every
   moat stays ≤M3 regardless of plane completeness.
2. **Measure MOAT-P2 before claiming it.** A recovery-turn-count eval in
   `eval_harness.py` (agent retries-with-contract vs. retries-without)
   would move P2 from hypothesis to verified — the cheapest real moat
   evidence available. Candidate for next unconditional task if approved.
3. **Let M3 moats breathe.** P1 and B1 are verified; further hardening
   has diminishing returns vs. the demand bottleneck.
4. **Re-run this audit at each milestone** (per directive §8 cadence) —
   especially after first design partner, where M4 evidence either
   appears or the register gets honest downgrades.

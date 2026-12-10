# Partner Evaluation Guide (EXP-F)

How design partners validate agent-native governance on their own workflows.
This document describes the *evaluation contract* — what we measure, what we
do not claim, and how to reproduce results. It complements
`benchmarks/run_benchmarks.py` (the in-repo CRM suite) and the
`EvalReportCard` artifact (`src/agent_native_sdk/eval_report.py`, T10.5).

## What the SDK guarantees (verifiable)

- **Dry-run previews** (`X-Dry-Run: true`) return a structured
  `DryRunPreview` — payload diff, snapshot, reversibility class — before any
  mutation executes.
- **Idempotent execution** — replaying an `Idempotency-Key` returns the
  stored response; payload mismatch returns `409` with a redacted diff.
- **Compensating rollback** — `POST /mcp/transactions/{tx}/rollback` undoes
  committed steps in LIFO order via registered `rollback_fn`s. Coverage is
  reported **by reversibility class** (`reversible | compensatable |
  irreversible`); `irreversible`/`external_side_effect` actions are flagged,
  never implied undoable.
- **Agent-ready errors** — every 4xx/5xx carries `fix`, `hint`, `retryable`,
  evidence-based `side_effects`, and `trace_id`/`request_id` on 5xx.

## What we do NOT claim

- Universal rollback: external side effects (emails, payments, third-party
  APIs) are `compensatable` at best — the SDK cannot recall them.
- Exactly-once external effects: lease fencing prevents duplicate *recorded*
  execution; a handler that already dispatched an external call before a
  crash may have applied it once.
- Production readiness of the hosted control plane (demand-gated, T11b).

## Partner eval protocol

1. **Supply workflows** — 5–10 representative agent tasks, including at least
   one irreversible or partially-recoverable case.
2. **Blind run** — execute tasks through the SDK *and* a raw-REST baseline;
   measure task completion, agent turns to recovery, and token cost.
3. **Fault injection** — mid-transaction failure, idempotency-key reuse with
   mutated payload, concurrent duplicate submissions.
4. **Report card** — results are emitted as a self-contained EvalReportCard
   (quantized scores + confidence intervals + methodology + failure modes);
   `INCOMPLETE` is emitted honestly on mid-run crashes.

## Generating the report card

```bash
PYTHONPATH=src:. python -m agent_native_sdk.eval_report \
    --iterations 200 --html eval-card.html --json eval-card.json --check
```

The card (`schema_version: agent-sdk-eval-report/1`, methodology
`partner-eval-v2`) scores quantized dimensions — task completion (with
Wilson 95% CI), token/retry efficiency, rollback fidelity, gateway overhead
(latency bands), burst reliability, three recovery-turn dimensions from the
contract-vs-generic A/B (recovery completion with Wilson CI, intent
preservation, turn cost), a `heal_signal_fidelity` dimension verifying
`self_healed_count` precision/recall against scripted ground truth, an
`audit_tamper_detection` dimension verifying the export checksum manifest
catches tampered/mispaired artifacts and survives store restart, a
`secret_redaction_coverage` dimension scanning 13 SDK-owned egress surfaces
(records, previews, error bodies, rollback results, audit export JSONL,
telemetry, metrics, diagnostics) for leaked secret values, a
`selfhost_posture` dimension verifying zero added third-party modules,
  plus `multiworker_exactly_once` covering the multi-pod contention lane
  (exactly-one RESERVED winner per backend under an 8-pod barrier race),
zero import-time socket attempts, bounded cold-import cost, and
machine-discoverable reversibility wire fields on `tools.json`, and
three safety-contract scenarios
(irreversibility declaration, partial recovery, external-side-effect
flagging) — plus a `NOT_RUN` `partner_workflow_coverage` dimension until
partner-supplied or blind suites are provided via
`build_report_card(..., workflow_suites=[...])`. The recovery dimensions
report honest framing: request counts are parity-vs-baseline, never a
claimed speedup; the measured contract advantage is recovery completion and
dedup/intent preservation.
Programmatic use:

```python
from benchmarks.run_benchmarks import run_all_benchmarks
from agent_native_sdk import run_report_card, WorkflowSuite

card = run_report_card(lambda: run_all_benchmarks(iterations=200))
card.render_html()   # self-contained artifact (pending T11a format spec)
card.to_json()       # canonical JSON, deterministic for identical inputs
```

`INCOMPLETE` is emitted — never a crash or silent pass — when the benchmark
runner fails mid-run.

## Reproducing in-repo numbers

```bash
PYTHONPATH=src:. python -m benchmarks.run_benchmarks --check
```

Published figures (README "Reproducible Benchmark Results") come only from
this command on a documented environment — treat any other number as
unverified.

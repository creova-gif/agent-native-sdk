# Partner Evaluation Guide (EXP-F)

How design partners validate agent-native governance on their own workflows.
This document describes the *evaluation contract* — what we measure, what we
do not claim, and how to reproduce results. It complements
`benchmarks/run_benchmarks.py` (the in-repo CRM suite) and the upcoming
EvalReportCard artifact (T10.5).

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

## Reproducing in-repo numbers

```bash
PYTHONPATH=src:. python -m benchmarks.run_benchmarks --check
```

Published figures (README "Reproducible Benchmark Results") come only from
this command on a documented environment — treat any other number as
unverified.

# Demo workflow — a 10-minute evaluation path

A scripted walkthrough that exercises every load-bearing claim, in order.
Everything below is runnable locally; nothing is staged. The seeded data
comes from `tools/dev/seed_plane.py`, which performs real API calls — it
is the demo's data, not a fixture layered over it.

## Act 1 — the SDK surface (3 min)

```bash
pip install agent-native-sdk
cd examples/quickstart   # or examples/demo-crm for the fuller app
uvicorn quickstart:app --port 8500
```

Show, in order:

1. `GET /llms.txt` — the affordance map the agent reads first.
2. `GET /mcp/tools.json` — the tool schema (MCP 2025-03-26).
3. `POST /mcp/rpc` **without** `X-Dry-Run` on a write action →
   `428 DRY_RUN_REQUIRED` with `hint` + `retry_example`. Point out the
   error IS the product: typed code, one-sentence fix, copyable retry.
4. Same call **with** `X-Dry-Run: true` → `DryRunPreview`: payload diff,
   snapshot, reversibility class. Nothing committed.
5. Commit the call with an `Idempotency-Key`, then replay it → stored
   response; mutate the payload under the same key → `409`.
6. `POST /mcp/transactions/{tx}/rollback` → LIFO unwind with
   per-class coverage (`reversible | compensatable | irreversible`).

## Act 2 — measured results (2 min)

```bash
PYTHONPATH=src:. uv run --python 3.12 python -m benchmarks.run_benchmarks --check
```

The deterministic harness runs the 10-task CRM suite through the SDK
and a raw-REST baseline: 100% vs 70% task completion, −62% tokens,
−88% retries, 100% exact DB restoration. These are the numbers on the
marketing surface — invite the evaluator to run it themselves rather
than take them on trust (`docs/PARTNER_EVAL.md` is the protocol).

## Act 3 — the control plane (5 min)

```bash
cd control-plane
PLANE_BOOTSTRAP_TOKEN=dev-bootstrap \
PLANE_PULL_MASTER_KEY=dev-pull-key \
PLANE_SQLITE_PATH=/tmp/plane_dev/plane.db \
../.venv/bin/python -m uvicorn agent_native_control_plane.app:app --port 8400
python ../tools/dev/seed_plane.py --base http://127.0.0.1:8400
# open http://127.0.0.1:8400/console — owner@dev.local + /tmp/plane_dev/owner.secret
```

Walk the console left to right:

1. **Fleet** — three seeded clusters across two orgs (`acme` prod+staging,
   `globex` legacy). Drill into a cluster: records, reversibility badges,
   quarantine, grants, reconciliation.
2. **Quarantine** — pending events the schema gate parked: ingest is
   fail-safe, not fail-open.
3. **Actuate** — attempt an invoke on `legacy-live` → typed deny (no
   grant covers it). Then show a granted action succeeding on `prod-live`,
   and an irreversible-class action queuing in **Approvals**.
4. **Audit** — every actuate, grant, and admin write you just made is a
   row. The deny is in there too.
5. **Billing** — reconciliation card: ingested vs metered per org,
   under-counts disclosed past the 0.5% threshold.
6. **Alerts** — stale-cluster and reconciliation-drift conditions
   evaluating live.

Close with the fact that the console is a zero-build artifact — one
embedded page, no frontend toolchain — and every number on it came from
the API the evaluator just watched run.

## Failure variants (for sceptical audiences)

- Kill the plane mid-poll: pull clusters mark `stale`, alerts fire,
  recovery is automatic on restart (WAL store, no in-flight loss).
- Re-run `seed_plane.py`: bootstrap returns 409 (single-use), and the
  script reuses the existing owner — ingest is idempotent.
- Hammer ingest past `PLANE_INGEST_RATE_PER_MIN` → `429
  INGEST_RATE_LIMITED` + `Retry-After`; the sidecar's at-least-once
  contract turns it into back-off, not loss.

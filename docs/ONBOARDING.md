# Onboarding — AgentNativeSDK

Two onboarding paths: **integrating your app** (SDK) and **joining the
control plane** (governance). The SDK path is self-serve and offline; the
plane path is the hosted/self-hosted operator flow.

## 1. Integrate your app (≈15 minutes)

Prereqs: Python 3.12+ FastAPI app, or a Node 22+ TypeScript service.

```bash
pip install agent-native-sdk        # or: npm i @agent-native-sdk/typescript
```

1. Mount the middleware (`src/agent_native_sdk/sdk.py` /
   `typescript/src/index.ts`): the SDK adds `/llms.txt`, `/mcp/tools.json`,
   JSON-RPC `POST /mcp/rpc`, and the `/mcp/records` inspector. No new
   dependencies are added to your app.
2. Annotate mutating handlers with `@agent_action` and register a
   `rollback_fn` where the action is compensatable. Actions without
   compensation are classified `irreversible` and surface that way — they
   are not silently treated as undoable.
3. Turn on `require_dry_run` for write actions: the first live call on an
   action returns `428 DRY_RUN_REQUIRED` until the agent previews with
   `X-Dry-Run: true`.
4. Verify locally: `python -m benchmarks.run_benchmarks --check` runs the
   deterministic harness against `examples/demo-crm` — expect 100%
   completion, ≈62% fewer tokens than the raw-REST baseline, exact DB
   restore after rollback.
5. Point an agent at the app: it reads `/llms.txt` for the affordance map
   and `/mcp/tools.json` for the tool schema.

First-session checklist (what "working" looks like):
- `GET /llms.txt` returns your action catalog.
- `POST /mcp/rpc` with `X-Dry-Run: true` returns a `DryRunPreview`
  (payload diff, snapshot, reversibility class).
- Replaying an `Idempotency-Key` returns the stored response; mutating
  the payload under the same key returns `409` with a redacted diff.
- `POST /mcp/transactions/{tx}/rollback` unwinds committed steps LIFO
  and reports coverage by reversibility class.

## 2. Join the control plane (operator path)

The hosted/self-hosted plane (`control-plane/`) is where org governance
lives: clusters, grants, approvals, audit, billing reconciliation.

1. **Bootstrap the owner.** `POST /v1/auth/bootstrap` with the
   `X-Admin-Token` bootstrap secret provisions the first owner account.
   It is single-use by design — a 409 means an owner already exists.
2. **Rotate immediately.** First login carries `must_rotate`;
   `POST /v1/auth/rotate` exchanges the bootstrap secret for your owner
   secret. The bootstrap secret stops working the moment rotation lands.
3. **Mint org keys.** `POST /v1/keys` with `X-Admin-Token`, scoped per
   org (`ingest-write` pushes events, `ingest-read` lets pull clusters
   read). Secrets are shown once — store them in your secret manager.
4. **Register clusters.** Push clusters report via the SDK sidecar;
   pull clusters are registered with `POST /v1/pull/clusters`
   (`endpoint_url` + org read secret) and polled by the plane.
5. **Ingest first traffic.** `POST /v1/ingest/events` with
   `Authorization: Bearer <org key secret>` — orgs materialize in the
   console from their first ingested events.
6. **Grant and approve.** Actuate actions are pull-gated: a cluster only
   receives what an explicit grant covers, and irreversible-class
   actions queue in Approvals for operator sign-off.
7. **Invite your team.** Auditor and member roles from the admin
   surface; auditors get read-only access to fleet, audit, and billing.

Reference implementation: `tools/dev/seed_plane.py` performs steps 1–6
end-to-end against a local plane — it is the runnable form of this
section, not a fixture.

## 3. Configure for production

- `PLANE_SQLITE_PATH` or `PLANE_PG_DSN` — store backend (ADR-010).
- `PLANE_BOOTSTRAP_TOKEN` — required at first boot.
- `PLANE_INGEST_RATE_PER_MIN` (default 10 000, ADR-026) — per-org ingest
  cap; overflow is `429` + `Retry-After`.
- `PLANE_RETENTION_DAYS` (395) / `PLANE_AUDIT_RETENTION_DAYS` (731,
  ADR-027) — retention windows swept at open and daily.
- `PLANE_PULL_MASTER_KEY` — required for pull-cluster registration.

Runbook: `docs/OPERATIONS_RUNBOOK.md` (probes, Prometheus, rollout,
backup). Threat model: `docs/THREAT_MODEL.md`.

## 4. Where to get help

- Issues: GitHub issue tracker on the repository.
- Evaluating as a design partner: `docs/PARTNER_EVAL.md` defines the
  measurement contract we will and will not sign up to.
- Feedback on this onboarding: open an issue tagged `onboarding` — the
  first-run checklist above is the thing we most want reports on.

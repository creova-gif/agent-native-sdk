# ADR-011: Pull-topology sync + pull-credential storage

**Status:** Accepted (2026-12-12)

## Context

EXP-A supports two sync topologies (D12, spec §6.1/§6.2): **push** — the
SDK egress sidecar POSTs flush batches to the plane — landed in T11b.1
(ADR-010); and **pull** — the plane polls `GET /v1/records` on a
customer-reachable plane instance. Pull serves hosted-assist
(plane reaches into the customer VPC) and self-host (a customer-local
plane federating records up) without the customer deploying an egress
agent. The pull credential is a bearer secret the plane must *present*
on the wire, which constrains how it may be stored (§7.4).

## Decision

**Pull = re-ingest through the identical dedupe path.** `PullPoller`
pages `GET /v1/records?org_id&since_seq&limit` on the remote plane and
feeds each record into `insert_event_batch` — the same conditional
upsert used by `POST /v1/ingest/events`. `event_uuid` uniqueness makes
re-pulls after watermark loss idempotent by construction; no parallel
import path exists to drift.

**Watermark is forward-only.** `pull_clusters.since_seq` advances via
`CASE WHEN new > since_seq THEN new ELSE since_seq END` — a single
conditional UPDATE on both backends, so a stale or retried poll can
never rewind the sync position. The watermark persists across process
restarts; only a `delete_pull_cluster` + re-register resets it (which
then re-pulls and dedupes — measured).

**Pull credentials are AES-256-GCM-encrypted at rest** under
`PLANE_PULL_MASTER_KEY` (urlsafe-base64 32 bytes), distinct per record
via a random 96-bit nonce. The spec permits hashed or KMS-encrypted
storage; a hash is impossible here because the plane must present the
secret — this is the encrypted option, with the key externally managed
(env/injected; a real KMS envelope is a deployment detail). Absent the
master key, registration fails typed `PULL_SECRETS_UNAVAILABLE` (503)
rather than degrading to plaintext. The plaintext is never returned by
any read endpoint.

**Pull admin runs on the bootstrap-token guard** like key admin — mint,
suspend/resume (the plane-side kill switch), deregister (which revokes
the credential), and a manual `POST .../poll` for ops + tests — each
writing `operator_audit` rows (§6.5). Admin auth is a raising FastAPI
dependency (`AdminAuthRequired`) rendered by an app-level handler into
the same typed envelope — new pattern vs. `admin.py`'s inline guard,
cheaper per endpoint.

**Pull endpoints are operator-registered customer addresses.** RFC1918/
loopback blocking (§7.3's webhook SSRF rules) is deliberately *not*
applied — reaching into a customer VPC is the feature. Scheme is
restricted to http/https.

**The poller loop is opt-in** (`PLANE_PULL_INTERVAL_SECONDS`); the
manual poll endpoint exercises the same code path for tests and ops.

## Consequences

- A single `poll_cluster` cycle is: `N × GET` + `N × insert_event_batch`
  — per-page watermark advance means a mid-cycle crash resumes at the
  last committed page, never re-scans committed work.
- Pulled records keep the *source* cluster's `record_seq` — same seq
  space the push path writes, so the hosted read path's `since_seq`
  watermark stays coherent for a given cluster. Cross-cluster seq
  ambiguity is a documented store-level limitation shared with push.
- `control-actuate` scope mints remain supported on org keys but the
  actuate endpoints themselves are a later slice (§6.3).

## Verification

- `test_pull_api.py` — admin auth, secrets-unavailable 503, registration
  lifecycle, suspend/resume, deregister+revoke+audit, 404s; e2e:
  two-plane ASGI-transport pull → watermark advance → re-poll no-op →
  resume → watermark-loss re-pull dedupes to zero inserts.
- `env/test_live_pg_plane.py::test_pg_pull_tables` — forward-only
  watermark, suspend/resume, credential revocation on real Postgres.

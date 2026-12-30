# Operations Runbook: AgentNativeSDK v0.4.0

Production deployment, progressive rollout, distributed store sizing, Kubernetes health probes, Prometheus scraping, incident playbooks, and SLI alerting guidance for platform and SRE teams operating `AgentNativeSDK` (Python and TypeScript).

---

## 1. Progressive Rollout (`AGENT_SDK_MODE`)

When onboarding an existing FastAPI service (`sdk.import_openapi_routes()`) or TypeScript Fetch gateway (`registry.createFetchHandler()`), roll out governance in two stages using the `AGENT_SDK_MODE` environment variable or constructor `mode` parameter:

### Stage 1: Observation Only (`AGENT_SDK_MODE=shadow`)
1. Deploy with `AGENT_SDK_MODE=shadow` and configure `api_keys` and/or `jwt_verifier` (`JWTAuthOptions` in TypeScript) if external agents connect directly.
2. In `shadow` mode, `AgentNativeSDK` matches routes, extracts W3C `traceparent` IDs, records action latencies, and logs structured JSON events without rejecting live mutations on missing `X-Dry-Run` previews (`428`) or idempotency conflicts (`409`).
3. Poll `GET /mcp/health`, `GET /mcp/diagnostics` (`X-Org-Id: <tenant>`), scrape `GET /mcp/metrics`, and inspect `agent_native_sdk` logs over 24-48 hours to verify:
   - Store readiness (`200` `status="healthy"` on `GET /mcp/health`).
   - Registered tool coverage in `GET /mcp/tools.json` and `GET /llms.txt`.
   - Zero `500` errors in `snapshot_fn` or `dry_run_fn` hooks and zero `504 ACTION_TIMEOUT` breaches.
   - Expected `X-Org-Id` header or JWT `org_claim` propagation from upstream API gateways or MCP clients.

### Stage 2: Full Governance (`AGENT_SDK_MODE=enforcing`)
1. Switch `AGENT_SDK_MODE=enforcing` (the default).
2. Verify that destructive routes (`require_dry_run=True`) enforce HTTP `428 DRY_RUN_REQUIRED` prior to preview, `Idempotency-Key` replays return `X-Idempotent-Replay: true`, and `GET /mcp/console` displays active records with sensitive fields redacted.

### Emergency Bypass Kill-Switch (`AGENT_SDK_MODE=disabled`)
- If an incident requires bypassing SDK action interception immediately without removing `@agent_action` decorators or code changes, set `AGENT_SDK_MODE=disabled` and restart/reload workers.
- While `disabled`, matched application routes pass straight through to host handlers with zero store writes, while `/mcp/health`, `/llms.txt`, `/mcp/diagnostics`, and `/mcp/metrics` remain reachable for health checks and telemetry.

---

## 2. Storage Sizing, Multi-Pod Deployment & Kubernetes Probes

### Pluggable & Distributed `IdempotencyStore` Backends
- **`SQLiteIdempotencyStore` (Default Single-Host Store):** Initializes connections with `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=1000`, and `PRAGMA user_version = 2`.
- **`PostgresIdempotencyStore` (Multi-Pod Durable SQL Store):** Ships in `src/agent_native_sdk/distributed_stores.py` and accepts any PEP-249 connection (`psycopg`, `psycopg2`, `pg8000`). Uses `INSERT ... ON CONFLICT (org_id, idempotency_key) DO UPDATE` with expired-lease predicates, `lease_token` fencing, `DELETE ... RETURNING` single-use dry-run claims, and `BIGSERIAL seq` LIFO ordering.
- **`RedisIdempotencyStore` (Multi-Pod Low-Latency Store):** Ships in `src/agent_native_sdk/distributed_stores.py` and accepts `redis.Redis` (`redis-py`). Executes atomic Lua `eval` scripts for `IN_FLIGHT` lease claims, `lease_token`-fenced commits/aborts, single-use dry-run claims, and `INCR`-backed LIFO `seq` counters.
- **`InMemoryIdempotencyStore` (Stateless Edge & Ephemeral Workers):** Bounds memory via `max_records=5000` and `max_approvals=5000` with `lease_token` fencing and monotonic LIFO `seq` counters. Suitable for ephemeral previews, edge functions, and test suites where cross-restart durability is not required.

### Multi-Pod PostgreSQL & Redis Deployment Guidance
- **PostgreSQL Sizing & Pooling:** Pair `PostgresIdempotencyStore` with PgBouncer (session or transaction pooling with `autocommit` managed by the store) and size `max_connections` above `replicas * workers_per_pod`. Schedule a periodic SQL retention job deleting `COMMITTED` / `rolled_back = TRUE` rows older than your audit window (for example `30` days).
- **Redis Persistence & Eviction Policy:** Configure Redis with Append-Only File durability (`appendonly yes`, `appendfsync everysec`) and `maxmemory-policy noeviction` on the dedicated idempotency database so `pre_state_snapshot` records are never evicted before `record_ttl_seconds` (default `86400s`).
- **Timeout vs. Lease TTL Rule:** Always set `action_timeout_seconds` strictly below `in_flight_ttl_seconds` (for example `AGENT_SDK_ACTION_TIMEOUT_SECONDS=30` with `in_flight_ttl_seconds=60.0`) so timed-out handlers abort their `IN_FLIGHT` reservation cleanly before peers attempt expired-lease reclamation.

### Kubernetes `livenessProbe` & `readinessProbe` (`GET /mcp/health`)
Wire Kubernetes and Cloud Run probes to `GET /mcp/health`, which executes `store.ping()` (`SELECT 1` on SQLite/PostgreSQL, `PING` on Redis) and returns `200 OK` (`status="healthy"`) or `503 Service Unavailable` (`status="degraded"`):

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: agent-native-gateway
spec:
  replicas: 3
  selector:
    matchLabels:
      app: agent-native-gateway
  template:
    metadata:
      labels:
        app: agent-native-gateway
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
      containers:
        - name: gateway
          image: ghcr.io/acme/agent-native-gateway:0.4.0
          ports:
            - containerPort: 8000
          env:
            - name: AGENT_SDK_MODE
              value: "enforcing"
            - name: AGENT_SDK_ACTION_TIMEOUT_SECONDS
              value: "30"
            - name: AGENT_SDK_JWT_ISSUER
              value: "https://auth.acme.example"
            - name: AGENT_SDK_JWT_AUDIENCE
              value: "agent-native-sdk"
          readinessProbe:
            httpGet:
              path: /mcp/health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 2
          livenessProbe:
            httpGet:
              path: /mcp/health
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
```

### SQLite WAL Disk Sizing & Hot Backup (Single-Host Topology)
- Each `agent_idempotency_records` row consumes `~2 KB` to `8 KB` (`1,000,000` committed mutations require `~2 GB` to `8 GB` plus `~4 MB` to `64 MB` transient `-wal` growth). Provision local SSD/NVMe (`AGENT_SDK_DB_PATH=/data/idempotency.db`) with `3x` retention headroom; never place SQLite WAL files on NFSv3, SMB, EFS, or FUSE mounts.
- Run online hot backups with SQLite `.backup` rather than `cp` or `rsync`:

```bash
sqlite3 /var/lib/agent-native-sdk/idempotency.db \
  ".backup '/backups/idempotency-$(date +%F).db'"

BACKUP_FILE="/backups/idempotency-$(date +%F).db"
sqlite3 "$BACKUP_FILE" "PRAGMA integrity_check;"
sqlite3 "$BACKUP_FILE" "PRAGMA user_version;"
sqlite3 "$BACKUP_FILE" \
  "SELECT org_id, status, rolled_back, COUNT(*) FROM agent_idempotency_records GROUP BY 1, 2, 3;"
```

---

## 3. Incident Playbooks

### Playbook 1: HTTP `500 partial_failure` During Multi-Step Transaction Rollback

**Symptom:** Calling `POST /mcp/transactions/{transaction_id}/rollback` returns HTTP `500` with body:
```json
{
  "status": "partial_failure",
  "idempotency_key": null,
  "transaction_id": "tx_crm_batch_42",
  "rolled_back_actions": ["advance_deal_stage", "create_deal"],
  "restored_snapshots": [{"stage": "proposal"}, {"deleted_deal": "d_88"}],
  "errors": ["create_contact: downstream database lock timeout"]
}
```

**Architecture Guarantee:** `AgentNativeSDK` commits completed rollback prefix steps (`advance_deal_stage`, `create_deal`) as `rolled_back = 1` **before** returning `500 partial_failure`. Failed step `k` (`create_contact`) and earlier steps `k+1..N` remain `status = 'COMMITTED'` and `rolled_back = 0`.

**Resolution Steps:**
1. Read `errors[0]` in the `RollbackResult` response and search structured logs by `trace_id` or `transaction_id` to identify the failing downstream dependency (for example, a foreign-key constraint, transient DB lock, or rate-limited downstream API).
2. Inspect remaining uncompensated steps for the tenant via `GET /mcp/transactions/tx_crm_batch_42/preview-rollback` (`X-Org-Id: <org_id>`) or `/mcp/console`.
3. Resolve the downstream condition (clear lock, restore connectivity, or relax blocking foreign-key state).
4. Re-execute the **exact same command**:
   ```bash
   curl -sS -X POST "$BASE_URL/mcp/transactions/tx_crm_batch_42/rollback" \
     -H "Authorization: Bearer $TENANT_API_KEY" \
     -H "X-Org-Id: org_acme"
   ```
5. Already compensated steps (`rolled_back = 1`) are skipped automatically; only remaining `COMMITTED` steps execute in LIFO order until `status: "rolled_back"` (`200 OK`) is returned.

---

### Playbook 2: Investigating `409 IDEMPOTENCY_KEY_IN_FLIGHT` Stalls

**Symptom:** Agent retries or rollback calls receive HTTP `409` with `error_code: "IDEMPOTENCY_KEY_IN_FLIGHT"`.

**Cause:** Another request with the same `(org_id, idempotency_key)` is currently executing inside its `in_flight_ttl_seconds` window (default `60.0s`), or a worker process crashed (`SIGKILL` / OOM) mid-handler before calling `commit_execution` or `abort_execution`.

**Resolution Steps:**
1. Query `GET /mcp/records` with `X-Org-Id: <org_id>` and locate the `idempotency_key` entry where `status == "IN_FLIGHT"` to inspect `expires_at` and `created_at`.
2. Correlate structured application logs on `org_id` and `action_name` to check whether `AGENT_SDK_ACTION_TIMEOUT_SECONDS` is unset and a downstream handler is hung on an external call.
3. **Do not manually delete rows from live stores.** Once `time.time() >= expires_at` (`60.0s` default), the next retry with `(org_id, idempotency_key)` automatically reclaims the expired reservation with a fresh `uuid4` `lease_token`.
4. Even if the stalled original worker wakes up after `60.0s`, its `lease_token` check in SQLite, PostgreSQL, or Redis Lua will fail closed without overwriting the reclaimed execution.
5. Prevention: set `AGENT_SDK_ACTION_TIMEOUT_SECONDS=30` (`actionTimeoutMs: 30_000` in TypeScript) and configure explicit socket timeouts on downstream database and HTTP clients inside `@agent_action` handlers.

---

### Playbook 3: Zero-Downtime Rotation of Compromised `api_keys` or JWT `kid` Keys

**Symptom:** A tenant's static API key (`Authorization: Bearer` / `X-API-Key`) or JWT signing key (`kid`) is suspected leaked.

**Resolution Steps:**
1. **For static `api_keys`:**
   - Mint a replacement 256-bit token:
     ```bash
     python3 -c "import secrets; print('ansdk_live_' + secrets.token_urlsafe(32))"
     ```
   - Map both tokens during graceful rotation (`api_keys={"<old>": "org_acme", "<new>": "org_acme"}`), update client secrets, then drop `<old>` (or drop `<old>` immediately during active abuse so calls fail with `401 AUTHENTICATION_REQUIRED`).
2. **For federated JWTs (`JWTVerifier` / `JWTAuthOptions`):**
   - Add the new key ID (`"kid": "key-2026-12"`) to `secrets_by_kid` or `public_keys_by_kid`, switch the IdP to sign with `key-2026-12`, wait for prior token `exp` windows to elapse, and remove the old `kid` entry (tokens signed with removed `kid` values fail closed with `401 INVALID_AUTH_TOKEN`).
3. **Forensic audit & compensating undo:**
   - Query `GET /mcp/records` (`X-Org-Id: org_acme`) and SIEM logs (`org_id="org_acme"`) across the exposure window.
   - Preview affected transactions via `GET /mcp/transactions/{transaction_id}/preview-rollback` and trigger LIFO state restoration via `POST /mcp/transactions/{transaction_id}/rollback`.

---

### Playbook 4: Mitigating Runaway Agent Loops (`429 RATE_LIMIT_EXCEEDED`)

**Symptom:** A single tenant's agent enters an unthrottled retry loop and receives HTTP `429` with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining: 0` headers:
```json
{
  "status": "error",
  "error_code": "RATE_LIMIT_EXCEEDED",
  "message": "Rate limit exceeded for tenant 'org_acme'. Retry after 1.00s.",
  "action_name": "create_contact",
  "field_hints": [],
  "retry_example": null,
  "recovery_suggestion": "Wait for Retry-After seconds (1) before retrying with the same Idempotency-Key."
}
```

**Sizing `rate_limit_rps` and `rate_limit_burst`:**
- **Interactive Copilot / Chat Agents:** Set `AGENT_SDK_RATE_LIMIT_RPS=5.0` and `AGENT_SDK_RATE_LIMIT_BURST=15` (absorbs parallel tool-call fan-out of up to `15` actions while capping sustained loops to `300` req/min per tenant).
- **Batch Workflow / Sync Agents:** Set `AGENT_SDK_RATE_LIMIT_RPS=25.0` and `AGENT_SDK_RATE_LIMIT_BURST=50` per worker process.
- **Multi-Worker Note:** Token buckets in `TenantRateLimiter` are maintained in-process per gateway worker (`max_orgs=2000` FIFO). Divide your cluster-wide tenant RPS target by total worker processes (`replicas * workers_per_pod`).

**Resolution & Backoff Verification:**
1. Inspect `agent_sdk_rate_limited_total{org_id="org_acme"}` on `GET /mcp/metrics` to confirm the surge is isolated to one tenant while co-hosted orgs remain unaffected (`0` `429` responses).
2. Check structured logs for repeated `422 SCHEMA_VALIDATION_FAILED` or `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` responses preceding the `429` burst; a broken prompt template ignoring `field_hints` is the most common root cause of tight agent loops.
3. Verify the calling agent runtime honors the `Retry-After` HTTP header and **reuses the identical `Idempotency-Key`** across `429` retries.

---

### Playbook 5: Pre-Flight Transaction Rollback Verification

**When to Use:** Before executing `POST /mcp/transactions/{tx_id}/rollback` on production tenant state during an incident or customer escalation.

**Verification Steps:**
1. Run a read-only rollback preview via CLI (or open `GET /mcp/console`, click **Rollback** next to the transaction, and inspect the live preview table inside the confirmation modal `<dialog>`):
   ```bash
   curl -sS "$BASE_URL/mcp/transactions/tx_crm_batch_42/preview-rollback" \
     -H "Authorization: Bearer $TENANT_API_KEY" \
     -H "X-Org-Id: org_acme"
   ```
2. Inspect the `RollbackPreview` response (which performs zero mutations and scrubs secrets from `pre_state_snapshot`):

```json
{
  "status": "ready",
  "org_id": "org_acme",
  "idempotency_key": null,
  "transaction_id": "tx_crm_batch_42",
  "total_steps": 2,
  "reversible_steps": 2,
  "irreversible_actions": [],
  "steps": [
    {
      "idempotency_key": "idem_step_2",
      "action_name": "advance_deal_stage",
      "method": "POST",
      "path": "/crm/deals/d_88/stage",
      "has_rollback_handler": true,
      "pre_state_snapshot": {"stage": "proposal"},
      "created_at": 1764171602.5
    },
    {
      "idempotency_key": "idem_step_1",
      "action_name": "create_deal",
      "method": "POST",
      "path": "/crm/deals",
      "has_rollback_handler": true,
      "pre_state_snapshot": {"existed": false, "deal_id": "d_88"},
      "created_at": 1764171601.1
    }
  ]
}
```
3. Confirm `irreversible_actions` is `[]` and verify `steps` appear in the expected LIFO (`seq DESC`) order.
4. Execute the live compensating rollback:
   ```bash
   curl -sS -X POST "$BASE_URL/mcp/transactions/tx_crm_batch_42/rollback" \
     -H "Authorization: Bearer $TENANT_API_KEY" \
     -H "X-Org-Id: org_acme"
   ```

---

### Playbook 6: Diagnosing `504 ACTION_TIMEOUT` & `503` Store Readiness Alerts

**Symptom A (`504 ACTION_TIMEOUT`):** Live mutating or read-only action calls exceed `action_timeout_seconds` (`AGENT_SDK_ACTION_TIMEOUT_SECONDS`) or `actionTimeoutMs` and return HTTP `504`:
```json
{
  "status": "error",
  "error_code": "ACTION_TIMEOUT",
  "message": "Action 'archive_contact' timed out after 30.00s.",
  "action_name": "archive_contact",
  "field_hints": [],
  "retry_example": null,
  "recovery_suggestion": "Retry with the same Idempotency-Key once downstream latency recovers."
}
```

**Symptom B (`503` on `GET /mcp/health`):** Kubernetes `readinessProbe` removes pods from service endpoints when `GET /mcp/health` returns HTTP `503`:
```json
{
  "status": "degraded",
  "version": "0.4.0",
  "mode": "enforcing",
  "store_backend": "PostgresIdempotencyStore",
  "store_ok": false,
  "detail": "connection to PostgreSQL pool timed out"
}
```

**Architecture Guarantees on `504 ACTION_TIMEOUT`:**
- The per-`(org_id, idempotency_key)` gateway lock is released immediately.
- `store.abort_execution(org_id, idempotency_key, lease_token)` deletes the `IN_FLIGHT` reservation so subsequent retries do not stall on `409 IDEMPOTENCY_KEY_IN_FLIGHT`.
- If the action required `X-Dry-Run: true` (`require_dry_run=True`), the claimed single-use dry-run approval is restored (`record_dry_run_approval`), allowing the agent to retry the live request directly with the same `Idempotency-Key` without repeating the preview call.

**Resolution Steps:**
1. Probe store health directly from inside or outside the cluster:
   ```bash
   curl -i "$BASE_URL/mcp/health"
   ```
   - If `store_ok` is `false` (`503`), inspect PostgreSQL (`pg_stat_activity`, PgBouncer pool saturation), Redis (`INFO clients`, `SLOWLOG GET 10`, failover status), or SQLite disk space (`df -h`, `dmesg` I/O errors). Kubernetes `readinessProbe` will automatically stop routing new agent traffic to degraded pods until `store.ping()` returns `true` (`200 OK`).
2. If `GET /mcp/health` returns `200` (`store_ok: true`) while actions return `504 ACTION_TIMEOUT`, search structured `agent_native_sdk` logs by `trace_id` and `action_name` to identify the slow downstream service inside the host route handler.
3. Verify `action_timeout_seconds < in_flight_ttl_seconds` (for example `30s < 60s`) and confirm downstream HTTP/SQL clients inside the route handler enforce matching connect/read timeouts so background threads or coroutines terminate promptly on cancellation.
4. Once downstream latency recovers, verify agents retry with the **same `Idempotency-Key`**. If the downstream write had not committed prior to cancellation, the retry executes cleanly; if an async side effect completed externally, inspect domain state via dry-run or read endpoints.

---

## 4. Prometheus Scraping, SLIs & Alerting Thresholds

### Prometheus Scrape Configuration (`/mcp/metrics`)

`GET /mcp/metrics` exposes OpenMetrics / Prometheus text format (`text/plain; version=0.0.4; charset=utf-8`). When `api_keys` or `jwt_verifier` is enabled on the gateway, mount a dedicated read-only monitoring key in Prometheus:

```yaml
scrape_configs:
  - job_name: "agent-native-sdk-gateway"
    metrics_path: "/mcp/metrics"
    scrape_interval: 15s
    scheme: https
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/secrets/agent_sdk_metrics_token
    static_configs:
      - targets:
          - "api.acme.internal:8000"
```

### Recommended PromQL Alert Expressions

```promql
# Sustained validation error surge (> 2 validation failures/sec over 5m)
sum by (org_id) (rate(agent_sdk_validation_errors_total[5m])) > 2

# Runaway tenant traffic spike (> 50 requests/sec over 1m for a single org)
sum by (org_id) (rate(agent_sdk_requests_total[1m])) > 50

# Active noisy-neighbor rate limiting (> 1 throttled request/sec over 5m)
sum by (org_id) (rate(agent_sdk_rate_limited_total[5m])) > 1

# Degraded agent self-healing recovery ratio (< 70% over 1h when validation errors occur)
(
  sum(increase(agent_sdk_self_healed_total[1h]))
  / clamp_min(sum(increase(agent_sdk_validation_errors_total[1h])), 1)
) < 0.70 and sum(increase(agent_sdk_validation_errors_total[1h])) >= 10
```

### Service Level Indicators (SLIs)

Ingest structured JSON logs (`agent_native_sdk`), probe `GET /mcp/health`, scrape `GET /mcp/metrics`, and poll `GET /mcp/diagnostics` to enforce these production SLIs:

| SLI Metric | Source | Target Objective | Warning Threshold | Page / Critical Threshold |
| :--- | :--- | :---: | :---: | :---: |
| **Store Readiness (`GET /mcp/health`)** | Kubernetes `readinessProbe` / synthetic HTTP probe | `100.0%` (`200`) | `1` pod returning `503` for `> 30s` | `>= 2` pods or cluster-wide `503` (apply Playbook 6) |
| **Gateway Overhead Latency (`latency_ms` p95)** | Structured JSON logs (`mode="dry_run"` / `mode="replay"`) | `< 5.0 ms` | `>= 5.0 ms` for `5m` | `>= 15.0 ms` for `5m` (check SQLite IOPS or Postgres/Redis RTT) |
| **Handler Timeout Rate (`504 ACTION_TIMEOUT`)** | Logs where `error_code == "ACTION_TIMEOUT"` | `< 0.1%` | `>= 3 / min` | `> 1.0%` sustained over `5m` (apply Playbook 6) |
| **SDK Internal `500` Error Rate** | Logs where `error_code` in `DRY_RUN_FAILED`, `SNAPSHOT_FAILED`, `INTERNAL_ACTION_ERROR`, or `status == "partial_failure"` | `0.0%` | Any single `partial_failure` event | `> 0.0%` sustained over `2m` |
| **Auth / JWT / Tenant Rejections (`401` / `403`)** | Logs (`AUTHENTICATION_REQUIRED`, `TOKEN_EXPIRED`, `INVALID_AUTH_TOKEN`, `MISSING_TENANT_CLAIM`, `TENANT_MISMATCH`) | Baseline `0` for configured agents | `>= 10 / min` (`401` clock skew or expired token refresh) | Any `403 TENANT_MISMATCH` or `"alg": "none"` `INVALID_AUTH_TOKEN` spike |
| **Self-Healing Recovery Ratio** | `/mcp/metrics` (`agent_sdk_self_healed_total` / `agent_sdk_validation_errors_total`) or `/mcp/diagnostics` | `>= 85.0%` | `< 70.0%` over `1h` | `< 50.0%` over `1h` (inspect schema changes or broken `retry_example`) |
| **Tenant Rate-Limit Saturation (`429`)** | `/mcp/metrics`: `rate(agent_sdk_rate_limited_total[5m])` | `0.0 / s` steady state | `>= 1.0 / s` for `5m` | `>= 10.0 / s` for `5m` (runaway agent retry loop; apply Playbook 4) |
| **Payload Rejection Rate (`413`)** | Logs where `error_code == "PAYLOAD_TOO_LARGE"` | `< 0.1%` | `>= 5 / min` | `>= 50 / min` (abusive client or undersized `max_body_bytes`) |

## 5. Control Plane Operations (`control-plane/`)

The plane self-hosts as `python -m agent_native_control_plane` (port `8400`), the `control-plane/Dockerfile` image, or `control-plane/docker-compose.yml` (plane + Postgres, health-gated). `GET /v1/health` probes the store — `503 degraded` means the DB, not the process, is down.

### Hosted deployment (Render + Neon)

The reference hosted topology — committed as `render.yaml` at the repo root,
applied by Blueprint (Render reads the repo, so push first):

- **Web service** `agent-native-plane`: `runtime: docker`,
  `dockerfilePath: control-plane/Dockerfile`, repo-root build context,
  `healthCheckPath: /v1/health`. Free plan sleeps on idle — first request
  after ~15 min idle takes a cold-start round trip.
- **Postgres**: external. Render's free tier permits one Postgres per
  workspace, so `PLANE_DSN` is a manual env var — a free Neon project
  (0.5 GB, `aws-us-west-2`, `sslmode=require`) serves this deployment.
- **Secrets**: `PLANE_BOOTSTRAP_TOKEN` + `PLANE_PULL_MASTER_KEY` via
  `generateValue: true`; `PLANE_SMTP_*` absent → `mailto:` channel disabled
  by default (set in Dashboard to enable).
- **Port**: the image bakes `PLANE_PORT=8400`; the blueprint pins
  `PLANE_PORT=10000` (Render's injected `PORT`), and `__main__` falls back
  to `PORT` for other PaaS hosts.
- **Caution**: `PUT /v1/services/{id}/env-vars` replaces the full set —
  always PUT the complete list, not a diff.
- Public surfaces: `/status` + `/v1/status` (unauthenticated coarse
  rollup), `/console` (session-gated), `https://<service>.onrender.com`.

### First-run bootstrap

1. Set `PLANE_BOOTSTRAP_TOKEN` (guards `POST /v1/auth/bootstrap` + the `X-Admin-Token` machine path) and `PLANE_DSN` (Postgres; default is local SQLite at `PLANE_SQLITE_PATH`).
2. `POST /v1/auth/bootstrap` with `X-Admin-Token` — creates the first Owner and returns a copy-once `ans_op_` secret. **Single-use**: a second call fails once any operator exists.
3. `POST /v1/auth/login` → `POST /v1/auth/rotate` — the bootstrap credential is `must_rotate`-gated; nothing else works until rotated. Mint further operators from the console **Team** view or `POST /v1/auth/users` (owner only).

### Post-deploy smoke checklist

Run after every deploy or upgrade. Each step is a one-line curl; the whole
sequence takes under five minutes and was validated against
`control-plane/docker-compose.yml` (plane + Postgres, image built from
`control-plane/Dockerfile`, uid 10001).

1. **Image + process** — container runs non-root and health-gates:
   `docker exec <plane> id -u` → `10001`; `docker compose ps` → `healthy`.
2. **Liveness + store** — `GET /v1/health` → `200 {"status":"ok","store":"PostgresPlaneStore"}`.
   A `503` here means the DB, not the process (see Playbook on `degraded`).
3. **Bootstrap (first deploy only)** — `POST /v1/auth/bootstrap` with
   `X-Admin-Token: $PLANE_BOOTSTRAP_TOKEN` → `200` + copy-once `ans_op_`
   secret. A `409 BOOTSTRAP_ALREADY_USED` on later deploys is correct.
4. **Login + rotate** — `POST /v1/auth/login` (email + `secret`) → session
   cookie; `POST /v1/auth/rotate` → new secret. Until rotation, all data
   endpoints return `403 PASSWORD_ROTATION_REQUIRED` — expected, not a fault.
5. **Authenticated reads** — with the session cookie: `GET /v1/orgs`,
   `/v1/clusters`, `/v1/audit`, `/v1/alerts` → `200` (empty collections are
   fine on a fresh deploy).
6. **Console** — `GET /console` → `200` anonymous and session-scoped.
7. **Expected denials** — the same reads without a cookie return `401`;
   probes against clusters with no grant return `403`. Treat non-401/403
   anomalies as findings.

### Operator incidents

- **Locked out**: five failed logins lock the account 15 min (`AUTH_LOCKED`, `429`). There is no unlock endpoint — the lockout row expires; an owner can `POST /v1/auth/users/{id}/logout-all` to force re-login.
- **Lost credential**: owner mints a fresh credential via `POST /v1/auth/users` — minted secrets are `must_rotate` on first login; prior sessions die on rotation.
- **Departing operator**: `POST /v1/auth/users/{id}/disable` — kills all sessions immediately. Role changes and rotation also revoke sessions (T-16).

### Ingestion triage

- **Quarantine**: events arrive `PENDING` and stay invisible to `/v1/records` until terminal; `PENDING` older than `PLANE_QUARANTINE_SECONDS` (default 300) counts into `pending_quarantined` per cluster. `GET /v1/quarantine?org_id=` lists the held events — a growing count means upstream sends never reach `COMMIT_CONFIRMED` (agent crash mid-request or outbox stall).
- **Gap markers**: `gap_markers > 0` on a cluster means the SDK's egress buffer overflowed (stop-new) — records were dropped upstream and a `gap.marker` event marks the window for billing reconciliation.
- **Key rotation**: `POST /v1/keys` mints a copy-once `ans_ing_` org key; `DELETE /v1/keys/{key_id}` revokes. Every mutation lands in `operator_audit` — read it via `GET /v1/audit` or the console Audit view.

### Pull / actuate operations

- `PLANE_PULL_MASTER_KEY` (urlsafe-b64 32B) is required before any `POST /v1/pull/clusters` or actuate grant — credentials are AES-256-GCM sealed with it; `503 PULL_SECRETS_UNAVAILABLE` means it isn't set. Rotating it requires re-registering credentials.
- Pull kill switch: `POST /v1/pull/clusters/{id}/suspend` stops polling; actuate kill switch: `DELETE /v1/actuate/grants/{grant_id}` revokes the grant **and** its stored credential.
- A TLS-terminating proxy must forward `X-Forwarded-Proto` correctly or session cookies downgrade off `Secure` (ADR-013).

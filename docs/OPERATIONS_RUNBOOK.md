# Operations Runbook: AgentNativeSDK v0.3.0

Production deployment, progressive rollout, store sizing, Prometheus scraping, incident playbooks, and SLI alerting guidance for platform and SRE teams operating `AgentNativeSDK` (Python and TypeScript).

---

## 1. Progressive Rollout (`AGENT_SDK_MODE`)

When onboarding an existing FastAPI service (`sdk.import_openapi_routes()`) or TypeScript Fetch gateway (`registry.createFetchHandler()`), roll out governance in two stages using the `AGENT_SDK_MODE` environment variable or constructor `mode` parameter:

### Stage 1: Observation Only (`AGENT_SDK_MODE=shadow`)
1. Deploy with `AGENT_SDK_MODE=shadow` and configure `api_keys` if external agents connect directly.
2. In `shadow` mode, `AgentNativeSDK` matches routes, extracts W3C `traceparent` IDs, records action latencies, and logs structured JSON events without rejecting live mutations on missing `X-Dry-Run` previews (`428`) or idempotency conflicts (`409`).
3. Poll `GET /mcp/diagnostics` (`X-Org-Id: <tenant>`), scrape `GET /mcp/metrics`, and inspect `agent_native_sdk` logs over 24-48 hours to verify:
   - Registered tool coverage in `GET /mcp/tools.json` and `GET /llms.txt`.
   - Zero `500` errors in `snapshot_fn` or `dry_run_fn` hooks.
   - Expected `X-Org-Id` header propagation from upstream API gateways or MCP clients.

### Stage 2: Full Governance (`AGENT_SDK_MODE=enforcing`)
1. Switch `AGENT_SDK_MODE=enforcing` (the default).
2. Verify that destructive routes (`require_dry_run=True`) enforce HTTP `428 DRY_RUN_REQUIRED` prior to preview, `Idempotency-Key` replays return `X-Idempotent-Replay: true`, and `GET /mcp/console` displays active records with sensitive fields redacted.

### Emergency Bypass Kill-Switch (`AGENT_SDK_MODE=disabled`)
- If an incident requires bypassing SDK action interception immediately without removing `@agent_action` decorators or code changes, set `AGENT_SDK_MODE=disabled` and restart/reload workers.
- While `disabled`, matched application routes pass straight through to host handlers with zero store writes, while `/llms.txt`, `/mcp/diagnostics`, and `/mcp/metrics` remain reachable for health checks.

---

## 2. Storage Sizing, Backup & Multi-Worker Topology

### Pluggable `IdempotencyStore` Backends
- **`SQLiteIdempotencyStore` (Default Persistent Single-Host Store):** Initializes connections with `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=1000`, and `PRAGMA user_version = 2`.
- **`InMemoryIdempotencyStore` (Stateless Edge & Ephemeral Workers):** Bounds memory via `max_records=5000` and `max_approvals=5000` with `lease_token` fencing and monotonic LIFO `seq` counters. Suitable for ephemeral previews, edge functions, and test suites where cross-restart durability is not required.
- **Custom Multi-Pod Stores (`@runtime_checkable IdempotencyStore`):** Implement the 14-method `IdempotencyStore` protocol over PostgreSQL or Redis (`AgentNativeSDK(store=custom_store)`) for horizontally scaled Kubernetes or Cloud Run clusters.

### SQLite WAL Disk Sizing Formula
- Each `agent_idempotency_records` row stores canonical JSON payloads, `pre_state_snapshot`, response headers, and base64 raw response bytes (`~2 KB` to `8 KB` per mutating action for typical B2B SaaS JSON payloads).
- `1,000,000` committed mutations consume approximately `2 GB` to `8 GB` on disk, plus transient `-wal` file growth (`~4 MB` to `64 MB` between automatic SQLite WAL checkpoints).
- Expired `agent_dry_run_approvals` (`dry_run_ttl_seconds=900.0`) and abandoned `IN_FLIGHT` rows (`in_flight_ttl_seconds=60.0`) are pruned automatically every `60` seconds during write transactions.
- Provision persistent SSD/NVMe storage (`AGENT_SDK_DB_PATH=/data/idempotency.db`) with at least `3x` expected retention capacity so online backups and `VACUUM` operations have headroom.

### Online Hot Backup
Never copy `idempotency.db` with `cp` or `rsync` while workers are writing, as copying without the `-wal` / `-shm` state can produce a torn database image. Use SQLite's online `.backup` API, which safely acquires shared read snapshots without blocking live WAL readers:

```bash
sqlite3 /var/lib/agent-native-sdk/idempotency.db \
  ".backup '/backups/idempotency-$(date +%F).db'"
```

### Restore Verification
Test backup artifacts regularly before archiving to object storage:

```bash
BACKUP_FILE="/backups/idempotency-$(date +%F).db"

# 1. Verify B-tree and page integrity (must output: ok)
sqlite3 "$BACKUP_FILE" "PRAGMA integrity_check;"

# 2. Confirm v2 multi-tenant schema version (must output: 2)
sqlite3 "$BACKUP_FILE" "PRAGMA user_version;"

# 3. Inspect active vs rolled-back record counts per tenant
sqlite3 "$BACKUP_FILE" \
  "SELECT org_id, status, rolled_back, COUNT(*) FROM agent_idempotency_records GROUP BY 1, 2, 3;"
```

### Multi-Worker Guidelines
- **Supported Single-Host Topology:** Multiple Uvicorn/Gunicorn workers (`uvicorn app:app --workers 4`) on the **same Linux/macOS host** or sharing a **single-pod ReadWriteOnce block volume** coordinate safely via SQLite WAL + `BEGIN IMMEDIATE` + `uuid4` `lease_token` fencing.
- **Prohibited Filesystems:** Do **not** place `db_path` on NFSv3, SMB, EFS, or object-store FUSE mounts, where advisory POSIX byte-range locks (`fcntl`) are unreliable and can corrupt WAL shared-memory (`-shm`) indexes.
- **Multi-Pod Kubernetes / Cloud Run:** Run `1` replica per PVC with vertical CPU scaling, or supply a shared `PostgresIdempotencyStore` / `RedisIdempotencyStore` implementing `IdempotencyStore` ([TODOS.md](../TODOS.md)).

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
2. Correlate structured application logs on `org_id` and `action_name` to check whether the downstream FastAPI handler is hung on an un-timed-out external HTTP/database call.
3. **Do not manually delete rows from SQLite while workers are live.** Once `time.time() >= expires_at` (`60.0s` default), the next retry with `(org_id, idempotency_key)` automatically reclaims the expired reservation with a fresh `uuid4` `lease_token`.
4. Even if the stalled original worker wakes up after `60.0s`, its `WHERE lease_token = ?` SQL predicate will match `0` rows and fail closed without overwriting the reclaimed execution.
5. Prevention: always configure explicit socket timeouts (`<= 30s`) on downstream database and HTTP clients inside `@agent_action` handlers so handler execution stays well under `in_flight_ttl_seconds`.

---

### Playbook 3: Zero-Downtime Rotation of Compromised Tenant `api_keys`

**Symptom:** A tenant's API credential (`Authorization: Bearer` / `X-API-Key`) is suspected leaked in client logs or third-party agent configuration.

**Resolution Steps:**
1. **Mint a replacement 256-bit token:**
   ```bash
   python3 -c "import secrets; print('ansdk_live_' + secrets.token_urlsafe(32))"
   ```
2. **Stage dual keys (if performing graceful rotation) or revoke immediately (if active abuse is confirmed):**
   - *Active abuse:* Replace the compromised key entry in your secret manager (`api_keys={"<new_token>": "org_acme"}`) and roll gateway pods/workers immediately. Unauthenticated calls with the old token will immediately fail with `401 AUTHENTICATION_REQUIRED`.
   - *Graceful rotation:* Map both tokens to the same `org_id` (`api_keys={"<old_token>": "org_acme", "<new_token>": "org_acme"}`), update the tenant's MCP/agent runtime with `<new_token>`, then remove `<old_token>` and reload.
3. **Forensic audit & compensating undo:**
   - Query `GET /mcp/records` (`X-Org-Id: org_acme`) and SIEM logs (`org_id="org_acme"`) across the exposure window.
   - Preview affected transactions via `GET /mcp/transactions/{transaction_id}/preview-rollback` and trigger LIFO state restoration via `POST /mcp/transactions/{transaction_id}/rollback` or `POST /mcp/rollback/{idempotency_key}`.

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
- **Multi-Worker Note:** Token buckets in `TenantRateLimiter` are maintained in-process per gateway worker (`max_orgs=2000` FIFO). Divide your cluster-wide tenant RPS target by the number of worker processes (`uvicorn --workers N`).

**Resolution & Backoff Verification:**
1. Inspect `agent_sdk_rate_limited_total{org_id="org_acme"}` on `GET /mcp/metrics` to confirm the surge is isolated to one tenant while co-hosted orgs remain unaffected (`0` `429` responses).
2. Check structured logs for repeated `422 SCHEMA_VALIDATION_FAILED` or `409 IDEMPOTENCY_KEY_PAYLOAD_MISMATCH` responses preceding the `429` burst; a broken prompt template ignoring `field_hints` is the most common root cause of tight agent loops.
3. Verify the calling agent runtime honors the `Retry-After` HTTP header (exponential backoff with jitter) and **reuses the identical `Idempotency-Key`** across `429` retries so previously committed calls replay cleanly without duplicate writes.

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
3. Confirm `irreversible_actions` is `[]` (any action listed in `irreversible_actions` was registered without a `rollback_fn` and will require manual domain remediation) and verify `steps` appear in the expected LIFO (`seq DESC`) order.
4. Execute the live compensating rollback:
   ```bash
   curl -sS -X POST "$BASE_URL/mcp/transactions/tx_crm_batch_42/rollback" \
     -H "Authorization: Bearer $TENANT_API_KEY" \
     -H "X-Org-Id: org_acme"
   ```

---

## 4. Prometheus Scraping, SLIs & Alerting Thresholds

### Prometheus Scrape Configuration (`/mcp/metrics`)

`GET /mcp/metrics` exposes OpenMetrics / Prometheus text format (`text/plain; version=0.0.4; charset=utf-8`). When `api_keys` is enabled on the gateway, mount a dedicated read-only monitoring key in Prometheus:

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

Ingest structured JSON logs (`agent_native_sdk`), scrape `GET /mcp/metrics`, and poll `GET /mcp/diagnostics` to enforce these production SLIs:

| SLI Metric | Source | Target Objective | Warning Threshold | Page / Critical Threshold |
| :--- | :--- | :---: | :---: | :---: |
| **Gateway Overhead Latency (`latency_ms` p95)** | Structured JSON logs (`mode="dry_run"` / `mode="replay"`) | `< 5.0 ms` | `>= 5.0 ms` for `5m` | `>= 15.0 ms` for `5m` (check SQLite disk IOPS / `busy_timeout` contention) |
| **SDK Internal `500` Error Rate** | Logs where `error_code` in `DRY_RUN_FAILED`, `SNAPSHOT_FAILED`, `INTERNAL_ACTION_ERROR`, or `status == "partial_failure"` | `0.0%` | Any single `partial_failure` event | `> 0.0%` sustained over `2m` |
| **Auth / Tenant Spoof Rejections (`401` / `403`)** | Logs / HTTP ingress metrics (`AUTHENTICATION_REQUIRED`, `TENANT_MISMATCH`) | Baseline `0` for configured agents | `>= 10 / min` (`401` credential misconfig) | Any `403 TENANT_MISMATCH` spike (potential cross-tenant probing) |
| **Self-Healing Recovery Ratio** | `/mcp/metrics` (`agent_sdk_self_healed_total` / `agent_sdk_validation_errors_total`) or `/mcp/diagnostics` | `>= 85.0%` | `< 70.0%` over `1h` | `< 50.0%` over `1h` (inspect schema changes or broken `retry_example`) |
| **Tenant Rate-Limit Saturation (`429`)** | `/mcp/metrics`: `rate(agent_sdk_rate_limited_total[5m])` | `0.0 / s` steady state | `>= 1.0 / s` for `5m` | `>= 10.0 / s` for `5m` (runaway agent retry loop; apply Playbook 4) |
| **Payload Rejection Rate (`413`)** | Logs where `error_code == "PAYLOAD_TOO_LARGE"` | `< 0.1%` | `>= 5 / min` | `>= 50 / min` (abusive client or undersized `max_body_bytes`) |

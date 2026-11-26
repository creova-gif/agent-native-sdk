# Operations Runbook: AgentNativeSDK v0.2.0

Production deployment, progressive rollout, SQLite WAL maintenance, incident playbooks, and SLI alerting guidance for platform and SRE teams operating `AgentNativeSDK`.

---

## 1. Progressive Rollout (`AGENT_SDK_MODE`)

When onboarding an existing FastAPI service (especially via `sdk.import_openapi_routes()`), roll out governance in two stages using the `AGENT_SDK_MODE` environment variable or `AgentNativeSDK(mode=...)` parameter:

### Stage 1: Observation Only (`AGENT_SDK_MODE=shadow`)
1. Deploy with `AGENT_SDK_MODE=shadow` and configure `api_keys` if external agents connect directly.
2. In `shadow` mode, `AgentNativeSDK` matches routes, extracts W3C `traceparent` IDs, records action latencies, and logs structured JSON events without rejecting live mutations on missing `X-Dry-Run` previews (`428`) or idempotency conflicts (`409`).
3. Poll `GET /mcp/diagnostics` (`X-Org-Id: <tenant>`) and inspect `agent_native_sdk` logs over 24-48 hours to verify:
   - Registered tool coverage in `GET /mcp/tools.json` and `GET /llms.txt`.
   - Zero `500` errors in `snapshot_fn` or `dry_run_fn` hooks.
   - Expected `X-Org-Id` header propagation from upstream API gateways or MCP clients.

### Stage 2: Full Governance (`AGENT_SDK_MODE=enforcing`)
1. Switch `AGENT_SDK_MODE=enforcing` (the default).
2. Verify that destructive routes (`require_dry_run=True`) enforce HTTP `428 DRY_RUN_REQUIRED` prior to preview, `Idempotency-Key` replays return `X-Idempotent-Replay: true`, and `GET /mcp/console` displays active records with sensitive fields redacted.

### Emergency Bypass Kill-Switch (`AGENT_SDK_MODE=disabled`)
- If an incident requires bypassing SDK action interception immediately without removing `@agent_action` decorators or code changes, set `AGENT_SDK_MODE=disabled` and restart/reload workers.
- While `disabled`, matched application routes pass straight through to FastAPI handlers with zero SQLite writes, while `/llms.txt` and `/mcp/diagnostics` remain reachable for health checks.

---

## 2. SQLite WAL Production Sizing, Backup & Multi-Worker Topology

### Storage Sizing & Pragmas
`SQLiteIdempotencyStore` initializes connections with:
- `PRAGMA journal_mode=WAL`
- `PRAGMA synchronous=NORMAL`
- `PRAGMA busy_timeout=1000`
- `PRAGMA user_version = 2`

**Disk Sizing Formula:**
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
- **Multi-Pod Kubernetes / Cloud Run:** Run `1` replica per PVC with vertical CPU scaling in v0.2.x, or adopt the Phase 2 `PostgresIdempotencyStore` / `RedisIdempotencyStore` adapter tracked in [TODOS.md](../TODOS.md).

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
2. Inspect remaining uncompensated steps for the tenant via `GET /mcp/records` (`X-Org-Id: <org_id>`) or `/mcp/console`.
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
   - For any unauthorized mutating `transaction_id` or `idempotency_key`, trigger immediate LIFO state restoration via `POST /mcp/transactions/{transaction_id}/rollback` or `POST /mcp/rollback/{idempotency_key}`.

---

## 4. Service Level Indicators (SLIs) & Alerting Thresholds

Ingest structured JSON logs emitted by logger `agent_native_sdk` and poll `GET /mcp/diagnostics` to enforce these production SLIs:

| SLI Metric | Source | Target Objective | Warning Threshold | Page / Critical Threshold |
| :--- | :--- | :---: | :---: | :---: |
| **Gateway Overhead Latency (`latency_ms` p95)** | Structured JSON logs (`mode="dry_run"` / `mode="replay"`) | `< 5.0 ms` | `>= 5.0 ms` for `5m` | `>= 15.0 ms` for `5m` (check SQLite disk IOPS / `busy_timeout` contention) |
| **SDK Internal `500` Error Rate** | Logs where `error_code` in `DRY_RUN_FAILED`, `SNAPSHOT_FAILED`, `INTERNAL_ACTION_ERROR`, or `status == "partial_failure"` | `0.0%` | Any single `partial_failure` event | `> 0.0%` sustained over `2m` |
| **Auth / Tenant Spoof Rejections (`401` / `403`)** | Logs / HTTP ingress metrics (`AUTHENTICATION_REQUIRED`, `TENANT_MISMATCH`) | Baseline `0` for configured agents | `>= 10 / min` (`401` credential misconfig) | Any `403 TENANT_MISMATCH` spike (potential cross-tenant probing) |
| **Self-Healing Recovery Ratio** | `GET /mcp/diagnostics`: `self_healed_count / validation_errors` | `>= 85.0%` | `< 70.0%` over `1h` | `< 50.0%` over `1h` (inspect schema changes or broken `retry_example`) |
| **Payload Rejection Rate (`413`)** | Logs where `error_code == "PAYLOAD_TOO_LARGE"` | `< 0.1%` | `>= 5 / min` | `>= 50 / min` (abusive client or undersized `max_body_bytes`) |

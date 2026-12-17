# ADR-017: Alert derivation, webhook delivery, and org-scoped deletion

**Status:** Accepted (2026-12-16)

## Context

Spec §5.3 defines the alert triage surface: alerts are *derived* from
plane data (not emitted by SDKs), each maps to a console deep-link, and
triaged alerts persist open → acked. §7.3 defines outbound webhook
delivery to operator-configured destinations with SSRF rules.
§4.11/§7.2 define the Settings view including the danger-zone tenant
deletion.

Three design questions:

1. **Where do alerts come from?** The wire carries no `alert.*` kinds
   and the spec's honesty rule forbids synthetic events — so alerts
   must be *derived* at the plane from data it already provably has.
2. **Push vs pull delivery?** Webhooks are outbound HTTP with bounded
   retry — fire-and-forget from the request path vs a background
   worker.
3. **Tenant deletion scope?** §7.2 specifies soft-delete + erasure
   receipts. The plane's tables are org-keyed but several are
   tenant-global (operators, sessions, pull infrastructure).

## Decision

### Alerts are derived rows, not wire kinds

`alerts.evaluate_alerts` folds existing plane data into `alerts`
table rows with a structural `dedup_key`
(`condition:cluster:org`) — the upsert returns `None` for an
already-open dedup key, so re-evaluation is idempotent and free of
synthetic duplicates. Conditions implemented (all honest
derivations over stored data):

- `gap_marker` / `quarantine_backlog` — per cluster, from
  `list_clusters` counters (→ `egress`)
- `approval_ttl` — a `pending` approval inside 120 s of expiry
  (→ `approvals`)
- `pull_loss` — pull cluster not `active` or carrying `last_error`
  (→ `cluster`)
- `stale_cluster` — last event older than one hour, or a registered
  cluster that never reported (→ `cluster`)
- `billing_failure` — billing webhook `event_type` containing
  `failed` within 24 h (→ `billing`)

Each row stamps `deep_link` from the §5.3 condition→surface table —
the console renders the triage list and routes clicks to the named
view. The spec's `delegation_*` conditions are skipped deliberately:
no `delegation` wire kinds exist, and inventing them would violate
the honest-derivation rule.

**Evaluation timing:** `evaluate_alerts` runs synchronously inside
`POST /v1/ingest/events` after the batch lands (freshness on the
write side) and again inside `GET /v1/alerts` (freshness for
time-derived conditions like TTL/staleness that decay while nothing
is ingesting). Both calls are cheap `SELECT`s + dedup'd upserts;
no background scheduler is needed for correctness.

### Delivery is fire-and-forget, re-resolved at send

`Alerter` follows the `PullPoller`/`Actuator` lazy-client pattern:
one shared `httpx.AsyncClient` on `app.state`, closed in lifespan.
Delivery is spawned as an `asyncio` task from the read path — the
triage response never blocks on a webhook.

- **Bounded retry:** 3 attempts per destination with exponential
  backoff (1 s, 2 s); a response `< 500` is terminal, 5xx/network
  errors retry.
- **Dedup is structural:** `delivered_at` stamps after the
  destination loop; undelivered open alerts are picked up on the
  next evaluation.
- **SSRF (§7.3):** `validate_webhook_url` at registration requires
  https, resolves the host, and rejects RFC1918/loopback/link-local/
  multicast/unspecified/reserved targets (`SSRF_BLOCKED` 422).
  `_blocked_at_send` re-resolves DNS at send time as a rebind
  defense — a destination that resolved publicly at registration but
  rebinds to an internal address is skipped, not delivered.
  `ALLOW_PRIVATE_WEBHOOKS=true` bypasses both gates for
  customer-VPC self-hosts, documented as an operator opt-in.

### Deletion is org-scoped erasure with an audit receipt

`POST /v1/admin/delete-org-data` (owner-only, `require_owner`)
requires `confirm` to equal the org id — the standard type-to-confirm
danger-zone pattern. `store.delete_org_data` runs in one transaction:
it collects `cred_id`s from the org's `pull_clusters` +
`actuate_grants` rows, deletes the matching `pull_credentials`
(encrypted secrets — erased first so no orphaned ciphertext secrets
survive their registrations), then deletes the org's rows from
`ingest_events`, `org_keys`, `pull_clusters`, `actuate_grants`, and
`alerts`, and finally writes a `tenant.delete` receipt into
`operator_audit` carrying the per-table counts.

Alert erasure has one subtlety: cluster-derived alerts
(`gap_marker`, `quarantine_backlog`, `stale_cluster`) carry
`org_id NULL` because `list_clusters` aggregates across orgs —
`cluster_id` is user-chosen and not org-unique. The delete collects
the org's `cluster_id`s from `ingest_events` *before* erasing it,
then removes `alerts` where `org_id = ?` plus NULL-org rows whose
`cluster_id` matches. Edge case accepted: if another org reports
the same `cluster_id`, its alert row is deleted too — the next
evaluation re-fires it while the condition still holds, so the
blast radius is a transient missed row, not stale data pointing at
erased events.

Tenant-global rows are out of scope by design: `operators`/`sessions`
(they authenticate operators, not orgs), `alert_destinations`
(operator-configured, not org-owned), `licenses`/`billing_events`
(financial records — Stripe webhook receipts have no `org_id`
column; erasing them would destroy the audit trail the license
itself depends on).

**Documented gap vs §7.2:** the spec's full contract is *soft-delete
then erasure* — a tombstone period in which the org is disabled but
recoverable, then a separate erase step. This implementation is a
single irreversible hard delete. The type-to-confirm gate +
audit receipt cover the operator-safety intent; the recovery window
is the missing piece. Closing it needs a `deleted_at` tombstone
column on org-scoped tables plus a reap job — deferred, recorded
here so the divergence is explicit, not silent.

## Consequences

- Alert truthfulness matches the wire's: an alert can only assert
  what the plane provably observed. The flip side — a cluster that
  stops shipping produces `stale_cluster`, not silence.
- `GET /v1/alerts` has a side effect (evaluate + spawn delivery).
  It's idempotent (dedup keys, `delivered_at`) but not pure — reads
  trigger writes. Acceptable here because evaluation is the
  derivation step, and delivery is best-effort by contract.
- SSRF is defended twice (registration + send), but a determined
  operator can set `ALLOW_PRIVATE_WEBHOOKS=true` — by design; the
  env var is the documented boundary, not a secret.
- Webhook delivery is at-most-once-per-destination per alert row,
  with no dead-letter queue. After 3 attempts the alert is marked
  delivered regardless — bounded retry is the spec'd contract; a
  durable retry queue would be a different product decision.
- The org-deletion gap means there is no recovery window: a
  confirmed delete is immediately irreversible. All org-scoped
  secrets and registrations go together, so nothing authenticates
  as that org afterward — but an operator mistake is permanent.

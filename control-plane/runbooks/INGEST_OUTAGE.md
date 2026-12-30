# Runbook — Ingest outage (>15 min)

Trigger: `ingest_lag` / `pending_quarantined` growth alert, or `/v1/records`
staleness >15 min for an org that normally produces traffic. Spec §7.8:
customer notification required once outage exceeds 15 min.

## 1. Confirm (2 min)

    curl -s -b session.jar $PLANE/v1/health          # store degraded? -> DB runbook
    curl -s -b session.jar "$PLANE/v1/clusters?org_id=<org>"   # last_event_at, stale flags
    curl -s -b session.jar "$PLANE/v1/quarantine?org_id=<org>" # growing = upstream stall

Check whether the plane is unreachable (all clusters stale at once) or one
customer's egress stopped (single org stale).

## 2. Mitigate

- Plane-side store degraded (`/v1/health` 503): restart `plane` service;
  Postgres down → fail per deployment runbook. Ingest buffers in each SDK's
  `egress_db_path` up to its cap; beyond that, `gap.marker` events disclose
  the loss window — no silent gaps.
- Customer-side egress stopped: the SDK buffer is saturated. Have the
  customer check host app logs for `agent_native_sdk` egress errors and
  confirm `X-Ingest-Key` validity (`GET /v1/keys` — revoked keys show
  `revoked_at`).
- Single bad event poisoning quarantine: inspect `GET /v1/quarantine`
  detail; terminal states resume flow automatically — do not hand-delete.

## 3. Notify (>15 min — mandatory)

- List affected orgs: `GET /v1/orgs` crossed with stale clusters.
- Send `NOTIFY_INGEST_OUTAGE.md` to each affected org's operator contact.
- Post to every enabled alert destination (they already carry the firing
  alert; the email adds impact + ETA context).

## 4. Recover + verify

- Watch `pending_quarantined` drain to 0 and `gap_markers` settle.
- Confirm `last_event_at` advancing per cluster.
- Send resolution notice (same template, RESOLVED section).
- Billing: gap-marker windows are excluded from metered counts — verify
  `GET /v1/billing/reconciliation?org_id=` shows the disclosed gap, not an
  under-count.

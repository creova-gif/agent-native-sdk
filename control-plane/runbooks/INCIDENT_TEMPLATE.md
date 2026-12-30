# Incident Runbook — <incident name>

> Template. Copy this file, fill every bracketed field, and keep it with the
> post-incident record. Delete sections that do not apply.

- **Incident ID**: INC-<yyyymmdd>-<nn>
- **Severity**: SEV1 (service down / data loss) | SEV2 (degraded core path) | SEV3 (partial / workaround exists) | SEV4 (cosmetic)
- **Declared at**: <UTC> by <operator>
- **Status**: investigating / mitigating / monitoring / resolved
- **Incident commander**: <name>
- **Affected scope**: orgs [<list>] / clusters [<list>] / all tenants

## Detection
- Alert condition: <alert_id / condition / fired_at from GET /v1/alerts>
- First symptom: <UTC>
- Detection source: [ ] alert webhook  [ ] console banner  [ ] customer report  [ ] probe

## Impact
- Ingest: [ ] delayed  [ ] dropped (gap markers)  [ ] stopped
- Records /v1/records: [ ] stale since <UTC>  [ ] current
- Actuate / pull: [ ] suspended  [ ] running
- Billing reconciliation: [ ] under-count suspected  [ ] clean

## Timeline (UTC, append-only)
| time | event / action / result |
|------|--------------------------|
|      |                          |

## Mitigation applied
- <actions taken, config changes, restarts>

## Customer communication
- [ ] Affected orgs identified via `GET /v1/orgs` + `GET /v1/alerts?org_id=`
- [ ] Notification sent (template: `NOTIFY_INGEST_OUTAGE.md` /
      `NOTIFY_SECURITY.md`) at <UTC>
- [ ] Follow-up / resolution notice sent at <UTC>

## Resolution
- Resolved at: <UTC>
- Root cause: <one paragraph>
- Data reconciliation needed: [ ] yes — see billing reconciliation  [ ] no
- Follow-ups filed: <issue links>

## Postmortem (SEV1/SEV2 required, within 3 business days)
- What happened / why detection lagged / what made recovery slow
- Action items with owners and due dates

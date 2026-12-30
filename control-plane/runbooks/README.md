# Incident runbook templates (self-host)

Spec §7.8: self-hosted incidents are customer-managed — the plane ships
these templates so the operator's response is pre-written, not improvised.

- `INCIDENT_TEMPLATE.md` — master record: declaration, timeline, comms,
  postmortem. Copy per incident.
- `INGEST_OUTAGE.md` — confirm/mitigate/notify/recover for stalled ingest;
  customer email is mandatory past 15 minutes.
- `SECURITY_INCIDENT.md` — containment for leaked credentials/keys and the
  72-hour DPA disclosure clock.
- `NOTIFY_INGEST_OUTAGE.md`, `NOTIFY_SECURITY.md` — customer-facing email
  templates with the fields the plane can supply (`/v1/alerts`,
  `/v1/quarantine`, `/v1/audit`, `/v1/billing/reconciliation`).

Plane endpoints referenced: `GET /v1/health`, `GET /v1/status` +
`GET /status` (operator status surface), `GET /v1/alerts`,
`POST /v1/alerts/destinations` (`https:` webhook or `mailto:` email via
`PLANE_SMTP_*`),
`GET /v1/quarantine`, `GET /v1/clusters`, `GET /v1/orgs`, `GET /v1/audit`,
`GET /v1/keys`, `POST /v1/keys`, `DELETE /v1/keys/{id}`,
`POST /v1/auth/users/{id}/logout-all|disable`,
`DELETE /v1/actuate/grants/{id}`, `GET /v1/billing/reconciliation`.

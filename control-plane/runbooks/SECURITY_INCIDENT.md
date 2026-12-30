# Runbook — Security incident / disclosure (72h DPA clock)

Trigger: credential leak suspicion, unauthorized session, anomalous
`operator_audit` entries, or upstream breach notice. Spec §7.8: disclosure
per DPA terms **within 72 hours** of confirmation — start the clock at
confirmation, not suspicion.

## 1. Contain (immediately)

- Suspected leaked operator secret: `POST /v1/auth/users/{id}/logout-all`,
  then `POST /v1/auth/users/{id}/disable`; owner mints a replacement
  credential (`must_rotate` on first login).
- Suspected leaked org ingest key: `DELETE /v1/keys/{key_id}` (propagates on
  next ingest attempt), then `POST /v1/keys` for a replacement — the minted
  secret is copy-once.
- `PLANE_BOOTSTRAP_TOKEN` or `PLANE_PULL_MASTER_KEY` compromised: rotate the
  env var and restart; `PULL_MASTER_KEY` rotation forces re-registration of
  pull credentials — schedule it.
- Actuate path implicated: `DELETE /v1/actuate/grants/{grant_id}` revokes
  grant **and** sealed credential.

## 2. Scope

- `GET /v1/audit` — filter by `actor` and window; `operator_audit` is
  append-only, do not edit.
- `GET /v1/alerts` — unacked security-adjacent firings.
- Plane access logs: source IPs on suspicious requests; check
  `X-Forwarded-For` handling at the TLS proxy.

## 3. Disclose (72h clock)

- Draft from `NOTIFY_SECURITY.md`. Include: window of exposure, data classes
  touched (org traffic metadata, operator emails — never secrets), actions
  taken, actions required of the customer (rotate keys, revoke grants).
- File the disclosure with the INCIDENT_TEMPLATE.md record.
- If customer data left the plane, name it exactly — do not soften.

## 4. Post-incident

- Postmortem per template; credential-hygiene action items (rotation cadence,
  token storage, IP allowlists on webhook destinations).

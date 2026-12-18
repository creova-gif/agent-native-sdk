# ADR-024: Actuate credential rotation — overlap window and revoke-all

**Status:** Accepted (2026-12-18)

## Context

§7.4 requires two credential-lifecycle behaviors the grant model lacked:
**scheduled rotation with an overlap window** (in-flight/SDK-side
cutover must never strand a call) and a **rotate-on-leave workflow**
(departing operators' grants revoked in one sweep). Grants previously
supported mint/suspend/resume/revoke only — rotating meant revoking
first and minting blind, a gap where no valid credential exists.

## Decision

- **`POST /v1/actuate/grants/{id}/rotate`** mints a successor grant —
  fresh `ac_*` credential + fresh `ag_*` grant id, same cluster/org/
  allowlist — and stamps `overlap_until = now + overlap_seconds` on the
  old grant. `overlap_seconds = 0` revokes the old grant and credential
  immediately. Rotating anything but a plain-active grant is 409
  (`ACTUATE_GRANT_NOT_ROTATABLE`); double-rotation of a rotating grant
  is refused the same way.
- **Overlap expiry is derived, never scheduled.** `overlap_until` is a
  column, not a job: invoke filters expired-overlap grants at selection
  and `_info` renders them `expired` — the same derivation posture as
  approvals (ADR-016) and dunning (ADR-023). No sweeper exists that
  could miss a row or fire during a partial outage.
- **Successor wins selection.** During overlap both grants are
  invocable, but a grant carrying `overlap_until` loses to any covering
  grant without one — new traffic takes the new credential while the
  old remains valid as a cutover fallback.
- **`POST /v1/actuate/clusters/{id}/grants/revoke-all`** is the
  rotate-on-leave sweep: every non-revoked grant on the cluster is
  revoked together with its credential. Offboarding = revoke-all +
  SDK-side secret rotation + re-mint.
- **Schema:** additive `actuate_grants.overlap_until TEXT` on both
  backends (§7.5 expand-contract — PG `ADD COLUMN IF NOT EXISTS`
  drift line, SQLite `PRAGMA table_info` guard at open).
- **Console:** rotating grants show `rotating out · until <ts>`; plain
  active grants carry a Rotate affordance (new key + overlap form);
  revoke-all sits behind a two-step armed confirm.

## Consequences

- In-flight invokes using the old credential complete — the credential
  row stays decryptable until the grant itself is revoked; overlap
  expiry only removes the grant from selection.
- Expired-overlap credentials are inert (unreachable via invoke) but
  not wiped; revoke-all or a later revoke cleans the row.
- Audit trail gains `actuate.rotate` rows via `set_actuate_overlap`;
  mint/revoke audits ride the existing `put_*`/`set_*` paths.

## Verification

- `test_rotate_mints_successor_and_overlap`,
  `test_rotate_invoke_prefers_successor` (real-wire: a bad successor
  key produces the upstream rejection, proving selection order),
  `test_rotate_zero_overlap_revokes_immediately`,
  `test_overlap_expiry_derived_not_scheduled`,
  `test_rotate_rejects_non_active_grant`,
  `test_revoke_all_is_rotate_on_leave`; the live-PG lane exercises the
  drift ALTER + rotate/revoke-all on real Postgres. Browser-verified:
  rotating-out rows, successor Rotate CTA, armed revoke-all → 0 grants.

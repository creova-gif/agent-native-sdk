# ADR-014: Plane console shell — zero-build single-page surface

- **Status:** Accepted (2026-12-13)
- **Owner:** Justin Mafie

## Context

T11b.5 calls for the plane UI shell over the session-authed
read+actuate paths. Spec §4 inventories eleven views (login, connect
ceremony, fleet health, approvals, cluster detail, records, org keys,
egress, two billing tracks, settings). The first question is delivery
form: a real frontend app (framework, build pipeline, asset hosting)
vs. the pattern the SDK console already proves — a self-contained HTML
page served by the API itself, zero build tooling, strict CSP.

## Decision

**`GET /console` serves a self-contained HTML page** from
`control-plane/src/agent_native_control_plane/console.py` — the same
zero-build pattern as `src/agent_native_sdk/console.py` (WCAG-structured
markup, inline script/style, `default-src 'none'` CSP, `connect-src
'self'`, `frame-ancestors 'none'`, no-store). No bundler, no node, no
static-asset surface.

**The page is a thin client of the JSON API.** It boots against
`GET /v1/auth/me` and renders: the login view (§4.1 — including the
session-expired interstitial and the `AUTH_LOCKED` envelope), the
fleet grid + org rollup (§4.3), the records drill with `since_seq`
paging (§4.6), the org-keys surface with copy-once mint (§4.7), the
forced-rotation gate when `me.must_rotate`, and the empty-fleet connect
panel — the ceremony's key-mint core (§4.2 lite). Role-awareness is
live: auditors see read views only, mutation panels hidden.

**The HTML itself is ungated.** `GET /console` is public — it contains
no data; every byte of plane state flows through the session-authed
JSON endpoints. This keeps the security boundary where it belongs (the
API) and avoids duplicating auth on a static asset.

## Alternatives Considered

- **A framework SPA (React/Svelte + build pipeline).** Rejected for
  now — it adds a toolchain, an asset-serving surface, and dependency
  churn for zero operator-facing capability the JSON API + thin shell
  can't already express. The API contract is the durable artifact;
  if the UI outgrows the shell (live pull status, billing flows,
  approvals actions), the same endpoints back a real frontend.
- **Gate the HTML behind session auth.** Rejected — a 401'd HTML page
  can't render its own login form; the spec's login interstitials
  require the shell to load unauthenticated.

## Consequences & Failure Modes

- Inline `<script>` under `script-src 'unsafe-inline'` is the standing
  SDK-console posture; XSS resistance rests on the strict
  `default-src 'none'` + the typed JSON API returning escaped-safe
  content rendered via `textContent`/escaped templates, not on
  script provenance.
- Approvals queue, egress/buffer, and both billing views (§4.4,
  §4.8–4.10) have no backing API yet — they land with their surfaces,
  not as stub screens.
- The connect ceremony is a lite panel (key mint + config guidance),
  not the full six-step §4.2 flow — the wait-state/first-event payoff
  needs a cluster-liveness signal worth adding when pull telemetry
  lands.

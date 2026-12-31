---
name: AgentNativeSDK
description: Brand Identity Kit (Paper `AgentNativeSDK — Brand Identity Kit`, file 01M95ZN0SSZ4VXXVEXQK9930HZ) — light marketing register + dark product register, amber/preview accent pair
colors:
  # ---- light register (marketing, docs) ----
  bg: "#FFFFFF"
  surface: "#F5F6F7"
  border: "#E2E5E9"
  ink: "#12151A"
  ink-secondary: "#4B525B"
  ink-muted: "#6E7680"
  ink-faint: "#A6ADB6"
  # ---- dark register (product surfaces: console, code panels, CTA band) ----
  bg-dark: "#0D0F12"
  surface-dark: "#16191E"
  surface-alt-dark: "#131B16"
  surface-raised-dark: "#1C2620"
  row-hover-dark: "#18211B"
  border-dark: "#2A2F37"
  border-row-dark: "#1C2620"
  border-strong-dark: "#3A4A40"
  ink-dark: "#E8EAED"
  ink-secondary-dark: "#9AA3AD"
  ink-muted-dark: "#9AA3AD"
  # ---- accent: amber (brand action + committed state) ----
  accent: "#E8930C"
  accent-strong: "#B96F05"
  accent-subtle: "#FBF1DE"
  accent-subtle-hover: "#F5E3C2"
  success-ink: "#166E3C"
  error-ink: "#A93226"
  accent-ink: "#8A5A00"
  on-accent: "#FFFFFF"
  accent-dark: "#F0A93B"
  accent-ink-dark: "#F0A93B"
  # ---- preview: blue (dry-run/preview state; never an action accent) ----
  preview: "#2F6FED"
  preview-strong: "#1E55C4"
  preview-subtle: "#E5EDFB"
  preview-ink: "#1E4FB8"
  on-preview: "#FFFFFF"
  preview-dark: "#6E9BFF"
  preview-ink-dark: "#A5C2FA"
  preview-pill-bg-dark: "#2A1F4D"
  preview-pill-edge-dark: "#4C3A7E"
  # ---- semantic ----
  success: "#1E8E4F"
  success-dark: "#4FBF82"
  error: "#C0392B"
  error-dark: "#E0655C"
  warning: "#B96F05"
  warning-dark: "#F0A93B"
  info: "#2F6FED"
  info-dark: "#6E9BFF"
  # ---- brand mark (stacked gate glyph) ----
  gate-open: "#E5EDFB"
  gate-open-edge: "#2F6FED"
  gate-closed: "#E8930C"
  # ---- panel chrome literals from the kit ----
  window-dot-dark: "#3A4A42"
typography:
  display:
    fontFamily: '"IBM Plex Sans Condensed", "IBM Plex Sans", system-ui, sans-serif'
    note: all headings, nav items, product names, UI prose (light + dark)
  mono:
    fontFamily: '"JetBrains Mono", "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace'
    fontSize: "12px"
    lineHeight: 1.7
    note: all data — ids, commands, diffs, labels, status, eyebrow labels
  body:
    fontFamily: '"IBM Plex Sans Condensed", "IBM Plex Sans", system-ui, sans-serif'
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.55
  hero:
    fontFamily: '"IBM Plex Sans Condensed", sans-serif'
    fontSize: "60px"
    fontWeight: 700
    letterSpacing: "-0.025em"
    lineHeight: 1.02
  hero-mobile:
    fontSize: "40px"
  display-1:
    fontSize: "44px"
    fontWeight: 700
    letterSpacing: "-0.025em"
    lineHeight: 1.08
  display-2:
    fontSize: "40px"
    fontWeight: 700
    letterSpacing: "-0.02em"
    lineHeight: "48px"
  display-3:
    fontSize: "36px"
    fontWeight: 700
    letterSpacing: "-0.02em"
    lineHeight: 1.1
  page-title:
    fontSize: "22px"
    fontWeight: 700
    lineHeight: "28px"
  card-title:
    fontSize: "17px"
    fontWeight: 600
    lineHeight: "22px"
  lead:
    fontSize: "17px"
    lineHeight: 1.55
  eyebrow:
    fontFamily: '"JetBrains Mono", monospace'
    fontSize: "12px"
    letterSpacing: "0.14em"
    textTransform: "uppercase"
    color: "{colors.accent-ink} / {colors.accent-dark}"
  section-label:
    fontFamily: '"JetBrains Mono", monospace'
    fontSize: "10px"
    letterSpacing: "0.12em"
    textTransform: "uppercase"
    color: "{colors.ink-muted-dark}"
  ui-small:
    fontSize: "13px"
  mono-sm:
    fontSize: "11px"
    lineHeight: "14px"
  code-block:
    fontSize: "12.5px"
    lineHeight: 1.9
  text-11:
    fontSize: "11px"
  text-12:
    fontSize: "12px"
  text-12-5:
    fontSize: "12.5px"
  text-13:
    fontSize: "13px"
  text-14:
    fontSize: "14px"
  text-15:
    fontSize: "15px"
  text-16:
    fontSize: "16px"
  text-17:
    fontSize: "17px"
  text-20:
    fontSize: "20px"
  text-22:
    fontSize: "22px"
  display-mobile-xs:
    fontSize: "26px"
  display-mobile-sm:
    fontSize: "28px"
  display-mobile-md:
    fontSize: "30px"
  display-36:
    fontSize: "36px"
  display-40:
    fontSize: "40px"
  display-44:
    fontSize: "44px"
  display-60:
    fontSize: "60px"
rounded:
  xs: "4px"
  sm: "6px"
  sm8: "8px"
  md: "10px"
  lg: "16px"
  xl: "18px"
  card: "14px"
  band: "20px"
  pill: "999px"
spacing:
  s1: "4px"
  s2: "8px"
  s3: "12px"
  s4: "16px"
  s6: "24px"
  s8: "32px"
  s12: "48px"
  s16: "64px"
  page-pad: "64px"
  card-pad: "24px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.md}"
    typography: mono
    padding: "14px 24px"
  button-secondary:
    backgroundColor: "{colors.accent-subtle}"
    textColor: "{colors.accent-ink}"
    rounded: "{rounded.md}"
    typography: mono
    padding: "14px 24px"
  button-ghost-dark:
    backgroundColor: "transparent"
    textColor: "{colors.ink-secondary-dark}"
    border: "1px solid {colors.border-strong-dark}"
    rounded: "{rounded.md}"
    typography: mono
    padding: "12px 22px"
  card-light:
    backgroundColor: "{colors.surface}"
    border: "1px solid {colors.border}"
    rounded: "{rounded.card}"
    padding: "24px"
  card-dark:
    backgroundColor: "{colors.surface-alt-dark}"
    border: "1px solid {colors.border-dark}"
    rounded: "12px"
  panel-dark:
    backgroundColor: "{colors.bg-dark}"
    border: "1px solid {colors.border-dark}"
    rounded: "{rounded.lg}"
    note: code panels get radius 16-18px; window chrome row carries three window-dot-dark dots + mono caption
  pill:
    rounded: "{rounded.pill}"
    typography: mono
    fontSize: "11px"
    fontWeight: 600
  numbered-dot:
    rounded: "{rounded.pill}"
    size: "24px"
    typography: mono
    note: step markers cycle accent → preview → accent → ink
---

# DESIGN — AgentNativeSDK

Architecture source of truth for the SDK core. For wire contracts see
`docs/API_REFERENCE.md`; for decisions see `docs/adr/`; for competitive
positioning see `docs/strategy/moat-register.yaml`.

## Layers

```
@agent_action / import_openapi_routes        (decorators.py, openapi.py)
        │  builds ActionSpec registry
        ▼
AgentNativeSDK.mount(app)                    (sdk.py)
        │  middleware pipeline + exception handlers
        │  route registry (_match_action, O(1) static / converter regex)
        ▼
routes/                                      (routes/ package, ADR-006)
  ├─ helpers.py    pipeline helpers: validation, error builders,
  │                replay-header allowlist, rate-limit builders
  └─ endpoints.py  14 governance endpoints (/llms.txt, /mcp/*)
        │  thin bound-method delegations in sdk.py preserve FastAPI
        │  signature resolution (partial() breaks forward-ref globals)
        ▼
Execution engine (sdk.py, private)
  dry-run preview → single-use approval → idempotency reservation
  (lease_token fencing) → downstream dispatch → snapshot → commit
  → LIFO compensating rollback (preview / by-key / by-transaction / all)
        │
        ▼
IdempotencyStore protocol (store.py)
  SQLite (WAL) · InMemory (FIFO-bounded) · Postgres · Redis
  (+ executor-wrapped async adapters planned, D23/T6)
```

## Cross-cutting surfaces

- **AuthN/Z:** `security.py` (API keys, constant-time compare, tenant
  mismatch), `jwt_auth.py` + `jwks.py` (JWT verify, remote JWKS with
  streamed 256KB cap + DNS-rebind-pinned fetch). TS parity in
  `typescript/src/`.
- **Agent-ready errors:** `errors.py` `apply_error_contract` — every 4xx/5xx
  carries `fix`, `hint`, `retryable`, `retry_after_seconds`, evidence-based
  `side_effects`, `trace_id`/`request_id`; rollback `partial_failure` carries
  structured `failed_steps`/`completed_steps`.
- **Reversibility contract:** `ActionSpec.reversibility`
  (`reversible|compensatable|irreversible`), `rollback_confidence`,
  `external_side_effect` — surfaced in dry-run previews, manifests,
  diagnostics `actions_by_reversibility`, console rows.
- **Telemetry:** `telemetry.py` — per-org metrics, traceparent extraction,
  self-heal counters (4xx→2xx same-trace), Prometheus 0.0.4 endpoint,
  bounded FIFO org map.
- **Governance reads:** `console.py` builders + `sdk.py` endpoints —
  records, approvals, diagnostics, metrics; redaction by default.
- **MCP surface:** `rpc.py` JSON-RPC 2.0 (`tools/list`, `tools/call`),
  `generate_mcp_manifest`, `generate_llms_txt`.

## Invariants

1. **Zero added dependencies** for core governance (fastapi + pydantic +
   httpx only); crypto/JWKS extras are optional.
2. **Private transaction core:** `_register_decorated_route`,
   `_match_action`, snapshot/commit/rollback internals stay private to
   `sdk.py`; routes live in `routes/` (ADR-006).
3. **Honest semantics:** `side_effects=unknown` by default, `known_org=false`
   for unseen diagnostics orgs, reversibility coverage reported by class —
   never a flat "100% rollback" claim.
4. **Redaction by default** on every display surface (records, previews,
   diffs, logs, console).
5. **Both runtimes parity:** Python `src/agent_native_sdk` and TS
   `typescript/src` implement the same wire contract; contract tests pin it.

## Design system — Brand Identity Kit (Paper canonical)

Canonical source: Paper file `AgentNativeSDK — Brand Identity Kit`
(`01M95ZN0SSZ4VXXVEXQK9930HZ`), token list above. Two registers: a **light
register** for marketing/docs and a **dark register** for product surfaces
(console, code panels, CTA bands). The green-tinted palette previously
recorded here is superseded — do not reintroduce it.

### Register rules

- **Light register** (marketing): `bg`/`surface`/`border` with `ink` ramp;
  cards are `surface` + `border`, radius 14px; dark elements (code panels,
  CTA bands, moat cards) drop in as `bg-dark` islands.
- **Dark register** (console + panels): `bg-dark` ground, `surface-alt-dark`
  (#131B16) table/card ground, `surface-raised-dark` (#1C2620) for active
  nav/chips, `row-hover-dark` (#18211B) for zebra/hover rows; borders are
  `border-dark` (#2A2F37) outer, `border-row-dark` (#1C2620) row dividers,
  `border-strong-dark` (#3A4A40) controls/focus.
- **Accent pairing is semantic:** amber = brand action + committed state;
  preview blue = dry-run/preview state only — never an action color.
  On the dark register use the `-dark` variants (`accent-dark` #F0A93B for
  ids/links/active nav ink, `preview-dark` #6E9BFF).
- The dry-run pill is the one composed exception: `preview-pill-bg-dark`
  (#2A1F4D) + `preview-pill-edge-dark` (#4C3A7E) + `preview-dark` ink.

### Typography

- **Display face:** IBM Plex Sans Condensed — headings, nav items, product
  names, UI prose. **Data face:** JetBrains Mono — ids, commands, diffs,
  table headers, status, eyebrow/section labels (uppercase + 0.1–0.14em
  tracking; uppercase labels are the kit's vocabulary, not chrome).
- Self-hosted woff2 in `assets/fonts/` (latin + latin-ext): Condensed
  400/500/600/700 static, JetBrains Mono and IBM Plex Sans variable.
  The console serves the same faces from package data under
  `font-src 'self'`; installed-local families remain the fallback.

### Semantic mapping

Status vocabulary: `committed` → success, `dry-run`/`preview open` →
preview, `rolled back`/`failed` → error, `stale`/`degraded` → warning,
info → preview family. Reversibility classes (`reversible` → success,
`compensatable` → warning, `irreversible` → error) unchanged.
**Non-color signal is mandatory** on every badge — icon + text, never
color alone (WCAG 2.1 AA).

### Components

Frontmatter carries the kit's button pair (mono-labeled, radius 10px),
light/dark cards, the dark code panel (window chrome: three
`window-dot-dark` dots + mono caption), pills, and the numbered-dot step
markers (accent → preview → accent → ink cycle). Interactive elements
keep ≥44px targets and a visible `accent`/`preview` `:focus-visible`
ring (2px).

Contrast floor WCAG 2.1 AA: light register `ink-faint` (#A6ADB6) is for
decorative/meta text only — real copy floor is `ink-muted` (#6E7680).
Dark register `ink-muted-dark` (#9AA3AD) is the body-secondary floor on
`bg-dark`/`surface-alt-dark` (7+:1).

### Copy voice

Unchanged: terse, honest, never overclaims; reversibility coverage by
class, never a flat percentage. Marketing copy carries measured numbers
with provenance marks ("sample run", suite size) — no adjectives without
evidence.

## Do's and Don'ts

- **Do** keep amber for actions/committed and blue for preview — the
  accent pair carries the product's dry-run→commit story.
- **Do** pair every badge with icon + text; color alone never carries
  meaning (WCAG 2.1 AA).
- **Do** use JetBrains Mono for data/labels and Plex Sans Condensed for
  prose/headings; never decorative fonts.
- **Do** report reversibility coverage by class, never a flat percentage.
- **Don't** reintroduce the green-tint/teal-accent palette, the
  superseded slate/sky spec, emoji icons, gradient text, or glows.
- **Don't** invent components outside the frontmatter vocabulary; new
  primitives get documented here first.
- **Don't** ship controls under 44px or without visible focus rings.

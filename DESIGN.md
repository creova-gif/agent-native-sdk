---
name: AgentNativeSDK
description: Control-plane governance console for agent-native SDKs — dark ops-console, green-tinted
colors:
  bg: "#0B100E"
  surface: "#141C18"
  surface2: "#1C2620"
  border: "#26332C"
  border-hover: "#3A5548"
  ink: "#E8EDE9"
  ink2: "#B7C2BB"
  muted: "#8B9890"
  faint: "#7C8B83"
  accent: "#3FB6D4"
  accent-ink: "#9ADCE9"
  accent-deep: "#0E7490"
  ok: "#3FB97F"
  err: "#F26D6D"
  err-deep: "#A8383C"
  warn: "#E0A04B"
  info: "#7EA6F5"
  prev: "#C4B0F5"
  accent-on: "#06222B"
  shadow: "rgba(0,0,0,.5)"
typography:
  body:
    fontFamily: '"IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif'
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.55
  heading-1:
    fontFamily: '"IBM Plex Sans", system-ui, sans-serif'
    fontSize: "26px"
    fontWeight: 600
    letterSpacing: "-0.015em"
  heading-2:
    fontFamily: '"IBM Plex Sans", system-ui, sans-serif'
    fontSize: "15px"
    fontWeight: 600
  section-label:
    fontFamily: '"IBM Plex Sans", system-ui, sans-serif'
    fontSize: "10.5px"
    fontWeight: 600
    letterSpacing: "0.14em"
  mono:
    fontFamily: '"IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace'
    fontSize: "12px"
    lineHeight: 1.7
  display-1:
    fontFamily: '"IBM Plex Sans", system-ui, sans-serif'
    fontSize: "44px"
    fontWeight: 600
    letterSpacing: "-0.025em"
    lineHeight: 1.12
  display-1-mobile:
    fontSize: "34px"
  display-2:
    fontFamily: '"IBM Plex Sans", system-ui, sans-serif'
    fontSize: "30px"
    fontWeight: 600
    letterSpacing: "-0.02em"
  display-3:
    fontSize: "17px"
    fontWeight: 600
  site-body:
    fontSize: "15px"
  lead:
    fontSize: "16px"
    fontWeight: 400
  ui-small:
    fontSize: "13px"
  ui-mid:
    fontSize: "13.5px"
  mono-sm:
    fontSize: "12.5px"
rounded:
  sm: "6px"
  md: "10px"
  lg: "16px"
  pill: "999px"
spacing:
  card-pad: "16px 18px"
  main-pad: "28px 32px 72px"
  gap-grid: "12px"
components:
  button-primary:
    backgroundColor: "{colors.accent-deep}"
    textColor: "#FFFFFF"
    rounded: "{rounded.sm}"
    padding: "7px 14px"
    height: "44px"
  button-primary-hover:
    backgroundColor: "{colors.accent}"
    textColor: "#062630"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink2}"
    rounded: "{rounded.sm}"
    padding: "7px 14px"
    height: "44px"
  button-secondary-hover:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.md}"
    padding: "16px 18px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "8px 10px"
    height: "44px"
  badge:
    textColor: "{colors.muted}"
    rounded: "{rounded.pill}"
    padding: "2px 10px"
    typography: mono
  chip:
    textColor: "{colors.ink2}"
    rounded: "{rounded.pill}"
    padding: "4px 12px"
    typography: mono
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

## Design system (EXP-A plane — T11a.2)

Canonical system for the control plane (`control-plane/`, D17/D21). The
embedded `/mcp/console` keeps its own zero-build constraints (documented
below) — divergence is intentional, not drift.

### Color tokens

Canonical values live in the YAML frontmatter above — extracted from the
shipped console stylesheet (`control-plane/src/agent_native_control_plane/
console.py`, `:root`). The earlier 9-token slate/sky palette recorded here
(`--bg-canvas:#0F172A`, `--accent-sky:#38BDF8`, ...) was an aspirational
spec for a Next.js plane shell that was never built; the shipped console
uses the green-tinted palette now canonical in frontmatter. Treat the
slate block as superseded — do not reintroduce it.

Semantic mapping: health badges, reversibility classes
(`reversible` → `ok`, `compensatable` → `warn`, `irreversible` → `err`),
buffer states (`saturated`/`breaker-open` → `err`, `draining` → `accent`,
`filling` → secondary ink), topology badges (push → `accent`, pull → `ok`).
**Non-color signal is mandatory** on every badge — icon + text, never
color alone (WCAG 2.1 AA, §5.11 of the UI spec).

### Typography

- **Plane console (canonical):** IBM Plex Sans (UI), IBM Plex Mono
  (data/records/seq/trace_ids/crumbs/footer), base 14px / line-height 1.55.
- **Embedded `/mcp/console`:** `system-ui` stack + `ui-monospace` at 15px —
  documented zero-build constraint (single-file HTML, no font deps).

### Components

Frontmatter carries `button-primary`/`button-secondary` (44px targets),
`card`, `input`, `badge`, `chip`. Derived patterns in the stylesheet:
`.notice` left-border callout (accent), `.warn`/`secret-box` (warn),
`.kpal` command-palette overlay, `.diff` two-column diff grid, `.pill`
inline status. All interactive elements meet 44px minimum targets and
show a 2px `accent` `:focus-visible` outline.

Contrast floor is WCAG 2.1 AA 4.5:1 for text: `--faint` (`#7C8B83`,
5.4:1 on `--bg`, 4.9:1 on `--surface`) is the dimmest allowed ink for
real copy; destructive actions use `.danger` on `--err-deep` (`#A8383C`,
white 6.5:1) rather than `--err` (`#F26D6D`, 2.9:1 — signal color only,
never a text or button ground). Section/table labels are sentence case
with open letter-spacing; never `text-transform:uppercase` (audit
finding — uppercase tracking reads as generic AI chrome). Empty table
cells use the en-dash `–` null glyph.

### Keyboard map (D34 — plane canonical)

| Shortcut | Plane | Console |
| :--- | :--- | :--- |
| `Cmd+K` | command palette | — |
| `J`/`K` | list navigation | — |
| `Enter` | open/act | `R` (approve) |
| `Cmd+Z` | rollback preview (actuate pull-gated) | `/` (filter) |
| `/` | table filter | — |
| `Esc` | close modal/drawer | — |

Plane `Enter`/`Cmd+Z` actuate variants render disabled-with-tooltip on
push clusters and on pull clusters without `control-actuate`. Console's
`R`/`/` subset is the embedded-console contract — documented divergence.

### Density & targets

- Console: ~15px base, 40px interactive targets.
- Plane: 13px base, **44px touch targets** where interactive (meets the
  standard the console misses; Approvals queue + Billing/Settings get the
  full mobile pass per D35).

### Badge vocabulary

Single badge component with fixed variants: `topology` (push|pull),
`health` (healthy|degraded|offline|stale), `reversibility`
(reversible|compensatable|irreversible), `buffer` (filling|draining|
saturated|breaker-open|recovered), `ttl` (normal|expiring<120s|expired),
`credential` (active|expiring|revoked|suspended), `license`
(active|grace|expired|invalid). Every badge: icon + label + semantic
token; multi-badge allowed on fleet rows per the fixed precedence order
in the UI spec §4.3.

### Copy voice

Operator-facing copy is terse, honest, and never overclaims: report
rollback coverage **by reversibility class**, never a flat "self-healed %"
(invariant 3 applies to UI copy). Typed error states carry a `fix`-style
action, matching the agent-ready error contract's `fix`/`hint` voice —
"Expired — this approval's TTL lapsed. Request a new dry-run."

## Do's and Don'ts

- **Do** keep chrome quiet: dark green-tinted neutrals, one accent, color
  reserved for semantic state — never decorative gradients or glows.
- **Do** pair every badge with icon + text; color alone never carries
  meaning (WCAG 2.1 AA).
- **Do** use mono type for identifiers (ids, keys, seq, trace) and sans
  for prose; never mix decorative fonts.
- **Do** report reversibility coverage by class, never a flat percentage.
- **Don't** reintroduce the superseded slate/sky palette or add emoji
  icons, purple gradients, gradient text, or glowing elements.
- **Don't** invent components outside the frontmatter vocabulary; new
  primitives get documented here first.
- **Don't** ship controls under 44px or without visible focus rings.

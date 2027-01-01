# BRAND_GUIDELINES.md — AgentNativeSDK

Visual source of truth: Paper file `01M95ZN0SSZ4VXXVEXQK9930HZ`
("AgentNativeSDK — Brand Identity Kit"). 64 design tokens defined there.

The file is organized across three pages:

- **Brand Kit** (`p-1-0`) — 13 identity/system artboards (index below)
- **Marketing** (`p-2-0`) — webpage designs
- **Product UI** (`p-3-0`) — high-fidelity product screens

### Brand Kit page — artboard index

| # | Board | Contents |
|---|---|---|
| 01 | Cover & Logo | Identity, archetype, tagline, three lockups |
| 02 | Color System | Light palette, usage rules |
| 03 | Typography | IBM Plex scale, mono mandate, weights |
| 04 | Checkpoint Motif | Signature stack + lifecycle states (dark) |
| 05 | Voice & Surface | Do/don't copy, agent-facing error surface |
| 06 | Brand Applications | Banner/OG, console mock, card, email, docs, favicon |
| 07 | Logo Construction | Grid geometry, size ladder, clear space, monochrome |
| 08 | Dark Theme | Instrument dark palette, terminal specimen |
| 09 | UI Components | Buttons, status badges, 409 diff, error/429 cards |
| 10 | Governance Console | `/mcp/console` records table + rollback preview |
| 11 | Presentation & Social | Title slide, section divider, social card, deck rules |
| 12 | Metrics & Data Viz | Metric cards, chart palette, OpenMetrics exposition |
| 13 | Accessibility & Compliance | WCAG 2.1 AA checklist, security posture, licensing |

### Marketing page — artboards

| Board | Contents |
|---|---|
| Landing Page (1440×4200) | Nav, hero with checkpoint-stack visual, dry-run/commit/rollback triad, problem/fix/proof strip, 6-card capabilities grid, quickstart (numbered steps + code panel), moat strip, CTA + footer |
| Docs Page (1440×1600) | Docs shell: top nav with ⌘K search, left TOC sidebar, article with code blocks and lifecycle step cards, "On this page" rail |

### Product UI page — artboards

| Board | Contents |
|---|---|
| Governance Console (1440×900) | Dark `/mcp/console`: sidebar (Govern/Observe), tenant filter, health pill, transactions table with all status glyphs |
| Dry-Run Diff Panel (1440×900) | `X-Dry-Run` request card → field-level state diff table → approve/discard actions |
| Error Contract + CLI (1440×900) | 409 `dry_run_approval_expired` and 429 `tenant_rate_limited` cards; `ansdk` terminal (`doctor`, `txn preview`, `txn rollback`) |
| Agent-Facing Docs /llms.txt (1440×900) | Dark agent-readable manifest: discovery endpoints, mutating tools with ◆ destructive flags, error contract, rollback endpoints |
| Metrics & Observability (1440×900) | Evidence-cited KPI cards (task completion, rollback fidelity, dry-run coverage, error recovery), outcome bar chart, live OpenMetrics exposition |
| Tool Manifest Explorer (1440×900) | `/mcp/tools.json` browser: tool list with destructive/read-only flags, input schema, MCP annotations, rate-limit metadata |
| Transaction Detail + Rollback (1440×900, dark) | Transaction action ledger with compensation column + LIFO rollback preview panel with irreversible-effects warning |
| Tenancy & Rate Limits (1440×900) | Tenant table with usage bars, `ansdk_live_*` key management, token-bucket rate-limit chart with 429 callout, request guardrails |

## Identity

AgentNativeSDK is a governed gateway that turns FastAPI and TypeScript apps
into multi-tenant, agent-safe interfaces: `/llms.txt` discovery, MCP tool
schemas, single-use `X-Dry-Run` previews, pluggable idempotency stores,
redacted `409` diffs, LIFO rollback previews, per-tenant rate limits, and an
embedded WCAG 2.1 AA governance console. Positioning: every mutation passes a
checkpoint — preview first, commit second, undo always available.

- **Purpose:** make agent mutations safe by contract, not by convention.
- **Positioning:** "Agents check in. Nothing slips past the gate." The
  checkpoint stack (preview → commit → rollback) is the product story.
- **Archetype:** The Checkpoint — precise, protective, dry wit permitted;
  never hype.
- **Audience:** B2B SaaS platform engineers, agent-framework teams, infra
  leads shipping agent-facing APIs.

## Logo

- **Mark:** checkpoint stack — three equal rounded squares (rx ≈ 22% of side)
  offset diagonally. Back layer: neutral envelope (`--color-surface` fill,
  `--color-border` stroke). Middle layer: preview ghost
  (`--color-gate-open` fill, `--color-gate-open-edge` stroke). Front layer:
  commit (`--color-gate-closed` fill). Reads bottom-up as
  envelope → preview → commit.
- **Wordmark:** "AgentNativeSDK" in IBM Plex Sans 700, with "SDK" in
  `--color-accent`. Product name capitalized in prose (`AgentNativeSDK`),
  lowercase hyphenated in CLI/package contexts (`agent-native-sdk`,
  `agent_native_sdk`).
- **Lockups:** horizontal (mark + wordmark) for nav/docs; CLI lockup pairs
  the mark with `agent-native-sdk` in IBM Plex Mono 600.
- **Clear space:** ≥ height of one stack layer on all sides. Min size:
  16px mark, 10px wordmark. Never recolor layers independently, never
  separate preview from commit layers, never add gradients/shadows.
- **Incorrect usage:** stretching, rotating, reordering layers, placing on
  busy imagery without a plate, using the mark to imply a feature that does
  not exist (e.g. hosted gateway — the TS package is a client/registry).

## Color

| Token | Hex | Use |
|---|---|---|
| `--color-accent` | #0E7490 | Checkpoint teal — primary action, commit state, brand mark front layer |
| `--color-accent-strong` | #0B5A70 | Hover/pressed accent |
| `--color-accent-subtle` | #E0F0F5 | Accent tint backgrounds |
| `--color-accent-ink` | #0A4A5E | Accent text on light surfaces (AA) |
| `--color-on-accent` | #FFFFFF | Text/icons on accent fills |
| `--color-preview` | #6D28D9 | Dry-run / preview ghost state |
| `--color-preview-subtle` | #EDE7FB | Dry-run tint backgrounds |
| `--color-preview-ink` | #4C1D95 | Preview text on light surfaces |
| `--color-on-preview` | #FFFFFF | Text on preview fills |
| `--color-ink` | #0E1512 | Primary text, dark surfaces |
| `--color-ink-secondary` | #3E4B45 | Secondary text |
| `--color-ink-muted` | #64716B | Tertiary text |
| `--color-ink-faint` | #98A39D | Metadata, placeholders (≥12px only) |
| `--color-bg` | #FFFFFF | Page background (light) |
| `--color-surface` | #F4F7F6 | Cards, panels |
| `--color-border` | #DEE5E2 | Hairlines |
| `--color-bg-dark` | #0B100E | Instrument dark theme |
| `--color-success` | #15803D | Committed / rolled-back states only |
| `--color-error` | #DC2626 | 4xx/5xx contract errors |
| `--color-warning` | #B45309 | 429 rate limits / stale records |
| `--color-info` | #2563EB | Links, neutral notices |
| `--color-gate-open` | #EDE7FB | Motif middle layer (light) |
| `--color-gate-open-edge` | #6D28D9 | Motif middle layer stroke |
| `--color-gate-closed` | #0E7490 | Motif front layer (commit) |
| `--color-preview-dark` | #7C5CD6 | Lifted preview violet on dark surfaces |
| `--color-preview-ink-dark` | #C4B0F5 | Preview text on dark surfaces |
| `--color-success-dark` | #3FB97F | Lifted success on dark |
| `--color-error-dark` | #F26D6D | Lifted error on dark |
| `--color-warning-dark` | #E0A04B | Lifted warning on dark |
| `--color-info-dark` | #7EA6F5 | Lifted info on dark |

Dark theme mirrors these under `--color-bg-dark` (#0B100E) with
`--color-accent-dark` #3FB6D4 and `--color-accent-ink-dark` #9ADCE9.

**Rules:** checkpoint teal is the only chromatic brand accent — semantic
colors are reserved for state. Preview violet appears only on dry-run
surfaces, diff previews, and the mark's middle layer. Never use teal for
error/success states; never use violet for anything that already committed.
Status is always color + glyph + text, never color alone.

## Typography

- **Display/UI:** IBM Plex Sans (400/500/600/700). SIL OFL.
- **Code/CLI/metrics:** IBM Plex Mono (400/500/600/700). SIL OFL. All
  commands, endpoints, headers, error codes, idempotency keys, metrics,
  and record IDs render in mono.
- **Numbers:** tabular figures in dashboards and metrics views.

Scale: display 56/40/32 → headings 24/20/16 → body 14/13 → metadata
12/11 mono uppercase for labels. Weights: 400 body, 500 UI emphasis,
600 headings, 700 display only (never below 20px).

## Voice & messaging

- Sentence case. Short declarative sentences. Guarantees over adjectives.
- Say what the contract guarantees ("Every mutation previews before it
  commits") not what it hopes ("revolutionary", "seamless").
- Error copy is written for the agent that parses it: `fix`, `hint`,
  `retryable`, `sideEffects` — concrete, actionable, no hedging.
- CLI/package names in mono: `agent-native-sdk`, `sdk.mount(app)`,
  `X-Dry-Run: true`, `Idempotency-Key`.
- Tagline (approved): "Agents check in. Nothing slips past the gate."
- No exclamation points, no emoji, no hype verbs. The checkpoint doesn't
  shout.

## Signature motif — checkpoint stack

Three offset rounded-square layers (envelope → preview → commit). Used as
logo mark, favicon texture (16/32/64px), OG/GitHub banner background,
docs header, empty-state illustration, and `/mcp/console` accents.
Construction: equal layers, rx ≈ 22% of side, 12.5% diagonal offset,
consistent gap. Motion: layers may settle in sequence over 300ms
ease-out; never loop in product UI; respects `prefers-reduced-motion`.

## Components & status language

- **Buttons:** primary commit actions in `--color-accent` (hover
  `--color-accent-strong`, disabled `--color-accent-subtle` + accent-ink
  text); preview actions in `--color-preview` family. Radius 8px, mono
  12px semibold labels.
- **Status badges:** pill shape, color + glyph + uppercase mono label —
  ● COMMITTED, ◌ DRY-RUN, ◆ IN_FLIGHT, ▲ STALE, ✕ FAILED, ○ ROLLED_BACK.
  Never color alone (WCAG 2.1 AA).
- **Error cards:** left border in semantic color, `fix`/`hint`/`retryable`/
  `sideEffects` fields in mono; `traceId`/`requestId` top-right.
- **Diff previews:** dark surface, `-` red / `+` green lines, redacted
  values shown as `••••••`.
- **Metric cards:** mono tabular-nums values, run ID + env cited in faint
  metadata. Evidence rule: every number cites run ID + environment +
  commit; synthetic/lab/pilot/prod labeled separately.
- **Charts:** committed = teal, dry-run = violet, errors = red,
  rollbacks = green. Series always labeled, never position-encoded.

## Accessibility & compliance

WCAG 2.1 AA floor: status = color + glyph + text; 2px accent focus ring;
≥40px touch targets; focus trap + trigger restoration in dialogs;
`prefers-reduced-motion` disables the checkpoint settle animation.
Security posture (constant-time auth, body ceiling, redacted diffs,
fail-closed JWKS, strict CSP) is documented on board 13. Licensing: SDK
MIT, IBM Plex families SIL OFL 1.1.

## Applications

GitHub banner/OG image, business card, email signature, docs header,
presentation deck (16:9 title/divider/content rules), social cards, and
the `/mcp/console` governance UI are designed across boards 06, 10, and
11. Merchandise is out of scope.

# ADR-028: Console audit pass — WCAG contrast floor, sentence-case labels, copy punctuation

**Status:** Accepted (2026-12-29)

## Context

Gate B ran `impeccable detect` + an unslop pass over 15 seeded console
views. It found ~62 findings in four classes:

- `--faint` (`#5F6D65`) rendered at 3.5:1 on `--bg` — below the WCAG
  2.1 AA 4.5:1 text floor for every muted label, section header, and
  footer line that uses it.
- White text on `background:var(--err)` (`#F26D6D`, 2.9:1) for the
  "Delete org data" button; `.act:hover` compounded it by painting the
  dark hover ink over the red.
- `.sec` nav labels at 10.5px — below the audit's 11px floor.
- Structural slop: fieldset children flush to the border, `.notice`
  carrying a rounded right edge on a left-accent element (side-tab
  anti-pattern), `text-transform:uppercase` tracked labels on `.sec` /
  `th` / `td::before`, and systemic ` — ` clause separators in UI copy.

## Decision

- **`--faint` → `#7C8B83`** — 5.4:1 on `--bg`, 4.9:1 on `--surface`,
  still visually below `--muted` (`#8B9890`). The palette keeps its
  three-tier ink hierarchy; the dimmest tier now meets AA.
- **New `--err-deep` (`#A8383C`) + `button.danger` variant** — white on
  deep red ≈ 6.5:1. `--err` stays a *signal* color (badges, borders,
  status text) and is never a text or button ground. `.danger:hover`
  keeps compliant contrast instead of inheriting `.act`'s dark ink.
- **`.sec` → 11px**; fieldset gets inset padding; `.notice` squares all
  corners (a left-accent callout with any radius reads as a tab stub
  and also fits the utilitarian register better).
- **Sentence-case labels** — `text-transform:uppercase` dropped from
  `.sec`, `th`, `td::before`; the open `letter-spacing` stays, which is
  what actually carries the quiet-ops register. Header literals were
  already lowercase.
- **Copy punctuation** — ` — ` clause separators converted to
  colons/periods across console prose and rendered server-side detail
  strings (alerts, auth, actuate, read, store, ingest, pull, billing).
  Null table cells use the en-dash `–` glyph, the typographically
  correct null. Em-dashes remain in code comments only.

## Consequences

- `impeccable detect` runs clean: **0 findings** across all 15 captured
  views on the seeded plane.
- DESIGN.md frontmatter is now the contrast-audited source of truth
  (`--faint`, `--err-deep` recorded; AA floor + label-case +
  null-glyph rules documented in the components section).
- Dev tooling is durable: `tools/dev/seed_plane.py` (stdlib seeder) and
  `tools/dev/audit_drive.mjs` (Playwright capture) live in the repo
  instead of `/tmp`, which was being wiped between steps.

## Alternatives considered

- **Raise `--bg`/`--surface` luminance** to keep `#5F6D65` — rejected;
  the dark green-tinted ground is the established register and
  brightening it perturbs every token that sits on it.
- **Keep uppercase labels as "ops aesthetic"** — rejected; unslop flags
  it as a generic-AI tell and sentence case loses no hierarchy once the
  tracking is retained.

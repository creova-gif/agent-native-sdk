# ADR-021: Console accessibility and responsive pass

**Status:** Accepted (2026-12-18)

## Context

§5.11 (D35) sets the console's accessibility and responsive bar: WCAG
2.1 AA, 44px touch targets on every interactive element, non-color
signal on health badges, and responsive behavior — Approvals,
Billing, and Settings get the full mobile pass while Fleet, Records,
and Cluster Detail are desktop-primary with graceful degradation
(cards stack, tables become card lists under 768px). The sidebar
footer already claimed "WCAG 2.1 AA"; the audit found real gaps:
buttons/nav items rendered ~32px tall, `button:focus-visible` had no
outline at all (keyboard focus was invisible — a 2.4.7 failure), no
media queries existed, and `#app` carried `aria-live="polite"` which
announces every SPA re-render as one giant region.

## Decision

- **Touch targets:** `button`, `.side nav button`, `.kpal li`,
  `input`/`select`, and table-cell links get `min-height:44px`
  (checkbox/radio exempt). Table rows were already ~44px via
  `td` padding.
- **Focus visibility:** one `button:focus-visible, a:focus-visible,
  [tabindex]:focus-visible` rule — 2px accent outline, 2px offset —
  covering fleet cards, records rows, nav, and links uniformly.
- **Responsive:** a single `@media (max-width: 767px)` block — the
  sidebar collapses to a horizontally-scrolling strip (`.foot`
  hidden), `.top` wraps, `main` padding tightens, `.diff` goes
  single-column, and tables collapse to card lists: `thead` becomes
  visually-hidden, each `tbody tr` becomes a bordered card, each `td`
  a label/value row via `td::before { content: attr(data-label) }`.
- **data-label injection:** a `MutationObserver` on the stable `#app`
  root stamps `data-label` on every `td` from its column's `thead th`
  text — every view and pane gets labelled card-lists without touching
  the ~15 table templates.
- **Non-color signals:** status `.dot` decorators get
  `aria-hidden="true"` (the pill text already carries the state).
- **Live-region fix:** `aria-live="polite"` removed from `#app` —
  announcing the whole page on every render is a screen-reader DoS.
  Targeted regions (`role="alert"` errors, the ceremony's
  `aria-live="polite"` poll card) already cover real announcements.

## Consequences

- Verified at 390px: all nav/buttons measure 44px; the Orgs and
  records tables collapse into labelled cards; Tab lands on nav
  buttons with a visible outline. Desktop (1280px) is unchanged:
  `display:table`, 224px sticky sidebar.
- J/K keyboard navigation (§5.10) continues to use `.kbd-sel`; the
  new `:focus-visible` rule additionally outlines Tab-focused rows.
- Login and ceremony cards are single-column by construction, so no
  extra mobile rules were needed there.
- The CSS-card-list approach means table semantics are flattened
  under 768px — acceptable per the spec's "graceful degradation"
  wording; screen readers still get `thead` content (visually-hidden,
  not `display:none`).

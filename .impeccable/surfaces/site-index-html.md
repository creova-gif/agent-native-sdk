---
version: 1
slug: "site-index-html"
primary_target: "site/index.html"
related_targets: []
---

# Surface brief — marketing homepage

- **Scope:** public marketing homepage (`site/index.html`), first surface of the commercial site. Related later: privacy, terms.
- **Mode:** Persuade.
- **Audience:** dual, confirmed — engineering evaluators (docs/GitHub first) and platform operators (pilot access).
- **Job:** the visitor leaves believing AgentNativeSDK is the governance surface for agent traffic — grants, approvals, audit, billing reconciliation — and takes the quickstart (evaluators) or requests pilot access (operators).
- **Proof:** measured benchmark results (70→100% completion, −62.4% tokens, 100% exact rollback restore, 10-task CRM suite, reproducible via `run_benchmarks.py`); real wire contracts (DRY_RUN_REQUIRED, Idempotency-Key 409, LIFO rollback); real console vocabulary (clusters, grants, quarantine, reconciliation).
- **Constraints:** dark green-tinted ops world (DESIGN.md canonical); IBM Plex Sans/Mono; sentence-case labels; AA contrast floor; no hype claims, no fabricated logos/testimonials, no decorative gradients, no emoji. All claims verifiable in-repo.

## Direction contract

- **SUPERSEDED:** The earlier "Split Console" direction (teal `#3FB6D4`, dark-green world) is replaced in full.
- **CANON:** Paper `AgentNativeSDK — Brand Identity Kit` (`01M95ZN0SSZ4VXXVEXQK9930HZ`) is the design authority. This build implements the `M5-0` "Landing Page" artboard (1440×4200) verbatim in structure and styles, adapted responsively and for honest claims.
- **WORLD:** Light register — white ground, `surface`/`border` cards, amber `#E8930C` action accent, preview-blue dry-run state; dark `bg-dark` islands for code panels, moat strip, and the CTA band. Plex Sans Condensed prose/headings, JetBrains Mono data/labels/eyebrows.
- **HONESTY DELTAS FROM COMP:** `v0.3.0` → real `v0.4.0`; "93% coverage" → measured 85%/CI-gated stats; `pip install agent-native-sdk` is not on PyPI → install CTAs point at the real repo/git+https path.
- **FORM:** Paper comp `M5-0`, locked by user directive ("implement the Paper design — both"). Sections: nav / hero+code panel / problem-fix-proof strip / capabilities header / feature grid ×2 / quickstart / moat strip / CTA band + footer.

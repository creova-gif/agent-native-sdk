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

- **THESIS:** The product's own console vocabulary persuades, not marketing chrome. A split viewport — claim and measured proof on the left, the real cluster drill view as a working plate on the right — refuses the category's headline-over-cards default and its "AI-powered" adjective rhythm.
- **OWN-WORLD:** Dark green-tinted ops ground (`#0B100E`/`#141C18`, hairline `#26332C`), IBM Plex Sans for prose, IBM Plex Mono for every datum, one cyan accent (`#3FB6D4`) spent on actions and flow edges only, status vocabulary in `ok`/`warn`/`err`, quiet bordered surfaces with small radii.
- **STORY:** Visitor reads the claim, sees the product already working (a cluster drill plate with records, quarantine, grants, reconciliation — plausible seeded state, labeled real), checks the measured numbers, then takes the action matching their seat: quickstart for evaluators, pilot request for operators.
- **FIRST VIEWPORT:** Masthead (mark + wordmark + nav + pilot CTA). Below: two-column split — left carries the claim, sub, dual CTAs, `pip install` command, and a mono proof line; right carries a framed drill plate (window chrome, cluster header, data rows, reversibility badges) with a signature interaction: the plate is operable — tabs swap between records / grants / audit views of the same cluster.
- **FORM:** Chosen card "Split Console", position 3 of the dealt hand (grounded index 1); SEED REFERENCE seed:20b7397130faffda.
- **FINISH:** "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"

# ADR-022: PERSUADE track selection with billing-config pricing

**Status:** Accepted (2026-12-18)

## Context

§5.7 (gate DD-2a) places track selection late in the ceremony — after
first cluster connect and first rollback preview, before the paywall —
with named objections inline (phone-home, self-host, upgrade path),
proof links (benchmark table + EvalReportCard), risk reversal (14-day
metered trial, documented refund window), and tier→track mapping
($149/$299/$499 metered; flat annual per cluster-band). The spec's
hard rule: "final pricing is a billing-config value, not hardcoded in
UI." The console is a static HTML page, so prices must arrive over the
wire.

## Decision

`GET /v1/billing/tracks` (billing-actor gated like the rest of the
billing surface) returns the derived option set:

- `metered_tiers` — `PLANE_PRICE_METERED_{STARTER,GROWTH,SCALE}_CENTS`
  with the spec's $149/$299/$499 as documented defaults.
- `flat_bands` — parsed from `PLANE_PRICE_FLAT_BANDS`
  (`"1-5:59000,6-20:149000,21+:299000"`); malformed entries are skipped;
  absent → empty list and the UI honestly shows "contact for current
  band pricing" rather than inventing a price.
- `trial_days` / `refund_window_days` — `PLANE_TRIAL_DAYS` /
  `PLANE_REFUND_WINDOW_DAYS`, defaulting to 14 (matching the
  established `GRACE_SECONDS` convention).
- `benchmark_url` / `eval_report_url` — `PLANE_PROOF_BENCHMARK_URL` /
  `PLANE_PROOF_EVAL_URL`; absent → null and the UI points at the local
  `benchmarks/run_benchmarks.py` artifact path instead.

The console renders the "Choose a track" card inside the Billing view
**only when no license is active** — the Billing view is the paywall
context (license install is literally the next card down), which is
the honest reading of "before paywall". Objections render inline per
track, proof links at the card foot.

## Consequences

- A price change is an env-var deploy, never a code change — pricing
  drift between marketing site and console is impossible in one
  direction (config is the source of truth).
- Operator/auditor still get `403 INSUFFICIENT_ROLE` — the track card
  rides the existing billing-auth boundary; nothing leaks to
  non-owners.
- Deliberately not built: checkout/session creation — this is the
  option-selection surface, not a payment flow (Stripe webhook ingress
  remains the only provider touchpoint).

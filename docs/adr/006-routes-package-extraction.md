# ADR-006: routes/ package extraction — pipeline helpers + governance endpoints

- **Status:** Accepted
- **Owner:** Justin Mafie
- **Date:** 2026-11-30

## Context

`src/agent_native_sdk/sdk.py` grew to ~2,000 lines mixing three concerns: the
`AgentNativeSDK` orchestrator (route registry, middleware pipeline, idempotency
engine, LIFO rollback), ~65 module-private pipeline helpers (validation, error
builders, replay/header handling, rate-limit builders), and 14 governance HTTP
endpoints (`/llms.txt`, `/mcp/*`). The monolith made the wire surface hard to
audit and raised the risk that new routes (T0.5–T8) would land inconsistently.
Autoplan T9 requires extraction *before* further surface work, with
`_register_decorated_route` (and the transaction internals it feeds) kept private.

## Decision

Create `src/agent_native_sdk/routes/`:

- `routes/helpers.py` — all module-private pipeline helpers verbatim
  (constants, header/replay filters, error builders, validation, preview
  builders). No public API; underscore-prefixed names preserved.
- `routes/endpoints.py` — the 14 governance/rollback endpoint implementations as
  module functions taking `sdk: AgentNativeSDK` as first parameter.
- `sdk.py` keeps thin bound-method delegations (`_get_health_endpoint` →
  `health_endpoint(self)`) because `functools.partial` loses `__globals__`,
  which breaks FastAPI's forward-ref resolution of `AnyRequest` (observed as
  `422` on every governance route during implementation). Mount registrations
  are unchanged; the public surface is identical.

`_register_decorated_route`, `_match_action`, `_run_snapshot_guarded`,
`_execute_reserved_mutation`, and the rollback engine remain private methods on
`AgentNativeSDK` — the extraction moves *handlers and helpers*, not the
transaction core.

## Alternatives Considered

- **Full class split (Router/Controller objects):** larger blast radius, would
  touch every `self._*` call site in the middleware pipeline; rejected for a
  mechanical, reviewable extraction.
- **`partial()`-bound endpoints in `mount()`:** tried first; FastAPI resolves
  `request: AnyRequest` annotations via the endpoint's `__globals__`, which
  `functools.partial` does not provide → every route 422'd. Thin methods are
  the minimal fix.
- **Leave monolith, add `routes/` later:** violates the autoplan sequencing —
  T3/T4/T7/T8 all add routes/store surface and must build on the extracted
  layout.

## Consequences & Failure Modes

- `sdk.py` ~2,022 → ~870 lines; `routes/helpers.py` ~875; `routes/endpoints.py` ~190.
- New endpoints must be added in `routes/endpoints.py` and wired via a thin
  delegating method in `sdk.py` (documented inline).
- `routes/` is package-internal: nothing under it is re-exported from
  `agent_native_sdk.__init__`; importing helpers across the boundary is
  permitted inside the package only.
- Golden contract (`tests/test_route_mount_map.py`) stayed green through the
  extraction — the mount map is byte-identical.

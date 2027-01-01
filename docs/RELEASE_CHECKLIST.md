# Release Checklist — agent-native-sdk

Run before tagging any release. Every gate must be green; no exceptions
committed "temporarily".

**Automation:** `python scripts/release_check.py` runs every mechanically-
checkable gate below (plus version parity, CHANGELOG presence, and secret
scans) and prints the manual items that still need human sign-off. Tags
`v*` trigger `.github/workflows/publish.yml`, which re-runs the gates,
builds SDK + control-plane distributions, and drafts a GitHub release
(PyPI publishing stays disabled until `PUBLISH_TO_PYPI` is set).

## Gates

- [ ] `ruff check src tests python examples benchmarks` — clean
- [ ] `mypy --strict src tests benchmarks` — clean
- [ ] `pytest -v --cov=agent_native_sdk --cov-fail-under=90` — green, ≥90%
- [ ] `cd typescript && npm test` plus `node --experimental-strip-types` on
      `test/gateway_security.test.ts` and `test/v04_features.test.ts` — green
- [ ] `PYTHONPATH=src:. python -m benchmarks.run_benchmarks --check` —
      deterministic thresholds hold (never publish numbers not produced by
      this command)
- [ ] `PYTHONPATH=python python -c "import agent_native_sdk; assert agent_native_sdk.healthcheck() == 'ok'"`
- [ ] `tests/test_packaging_t10.py` — src/shim `__all__` parity + required
      symbols
- [ ] Live-store lane (when store code changed):
      `tests/env/docker-compose.yml up -d` then
      `AGENT_SDK_TEST_PG_DSN=... AGENT_SDK_TEST_REDIS_URL=... pytest tests/env/test_live_stores.py`
- [ ] No-extra lane: `pytest tests/env/test_no_extra_lane.py` — clean import
      without `[crypto]`

## Contract checks

- [ ] Wire contract changes are additive or versioned; TS parity updated in
      the same commit (`typescript/src/`)
- [ ] Error contract fields (`fix`/`hint`/`retryable`/`side_effects`/
      `trace_id`) still emitted on every 4xx/5xx path
- [ ] Redaction coverage unchanged or extended — never weakened
- [ ] `docs/strategy/moat-register.yaml` updated if a moat's status/evidence
      changed
- [ ] CHANGELOG.md entry written; version bump consistent across
      `pyproject.toml`, `typescript/package.json`, and `python/` shim docs
- [ ] README claims match shipped behavior (no aspirational features)

## Security

- [ ] `docs/THREAT_MODEL.md` current for any new route/store/auth surface
- [ ] No secrets, `.env`, or PII fixtures in the diff
- [ ] New external fetches/egress documented in THREAT_MODEL trust boundaries

# Shared Engineering Standards (Antigravity, Claude, Devin, GStack)

1. **Architecture & Decisions:** Record every non-trivial design choice in `docs/adr/` using `docs/adr/000-template.md`.
2. **Code Quality & Static Analysis:**
   - **Python:** Python 3.12+, `mypy --strict`, `ruff check`, Pydantic v2. Never use bare `except Exception: pass`.
   - **Rust:** `rustfmt`, `cargo clippy -- -D warnings`, `cargo audit`. Never use `.unwrap()` or `.expect()` in production paths.
   - **Go:** `gofmt`, `go vet ./...`, `go test -race ./...`. Always check returned errors explicitly.
3. **Testing & Verification:** Every PR must include deterministic unit tests. Never claim benchmarks without running them.
4. **Security:** Never commit `.env` files, API keys, or PII/PHI fixtures.
5. **Moat-Driven Engineering:** Product and competitive moats are built together, not sequentially. Before any significant capability, answer: what customer problem it solves, which moat it strengthens, whether a competitor could reproduce it easily, and how the advantage compounds. Primary moats for this product (see `docs/strategy/moat-register.yaml` for the living register with maturity levels M0–M6):
   - **Process power** — compensating-execution engine (dry-run/idempotency/LIFO rollback), agent-ready error contract, self-healing telemetry.
   - **Counter-positioning** — zero-added-dependency self-host SDK + open reversibility wire contract vs. hosted gateways.
   - **Proprietary resources** — reproducible eval/benchmark harness.
   Never classify a documented capability as an implemented moat, or a prototype as proven. Every PR description should identify customer value, moat contribution, verification evidence, security implications, and performance impact. Regressions that weaken established moats (e.g. dropping error-contract fields, weakening redaction, breaking store-protocol parity) are release blockers. Update `docs/strategy/moat-register.yaml` whenever meaningful development lands.

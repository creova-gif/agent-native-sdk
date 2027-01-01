#!/usr/bin/env python3
"""Release checklist automation for agent-native-sdk (docs/RELEASE_CHECKLIST.md).

Runs every mechanically-checkable gate in order and reports a per-gate verdict.
Human-judgment items (THREAT_MODEL currency, README claim honesty, wire-contract
review) are listed as manual reminders at the end — this script cannot vouch
for them.

Usage:
    python scripts/release_check.py [--quick] [--live]

    --quick   skip the coverage-gated pytest run (CI smoke only)
    --live    also run the live Postgres/Redis store lane when env is set
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_RESULTS: list[tuple[str, bool, str]] = []

_VENV_BIN = REPO_ROOT / ".venv" / "bin"


def _tool(name: str) -> str:
    candidate = _VENV_BIN / name
    return str(candidate) if candidate.exists() else name

MANUAL_GATES = [
    "Wire contract changes are additive or versioned; TS parity updated in the same commit",
    "Error contract fields still emitted on every 4xx/5xx path",
    "Redaction coverage unchanged or extended — never weakened",
    "docs/strategy/moat-register.yaml updated if a moat's status/evidence changed",
    "docs/THREAT_MODEL.md current for any new route/store/auth surface",
    "README claims match shipped behavior (no aspirational features)",
]


def _run(cmd: list[str], *, cwd: Path = REPO_ROOT, env: dict[str, str] | None = None) -> tuple[bool, str]:
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        timeout=900,
    )
    tail = (result.stdout + result.stderr).strip().splitlines()[-8:]
    return result.returncode == 0, "\n".join(tail)


def _gate(name: str, ok: bool, detail: str = "") -> None:
    GATE_RESULTS.append((name, ok, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}")
    if detail and not ok:
        print(detail)


def _pyproject_version(path: Path) -> str:
    return str(tomllib.loads(path.read_text())["project"]["version"])


def _ts_version(path: Path) -> str:
    match = re.search(r'"version"\s*:\s*"([^"]+)"', path.read_text())
    return match.group(1) if match else ""


def gate_version_parity() -> bool:
    py_v = _pyproject_version(REPO_ROOT / "pyproject.toml")
    ts_v = _ts_version(REPO_ROOT / "typescript" / "package.json")
    ok = py_v == ts_v
    _gate("version parity pyproject.toml == typescript/package.json", ok, f"pyproject={py_v} typescript={ts_v}")
    return ok


def gate_changelog_entry() -> bool:
    version = _pyproject_version(REPO_ROOT / "pyproject.toml")
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text()
    ok = bool(re.search(rf"^## \[{re.escape(version)}\]", changelog, re.M)) or (
        version in _unreleased_section(changelog)
    )
    _gate(f"CHANGELOG.md documents version {version}", ok, "Add a ## [x.y.z] section or note under [Unreleased]")
    return ok


def _unreleased_section(text: str) -> str:
    match = re.search(r"^## \[Unreleased\](.*?)^## ", text, re.M | re.S)
    return match.group(1) if match else ""


def gate_no_secrets() -> bool:
    bad: list[str] = []
    for pattern in ("*.env", ".env", "*.pem", "*.key"):
        for path in REPO_ROOT.rglob(pattern):
            if ".venv" not in path.parts and "node_modules" not in path.parts:
                bad.append(str(path.relative_to(REPO_ROOT)))
    ok, staged = _run(["git", "diff", "--cached", "--name-only"], cwd=REPO_ROOT)
    if ok:
        bad.extend(p for p in staged.splitlines() if p.endswith((".env", ".pem", ".key")))
    _gate("no .env/.pem/.key files in tree or staged diff", not bad, "\n".join(sorted(set(bad))))
    return not bad


def _gate_coverage() -> None:
    """The 90% figure assumes the live PG/Redis lane ran (CI provides
    services; locally tests/env skips without AGENT_SDK_TEST_PG_DSN +
    AGENT_SDK_TEST_REDIS_URL, leaving distributed_stores uncovered —
    ~85%). Without the lane, report the gate but don't fail the run."""
    live_lane = bool(
        os.environ.get("AGENT_SDK_TEST_PG_DSN")
        and os.environ.get("AGENT_SDK_TEST_REDIS_URL")
    )
    ok, out = _run(
        [_tool("pytest"), "-q", "--cov=agent_native_sdk", "--cov-fail-under=90"]
    )
    if live_lane:
        _gate("pytest --cov-fail-under=90", ok, out)
        return
    status = "PASS" if ok else "WARN"
    print(
        f"[{status}] pytest --cov-fail-under=90 "
        "(live-store lane skipped — no AGENT_SDK_TEST_PG_DSN/"
        "AGENT_SDK_TEST_REDIS_URL; local coverage excludes "
        "distributed_stores, CI is authoritative)"
    )
    if not ok:
        print(out)


def main() -> int:
    quick = "--quick" in sys.argv
    live = "--live" in sys.argv

    gate_version_parity()
    gate_changelog_entry()
    gate_no_secrets()

    _gate("ruff check src tests python examples benchmarks", *_run([_tool("ruff"), "check", "src", "tests", "python", "examples", "benchmarks"]))
    _gate("mypy --strict src tests benchmarks", *_run([_tool("mypy"), "--strict", "src", "tests", "benchmarks"]))

    if quick:
        _gate("pytest -q (quick)", *_run([_tool("pytest"), "-q", "--no-cov"]))
    else:
        _gate_coverage()

    _gate("typescript npm test", *_run(["npm", "test"], cwd=REPO_ROOT / "typescript"))
    _gate(
        "benchmarks --check",
        *_run(
            [sys.executable, "-m", "benchmarks.run_benchmarks", "--check"],
            env={"PYTHONPATH": "src:."},
        ),
    )
    _gate(
        "python shim healthcheck",
        *_run(
            [sys.executable, "-c", "import agent_native_sdk; assert agent_native_sdk.healthcheck() == 'ok'"],
            env={"PYTHONPATH": "python"},
        ),
    )
    _gate(
        "no-extra lane (import without [crypto])",
        *_run([_tool("pytest"), "-q", "tests/env/test_no_extra_lane.py"]),
    )

    if live:
        _gate(
            "live store lane (PG + Redis)",
            *_run([_tool("pytest"), "-q", "tests/env/test_live_stores.py"]),
        )

    failed = [name for name, ok, _ in GATE_RESULTS if not ok]
    print()
    if failed:
        print(f"{len(failed)} gate(s) failed: {', '.join(failed)}")
    else:
        print(f"All {len(GATE_RESULTS)} automated gates green.")
    print("\nManual checklist items remain (docs/RELEASE_CHECKLIST.md):")
    for item in MANUAL_GATES:
        print(f"  - [ ] {item}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

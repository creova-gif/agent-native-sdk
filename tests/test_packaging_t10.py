"""T10 packaging asserts — EXP-F.

Pins the public packaging contract: every advertised symbol is importable
from both the src package and the python/ shim, and src-vs-shim `__all__`
parity holds (replacing the impossible version-derived count check).
"""

from __future__ import annotations

import ast
from pathlib import Path

import agent_native_sdk

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_INIT = REPO_ROOT / "src" / "agent_native_sdk" / "__init__.py"
SHIM_INIT = REPO_ROOT / "python" / "agent_native_sdk" / "__init__.py"

# Symbols every consumer (partner evals, plane ingestion, examples) relies on.
REQUIRED_SYMBOLS = {
    "ActionSpec",
    "AgentActionError",
    "AgentNativeSDK",
    "DryRunPreview",
    "JWTVerifier",
    "RemoteJWKSFetcher",
    "RollbackPreview",
    "RollbackResult",
    "SQLiteIdempotencyStore",
    "PostgresIdempotencyStore",
    "RedisIdempotencyStore",
    "InMemoryIdempotencyStore",
    "TenantRateLimiter",
    "agent_action",
    "import_openapi_routes",
    "normalize_org_id",
    "redact_sensitive_data",
    "compute_request_fingerprint",
    "MCPToolsManifest",
    "MCPDiagnosticsResponse",
}


def _parse_all(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    assert isinstance(node.value, (ast.List, ast.Tuple))
                    return {
                        elt.value
                        for elt in node.value.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    }
    raise AssertionError(f"__all__ not found in {path}")


def test_all_advertised_symbols_are_importable() -> None:
    advertised = _parse_all(SRC_INIT)
    assert advertised >= REQUIRED_SYMBOLS, f"missing from src __all__: {REQUIRED_SYMBOLS - advertised}"
    for name in advertised:
        assert hasattr(agent_native_sdk, name), f"{name} in __all__ but not importable"


def test_src_and_shim_all_parity() -> None:
    src_all = _parse_all(SRC_INIT)
    shim_all = _parse_all(SHIM_INIT)
    assert src_all == shim_all, f"src-only={src_all - shim_all} shim-only={shim_all - src_all}"


def test_shim_healthcheck_and_exports() -> None:
    # The python/ shim is the supported import path for source checkouts.
    shim_all = _parse_all(SHIM_INIT)
    assert "healthcheck" in shim_all
    assert "AgentNativeSDK" in shim_all
    assert "RemoteJWKSFetcher" in shim_all

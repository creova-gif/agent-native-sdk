"""MOAT-D1 self-host posture eval — the counter-positioning claim is
measurable: importing agent_native_sdk adds ZERO third-party packages beyond
the host's declared FastAPI stack, opens no network sockets at import, keeps
cold-import cost bounded, and exposes the reversibility wire contract
machine-discoverably on GET /mcp/tools.json."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import run_selfhost_eval


@pytest.fixture(scope="module")
def eval_result() -> object:
    return run_selfhost_eval()


def _probes(eval_result: object) -> dict[str, object]:
    return {p.probe: p for p in eval_result.probes}  # type: ignore[attr-defined]


def test_all_probes_correct(eval_result: object) -> None:
    assert eval_result.all_correct is True  # type: ignore[attr-defined]


def test_probe_matrix_complete(eval_result: object) -> None:
    probes = _probes(eval_result)
    for name in (
        "zero_added_deps",
        "import_socket_silence",
        "cold_import_cost",
        "wheel_contents",
        "reversibility_wire_contract",
    ):
        assert name in probes, f"missing probe {name}"
        assert probes[name].correct is True, name  # type: ignore[attr-defined]


def test_zero_added_third_party_modules(eval_result: object) -> None:
    # Top-level site-packages delta after importing declared deps must be empty.
    assert eval_result.added_third_party_modules == []  # type: ignore[attr-defined]


def test_import_opens_no_sockets(eval_result: object) -> None:
    # Offline-capable posture: import never dials out.
    assert eval_result.socket_connect_attempts == 0  # type: ignore[attr-defined]


def test_cold_import_bounded(eval_result: object) -> None:
    assert eval_result.sdk_incremental_import_ms < 800.0  # type: ignore[attr-defined]
    assert eval_result.declared_deps_import_ms > 0.0  # type: ignore[attr-defined]


def test_wire_contract_discoverable(eval_result: object) -> None:
    assert eval_result.tools_checked >= 1  # type: ignore[attr-defined]
    assert eval_result.wire_fields_missing == 0  # type: ignore[attr-defined]


def test_wheel_contents_zero_foreign(eval_result: object) -> None:
    assert eval_result.wheel_built is True  # type: ignore[attr-defined]
    assert eval_result.wheel_entries > 0  # type: ignore[attr-defined]
    assert eval_result.wheel_foreign_entries == 0  # type: ignore[attr-defined]

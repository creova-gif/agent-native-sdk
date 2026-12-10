"""MOAT-C1 audit-integrity eval — measured tamper detection for the export
checksum manifest plus durable-store restart persistence. Detection is
verified against adversarial artifacts, never assumed."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import run_audit_integrity_eval


@pytest.fixture(scope="module")
def eval_result() -> object:
    return run_audit_integrity_eval()


def _scenarios(eval_result: object) -> dict[str, object]:
    return {s.scenario_id: s for s in eval_result.scenarios}  # type: ignore[attr-defined]


def test_all_scenarios_correct(eval_result: object) -> None:
    assert eval_result.all_correct is True  # type: ignore[attr-defined]
    assert eval_result.detection_rate == 1.0  # type: ignore[attr-defined]
    assert eval_result.false_accepts == 0  # type: ignore[attr-defined]
    assert eval_result.false_rejects == 0  # type: ignore[attr-defined]


def test_all_tamper_variants_detected(eval_result: object) -> None:
    scenarios = _scenarios(eval_result)
    for sid in (
        "byte_flip",
        "truncated",
        "reordered",
        "forged_entry",
        "manifest_count_tamper",
        "manifest_entry_tamper",
        "manifest_field_stripped",
        "stale_pairing",
    ):
        s = scenarios[sid]
        assert s.expect_detected is True  # type: ignore[attr-defined]
        assert s.detected is True, f"{sid} slipped through: {s.errors}"  # type: ignore[attr-defined]
        assert s.errors, f"{sid} detected without an error message"  # type: ignore[attr-defined]


def test_clean_export_and_restart_not_flagged(eval_result: object) -> None:
    scenarios = _scenarios(eval_result)
    assert scenarios["clean_export"].correct is True  # type: ignore[attr-defined]
    assert scenarios["restart_persistence"].correct is True  # type: ignore[attr-defined]
    assert eval_result.restart_persistence is True  # type: ignore[attr-defined]


def test_scenario_matrix_coverage(eval_result: object) -> None:
    assert len(eval_result.scenarios) == 10  # type: ignore[attr-defined]
    assert eval_result.tampered_total == 8  # type: ignore[attr-defined]
    assert eval_result.detected_total == 8  # type: ignore[attr-defined]


def test_tamper_errors_are_specific(eval_result: object) -> None:
    scenarios = _scenarios(eval_result)
    assert any("sha256" in e for e in scenarios["byte_flip"].errors)  # type: ignore[attr-defined]
    assert any("count mismatch" in e for e in scenarios["truncated"].errors)  # type: ignore[attr-defined]
    assert any("chain_sha256" in e for e in scenarios["reordered"].errors)  # type: ignore[attr-defined]

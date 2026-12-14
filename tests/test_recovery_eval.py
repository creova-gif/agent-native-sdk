"""Recovery-turn eval tests — MOAT-P2 evidence.

Pins the contract-vs-generic A/B measurement: turn counts are honest
(currently parity), the deltas are recovery completion and dedup/duplicate
semantics on semantic conflict paths.
"""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import RecoveryScenarioResult, RecoveryTurnEvalResult, run_recovery_turn_eval


@pytest.fixture(scope="module")
def eval_result() -> RecoveryTurnEvalResult:
    return run_recovery_turn_eval()


def _scenario(result: RecoveryTurnEvalResult, scenario_id: str) -> RecoveryScenarioResult:
    return next(s for s in result.scenarios if s.scenario_id == scenario_id)


def test_contract_recovers_all_scenarios(eval_result: RecoveryTurnEvalResult) -> None:
    assert eval_result.contract_all_recovered is True
    assert all(s.contract_recovered for s in eval_result.scenarios)


def test_generic_fails_schema_enum_recovery(eval_result: RecoveryTurnEvalResult) -> None:
    s = _scenario(eval_result, "schema_enum_miss")
    assert s.rejection_code == "SCHEMA_VALIDATION_FAILED"
    assert s.contract_recovered is True
    assert s.generic_recovered is False
    assert s.generic_writes == 0


def test_generic_intent_violation_on_in_flight_conflict(eval_result: RecoveryTurnEvalResult) -> None:
    s = _scenario(eval_result, "in_flight_conflict")
    assert s.rejection_code == "IDEMPOTENCY_KEY_IN_FLIGHT"
    assert s.contract_preserved_intent is True
    assert s.generic_preserved_intent is False
    assert eval_result.generic_intent_violations >= 1


def test_payload_mismatch_dedup_semantics(eval_result: RecoveryTurnEvalResult) -> None:
    s = _scenario(eval_result, "payload_mismatch")
    assert s.rejection_code == "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"
    assert s.contract_writes == 1
    assert s.generic_writes == 2


def test_terminal_conflict_recovered_by_both_arms(eval_result: RecoveryTurnEvalResult) -> None:
    s = _scenario(eval_result, "rolled_back_key")
    assert s.rejection_code == "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK"
    assert s.contract_recovered and s.generic_recovered


def test_eval_is_deterministic() -> None:
    first = run_recovery_turn_eval()
    second = run_recovery_turn_eval()
    assert first.contract_total_requests == second.contract_total_requests
    assert first.generic_total_requests == second.generic_total_requests
    assert first.contract_total_writes == second.contract_total_writes
    assert first.generic_total_writes == second.generic_total_writes
    assert [s.rejection_code for s in first.scenarios] == [
        s.rejection_code for s in second.scenarios
    ]

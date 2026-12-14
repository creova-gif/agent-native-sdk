"""Dry-run approval consume contention eval — the require_dry_run
safety gate hinges on approval consumption being atomic. N pods racing
a single approval must yield exactly one consumer; N pods racing the
gate on distinct keys must yield exactly one RESERVED; a losing
same-key reservation must refund the approval, never burn it."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import (
    ApprovalContentionBackendResult,
    ApprovalContentionEvalResult,
    run_approval_contention_eval,
)


@pytest.fixture(scope="module")
def eval_result() -> ApprovalContentionEvalResult:
    return run_approval_contention_eval()


def _backends(eval_result: ApprovalContentionEvalResult) -> dict[str, ApprovalContentionBackendResult]:
    return {b.backend: b for b in eval_result.backends}


def test_all_backends_correct(eval_result: ApprovalContentionEvalResult) -> None:
    assert eval_result.all_correct is True


def test_at_least_two_backends_exercised(eval_result: ApprovalContentionEvalResult) -> None:
    assert eval_result.backends_exercised >= 2


def test_exactly_one_consume_winner_per_backend(eval_result: ApprovalContentionEvalResult) -> None:
    for b in eval_result.backends:
        assert b.consume_winners == 1
        assert b.consume_misses == 7
        assert b.consume_unexpected == []


def test_gate_admits_exactly_one(eval_result: ApprovalContentionEvalResult) -> None:
    for b in eval_result.backends:
        assert b.gate_reserved == 1
        assert b.gate_missing == 7
        assert b.gate_unexpected == []


def test_same_key_blocks_losers(eval_result: ApprovalContentionEvalResult) -> None:
    for b in eval_result.backends:
        assert b.same_key_reserved == 1
        assert b.same_key_blocked == 7
        assert b.same_key_unexpected == []


def test_no_burned_approvals(eval_result: ApprovalContentionEvalResult) -> None:
    for b in eval_result.backends:
        assert b.burned_approval is False


def test_sqlite_multi_conn_backend(eval_result: ApprovalContentionEvalResult) -> None:
    b = _backends(eval_result)["sqlite_file_multi"]
    assert b.correct is True

"""Expired-lease reclaim eval — exercises the conditional-upsert
reclaim arm added in ADR-008. N pods racing an expired IN_FLIGHT row
must yield exactly one new lease; the stale lease must be fenced out
of commit; the winner's commit yields a single record_seq with
all-REPLAY retries afterwards."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import LeaseReclaimBackendResult, LeaseReclaimEvalResult, run_lease_reclaim_eval


@pytest.fixture(scope="module")
def eval_result() -> LeaseReclaimEvalResult:
    return run_lease_reclaim_eval()


def _backends(eval_result: LeaseReclaimEvalResult) -> dict[str, LeaseReclaimBackendResult]:
    return {b.backend: b for b in eval_result.backends}


def test_all_backends_correct(eval_result: LeaseReclaimEvalResult) -> None:
    assert eval_result.all_correct is True


def test_at_least_two_backends_exercised(eval_result: LeaseReclaimEvalResult) -> None:
    assert eval_result.backends_exercised >= 2


def test_exactly_one_reclaim_winner(eval_result: LeaseReclaimEvalResult) -> None:
    for b in eval_result.backends:
        assert b.reclaim_winners == 1
        assert b.reclaim_conflicts == 7
        assert b.unexpected == []


def test_stale_lease_commit_fenced(eval_result: LeaseReclaimEvalResult) -> None:
    for b in eval_result.backends:
        assert b.stale_commit_rejected is True
        assert b.winner_committed is True


def test_single_committed_seq_and_replay(eval_result: LeaseReclaimEvalResult) -> None:
    for b in eval_result.backends:
        assert len(b.committed_seqs) == 1
        assert b.replay_states == 8


def test_sqlite_multi_conn_backend(eval_result: LeaseReclaimEvalResult) -> None:
    b = _backends(eval_result)["sqlite_file_multi"]
    assert b.correct is True

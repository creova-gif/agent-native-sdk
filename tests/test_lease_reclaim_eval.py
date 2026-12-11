"""Expired-lease reclaim eval — exercises the conditional-upsert
reclaim arm added in ADR-008. N pods racing an expired IN_FLIGHT row
must yield exactly one new lease; the stale lease must be fenced out
of commit; the winner's commit yields a single record_seq with
all-REPLAY retries afterwards."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import run_lease_reclaim_eval


@pytest.fixture(scope="module")
def eval_result() -> object:
    return run_lease_reclaim_eval()


def _backends(eval_result: object) -> dict[str, object]:
    return {b.backend: b for b in eval_result.backends}  # type: ignore[attr-defined]


def test_all_backends_correct(eval_result: object) -> None:
    assert eval_result.all_correct is True  # type: ignore[attr-defined]


def test_at_least_two_backends_exercised(eval_result: object) -> None:
    assert eval_result.backends_exercised >= 2  # type: ignore[attr-defined]


def test_exactly_one_reclaim_winner(eval_result: object) -> None:
    for b in eval_result.backends:  # type: ignore[attr-defined]
        assert b.reclaim_winners == 1  # type: ignore[attr-defined]
        assert b.reclaim_conflicts == 7  # type: ignore[attr-defined]
        assert b.unexpected == []  # type: ignore[attr-defined]


def test_stale_lease_commit_fenced(eval_result: object) -> None:
    for b in eval_result.backends:  # type: ignore[attr-defined]
        assert b.stale_commit_rejected is True  # type: ignore[attr-defined]
        assert b.winner_committed is True  # type: ignore[attr-defined]


def test_single_committed_seq_and_replay(eval_result: object) -> None:
    for b in eval_result.backends:  # type: ignore[attr-defined]
        assert len(b.committed_seqs) == 1  # type: ignore[attr-defined]
        assert b.replay_states == 8  # type: ignore[attr-defined]


def test_sqlite_multi_conn_backend(eval_result: object) -> None:
    b = _backends(eval_result)["sqlite_file_multi"]
    assert b.correct is True  # type: ignore[attr-defined]

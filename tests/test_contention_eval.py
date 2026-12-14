"""MOAT-G1 multi-pod contention lane — N independent store instances
(pods) racing one (org, idempotency_key) must yield exactly-once:
one RESERVED winner, N-1 CONFLICT_IN_FLIGHT, one committed record_seq,
and REPLAY on every repeat reserve. This eval caught the Postgres
blind-upsert race (conditional ON CONFLICT DO UPDATE reclaim)."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import ContentionBackendResult, ContentionEvalResult, run_contention_eval


@pytest.fixture(scope="module")
def eval_result() -> ContentionEvalResult:
    return run_contention_eval()


def _backends(eval_result: ContentionEvalResult) -> dict[str, ContentionBackendResult]:
    return {b.backend: b for b in eval_result.backends}


def test_all_backends_correct(eval_result: ContentionEvalResult) -> None:
    assert eval_result.all_correct is True


def test_at_least_two_backends_exercised(eval_result: ContentionEvalResult) -> None:
    assert eval_result.backends_exercised >= 2


def test_inmemory_exactly_once(eval_result: ContentionEvalResult) -> None:
    b = _backends(eval_result)["inmemory_shared"]
    assert b.reserved_winners == 1
    assert b.conflict_in_flight == 7
    assert b.replay_states == 8
    assert b.unexpected == []


def test_sqlite_multi_conn_exactly_once(eval_result: ContentionEvalResult) -> None:
    b = _backends(eval_result)["sqlite_file_multi"]
    assert b.reserved_winners == 1
    assert b.conflict_in_flight == 7
    assert len(b.committed_seqs) == 1


def test_single_committed_seq_per_backend(eval_result: ContentionEvalResult) -> None:
    for b in eval_result.backends:
        assert len(b.committed_seqs) == 1
        assert b.commits_total == 1

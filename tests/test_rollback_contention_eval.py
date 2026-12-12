"""Rollback-claim contention eval — the compensating-execution promise
rests on claim_batch fencing: two rollback coordinators must never
both act on the same committed record. Phase A races N pods claiming
one record; Phase B races release_rollback_claims against fresh claims
(a released claim must never delete a claim taken after it began)."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import run_rollback_contention_eval


@pytest.fixture(scope="module")
def eval_result() -> object:
    return run_rollback_contention_eval()


def _backends(eval_result: object) -> dict[str, object]:
    return {b.backend: b for b in eval_result.backends}  # type: ignore[attr-defined]


def test_all_backends_correct(eval_result: object) -> None:
    assert eval_result.all_correct is True  # type: ignore[attr-defined]


def test_at_least_two_backends_exercised(eval_result: object) -> None:
    assert eval_result.backends_exercised >= 2  # type: ignore[attr-defined]


def test_exactly_one_claim_winner(eval_result: object) -> None:
    for b in eval_result.backends:  # type: ignore[attr-defined]
        assert b.claim_winners == 1  # type: ignore[attr-defined]
        assert b.claim_losers == 7  # type: ignore[attr-defined]
        assert b.unexpected == []  # type: ignore[attr-defined]


def test_exactly_one_finalize(eval_result: object) -> None:
    for b in eval_result.backends:  # type: ignore[attr-defined]
        assert b.finalize_winners == 1  # type: ignore[attr-defined]


def test_no_lost_claims_under_release_race(eval_result: object) -> None:
    for b in eval_result.backends:  # type: ignore[attr-defined]
        assert b.lost_claims == 0  # type: ignore[attr-defined]
        assert b.release_iterations >= 20  # type: ignore[attr-defined]


def test_sqlite_multi_conn_backend(eval_result: object) -> None:
    b = _backends(eval_result)["sqlite_file_multi"]
    assert b.correct is True  # type: ignore[attr-defined]

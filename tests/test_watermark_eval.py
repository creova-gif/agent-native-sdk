"""record_seq watermark paging eval — the audit export consumer must never
emit IN_FLIGHT reservations, must recover commits landing below the
advanced watermark mid-export (pending-seq rescan), and must cover every
committed record in a quiesced sweep. raw_watermark_lost documents the
store-level protocol limitation honestly."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import WatermarkEvalResult, run_watermark_eval


@pytest.fixture(scope="module")
def eval_result() -> WatermarkEvalResult:
    return run_watermark_eval()


def test_all_backends_correct(eval_result: WatermarkEvalResult) -> None:
    assert eval_result.all_correct is True


def test_at_least_two_backends(eval_result: WatermarkEvalResult) -> None:
    assert eval_result.backends_exercised >= 2


def test_no_inflight_exported(eval_result: WatermarkEvalResult) -> None:
    for b in eval_result.backends:
        assert b.export_inflight_emitted == 0
        assert b.inflight_rows_seen == 1


def test_quiesced_sweep_complete(eval_result: WatermarkEvalResult) -> None:
    for b in eval_result.backends:
        assert b.quiesced_complete is True
        assert b.concurrent_commits == 48


def test_raw_watermark_limitation_measured(eval_result: WatermarkEvalResult) -> None:
    # Store-level pages do not re-emit below-watermark commits — a
    # documented protocol property, not a pass/fail gate.
    for b in eval_result.backends:
        assert b.raw_watermark_lost == 1

"""MOAT-P3 heal-signal detection eval — precision/recall of self_healed_count
against scripted ground truth, plus unit pins for the correlation semantics
(transaction id precedence, W3C trace_id fallback, no phantom heals)."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import run_heal_detection_eval
from agent_native_sdk.telemetry import AgentTelemetry


@pytest.fixture(scope="module")
def eval_result() -> object:
    return run_heal_detection_eval()


def test_all_scenarios_match_ground_truth(eval_result: object) -> None:
    assert eval_result.all_correct is True  # type: ignore[attr-defined]
    assert eval_result.precision == 1.0  # type: ignore[attr-defined]
    assert eval_result.recall == 1.0  # type: ignore[attr-defined]
    assert eval_result.false_positives == 0  # type: ignore[attr-defined]
    assert eval_result.false_negatives == 0  # type: ignore[attr-defined]


def test_true_positive_scenarios_detected(eval_result: object) -> None:
    scenarios = {s.scenario_id: s for s in eval_result.scenarios}  # type: ignore[attr-defined]
    for sid in ("same_tx_retry", "same_trace_retry", "dry_run_then_live", "no_double_count"):
        assert scenarios[sid].expected_heals == 1
        assert scenarios[sid].observed_heals == 1


def test_no_phantom_heal_scenarios(eval_result: object) -> None:
    scenarios = {s.scenario_id: s for s in eval_result.scenarios}  # type: ignore[attr-defined]
    for sid in (
        "cross_trace_no_tx",
        "untagged_no_tx",
        "clean_2xx_only",
        "unretried_4xx",
        "cross_action",
        "cross_org",
    ):
        assert scenarios[sid].expected_heals == 0
        assert scenarios[sid].observed_heals == 0


def test_scenario_matrix_coverage(eval_result: object) -> None:
    assert len(eval_result.scenarios) == 10  # type: ignore[attr-defined]
    assert eval_result.expected_total == 4  # type: ignore[attr-defined]
    assert eval_result.observed_total == 4  # type: ignore[attr-defined]


class TestCorrelationSemantics:
    """Unit pins for corr_key: tx id wins; absent tx falls back to trace_id."""

    def _telemetry(self) -> AgentTelemetry:
        return AgentTelemetry()

    def _err(self, t: AgentTelemetry, *, org: str = "o", tx: str | None = None, trace: str) -> None:
        t.record_action(
            trace_id=trace,
            org_id=org,
            transaction_id=tx,
            action_name="a",
            status_code=422,
            error_code="SCHEMA_VALIDATION_FAILED",
            is_agent_error=True,
        )

    def _ok(self, t: AgentTelemetry, *, org: str = "o", tx: str | None = None, trace: str) -> None:
        t.record_action(
            trace_id=trace,
            org_id=org,
            transaction_id=tx,
            action_name="a",
            status_code=200,
        )

    def test_transaction_id_correlates_across_traces(self) -> None:
        t = self._telemetry()
        self._err(t, tx="tx1", trace="a" * 32)
        self._ok(t, tx="tx1", trace="b" * 32)
        assert t.get_diagnostics("o").self_healed_count == 1

    def test_trace_id_correlates_when_no_transaction(self) -> None:
        t = self._telemetry()
        self._err(t, trace="a" * 32)
        self._ok(t, trace="a" * 32)
        assert t.get_diagnostics("o").self_healed_count == 1

    def test_different_traces_do_not_heal(self) -> None:
        t = self._telemetry()
        self._err(t, trace="a" * 32)
        self._ok(t, trace="b" * 32)
        assert t.get_diagnostics("o").self_healed_count == 0

    def test_different_transactions_do_not_heal(self) -> None:
        t = self._telemetry()
        self._err(t, tx="tx1", trace="a" * 32)
        self._ok(t, tx="tx2", trace="a" * 32)
        assert t.get_diagnostics("o").self_healed_count == 0

    def test_heal_consumed_once(self) -> None:
        t = self._telemetry()
        self._err(t, tx="tx1", trace="a" * 32)
        self._ok(t, tx="tx1", trace="a" * 32)
        self._ok(t, tx="tx1", trace="a" * 32)
        assert t.get_diagnostics("o").self_healed_count == 1

    def test_non_agent_4xx_does_not_open_correlation(self) -> None:
        t = self._telemetry()
        t.record_action(
            trace_id="a" * 32,
            org_id="o",
            transaction_id="tx1",
            action_name="a",
            status_code=404,
            error_code=None,
            is_agent_error=False,
        )
        self._ok(t, tx="tx1", trace="a" * 32)
        assert t.get_diagnostics("o").self_healed_count == 0

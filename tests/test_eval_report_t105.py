"""T10.5 — EvalReportCard: quantized scores, CIs, INCOMPLETE on crash, HTML artifact."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from agent_native_sdk.eval_report import (
    EVAL_REPORT_SCHEMA_VERSION,
    EvalDimension,
    WorkflowSuite,
    build_report_card,
    incomplete_report_card,
    run_report_card,
    run_safety_scenarios,
)

_FIXED_TS = "2026-12-01T00:00:00+00:00"


def _fake_report(**overrides: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "runtime": "Python 3.12.12",
        "platform": "Darwin arm64",
        "crm_completion_rate": 1.0,
        "raw_rest_completion_rate": 0.7,
        "crm_task_completed": 10,
        "crm_task_total": 10,
        "token_reduction_pct": 73.21,
        "retry_reduction_pct": 64.0,
        "rollback_restored_exact_state": True,
        "gateway_overhead_p50_ms": 1.1,
        "gateway_overhead_p95_ms": 3.2,
        "burst_load": SimpleNamespace(
            error_count=0,
            unique_executions=20,
            throughput_rps=1234.5,
        ),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _dim(card: Any, name: str) -> EvalDimension:
    return next(d for d in card.dimensions if d.name == name)


class TestDeterminism:
    def test_eval_report_card_deterministic_same_tree_same_score(self) -> None:
        card_a = build_report_card(
            _fake_report(), generated_at=_FIXED_TS, sdk_version="0.4.0-test"
        )
        card_b = build_report_card(
            _fake_report(), generated_at=_FIXED_TS, sdk_version="0.4.0-test"
        )
        assert card_a.to_json() == card_b.to_json()
        assert card_a.render_html() == card_b.render_html()

    def test_card_json_is_canonical_and_schema_versioned(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS, sdk_version="x")
        payload = json.loads(card.to_json())
        assert payload["schema_version"] == EVAL_REPORT_SCHEMA_VERSION
        assert payload["generated_at"] == _FIXED_TS
        assert payload["status"] == "PASS"


class TestQuantizedScores:
    def test_task_completion_has_counts_and_wilson_ci(self) -> None:
        card = build_report_card(
            _fake_report(crm_completion_rate=0.9, crm_task_completed=9),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "task_completion")
        assert dim.status == "FAIL"
        assert dim.measured == "9/10"
        assert dim.ci is not None and "wilson95" in dim.ci

    def test_latency_and_rps_are_bucketed_not_raw(self) -> None:
        card = build_report_card(
            _fake_report(gateway_overhead_p95_ms=3.2),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "gateway_overhead").measured == "1-5ms"
        burst = _dim(card, "burst_reliability")
        assert ">=1000 rps" in burst.measured
        # Raw p95/rps values must not leak into the published card.
        assert "3.2" not in card.to_json()
        assert "1234.5" not in card.to_json()

    def test_fail_report_marks_failure_modes(self) -> None:
        card = build_report_card(
            _fake_report(crm_completion_rate=0.5, crm_task_completed=5,
                         rollback_restored_exact_state=False),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert card.status == "FAIL"
        assert card.failure_modes


class TestIncompleteOnCrash:
    def test_run_report_card_emits_incomplete_on_benchmark_crash(self) -> None:
        def boom() -> Any:
            raise RuntimeError("subprocess died")

        card = run_report_card(boom, generated_at=_FIXED_TS)
        assert card.status == "INCOMPLETE"
        dim = _dim(card, "benchmark_execution")
        assert dim.status == "INCOMPLETE"
        assert "RuntimeError" in dim.detail

    def test_incomplete_report_card_direct(self) -> None:
        card = incomplete_report_card(ValueError("x"), generated_at=_FIXED_TS)
        assert card.status == "INCOMPLETE"
        assert card.schema_version == EVAL_REPORT_SCHEMA_VERSION


class TestSafetyScenarios:
    def test_safety_scenarios_all_pass(self) -> None:
        dims = {d.name: d for d in run_safety_scenarios()}
        assert set(dims) == {
            "irreversibility_contract",
            "partial_recovery_contract",
            "external_side_effect_contract",
        }
        for dim in dims.values():
            assert dim.status == "PASS", dim.detail

    def test_card_includes_safety_dimensions(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        names = {d.name for d in card.dimensions}
        assert "irreversibility_contract" in names
        assert "partial_recovery_contract" in names
        assert "external_side_effect_contract" in names


class TestWorkflowProvenance:
    def test_partner_suite_removes_not_run_gap(self) -> None:
        card = build_report_card(
            _fake_report(),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
            workflow_suites=[
                WorkflowSuite(
                    suite_id="partner_crm_blind",
                    provenance="blind",
                    task_count=8,
                    description="Partner-supplied blind workflow set.",
                )
            ],
        )
        assert card.workflow_provenance["partner_crm_blind"] == "blind"
        assert card.workflow_provenance["crm_10_task_reference"] == "sdk_authored"
        assert all(d.status != "NOT_RUN" for d in card.dimensions)

    def test_no_partner_suites_records_not_run_honestly(self) -> None:
        card = build_report_card(
            _fake_report(), generated_at=_FIXED_TS, include_safety_scenarios=False
        )
        dim = _dim(card, "partner_workflow_coverage")
        assert dim.status == "NOT_RUN"
        # NOT_RUN must not drag the verdict down.
        assert card.status == "PASS"


class TestHtmlArtifact:
    def test_html_is_self_contained_and_complete(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        page = card.render_html()
        assert "<!DOCTYPE html>" in page
        assert EVAL_REPORT_SCHEMA_VERSION in page
        assert ">PASS<" in page
        assert "task_completion" in page
        assert "irreversibility_contract" in page
        # Self-contained: no external resources.
        assert "http://" not in page
        assert "https://" not in page
        assert "src=" not in page

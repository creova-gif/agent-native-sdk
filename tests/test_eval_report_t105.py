"""T10.5 — EvalReportCard: quantized scores, CIs, INCOMPLETE on crash, HTML artifact."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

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
        "recovery_contract_requests": 16,
        "recovery_generic_requests": 16,
        "recovery_contract_writes": 7,
        "recovery_generic_writes": 7,
        "recovery_contract_all_recovered": True,
        "recovery_generic_all_recovered": False,
        "recovery_generic_intent_violations": 1,
        "recovery_scenario_total": 6,
        "recovery_contract_recovered": 6,
        "recovery_generic_recovered": 5,
        "recovery_contract_intent_violations": 0,
        "recovery_turn_reduction_pct": 0.0,
        "heal_scenario_total": 10,
        "heal_expected_total": 4,
        "heal_observed_total": 4,
        "heal_false_positives": 0,
        "heal_false_negatives": 0,
        "heal_precision": 1.0,
        "heal_recall": 1.0,
        "heal_all_correct": True,
        "audit_scenario_total": 10,
        "audit_tampered_total": 8,
        "audit_detected_total": 8,
        "audit_false_accepts": 0,
        "audit_false_rejects": 0,
        "audit_detection_rate": 1.0,
        "audit_restart_persistence": True,
        "audit_all_correct": True,
        "redact_surfaces_checked": 13,
        "redact_clean_surfaces": 13,
        "redact_leaks_total": 0,
        "redact_all_clean": True,
        "selfhost_added_modules": 0,
        "selfhost_socket_attempts": 0,
        "selfhost_cold_import_ms": 120.5,
        "selfhost_tools_checked": 1,
        "selfhost_wire_fields_missing": 0,
        "selfhost_wheel_built": True,
        "selfhost_wheel_entries": 28,
        "selfhost_wheel_foreign": 0,
        "selfhost_all_correct": True,
        "contention_backends_exercised": 2,
        "contention_pods_per_backend": 8,
        "contention_winners_total": 2,
        "contention_conflicts_total": 14,
        "contention_unexpected_total": 0,
        "contention_all_correct": True,
        "approval_backends_exercised": 2,
        "approval_pods_per_backend": 8,
        "approval_consume_winners_total": 2,
        "approval_gate_reserved_total": 2,
        "approval_same_key_reserved_total": 2,
        "approval_burned_total": 0,
        "approval_unexpected_total": 0,
        "approval_all_correct": True,
        "reclaim_backends_exercised": 2,
        "reclaim_pods_per_backend": 8,
        "reclaim_winners_total": 2,
        "reclaim_conflicts_total": 14,
        "reclaim_stale_commits_rejected": 2,
        "reclaim_unexpected_total": 0,
        "reclaim_all_correct": True,
        "rollback_backends_exercised": 2,
        "rollback_pods_per_backend": 8,
        "rollback_claim_winners_total": 2,
        "rollback_finalize_winners_total": 2,
        "rollback_lost_claims_total": 0,
        "rollback_unexpected_total": 0,
        "rollback_all_correct": True,
        "watermark_backends_exercised": 2,
        "watermark_raw_lost_total": 2,
        "watermark_inflight_emitted": 0,
        "watermark_quiesced_complete": True,
        "watermark_all_correct": True,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _dim(card: Any, name: str) -> EvalDimension:
    return cast(EvalDimension, next(d for d in card.dimensions if d.name == name))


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


class TestRecoveryDimensions:
    def test_recovery_dimensions_present_and_pass(self) -> None:
        card = build_report_card(
            _fake_report(), generated_at=_FIXED_TS, include_safety_scenarios=False
        )
        names = {d.name for d in card.dimensions}
        assert {
            "recovery_completion",
            "recovery_intent_preservation",
            "recovery_turn_cost",
        } <= names
        for name in ("recovery_completion", "recovery_intent_preservation", "recovery_turn_cost"):
            assert _dim(card, name).status == "PASS"
        completion = _dim(card, "recovery_completion")
        assert completion.measured == "6/6 (generic 5/6)"
        assert completion.ci is not None and "wilson95" in completion.ci

    def test_recovery_completion_fails_when_contract_misses(self) -> None:
        card = build_report_card(
            _fake_report(recovery_contract_recovered=5),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "recovery_completion").status == "FAIL"
        assert card.status == "FAIL"

    def test_intent_preservation_fails_on_contract_violation(self) -> None:
        card = build_report_card(
            _fake_report(recovery_contract_intent_violations=1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "recovery_intent_preservation").status == "FAIL"

    def test_turn_cost_fails_when_contract_is_slower(self) -> None:
        card = build_report_card(
            _fake_report(recovery_contract_requests=20),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "recovery_turn_cost").status == "FAIL"

    def test_recovery_not_run_when_fields_absent(self) -> None:
        report = _fake_report(recovery_scenario_total=0)
        card = build_report_card(
            report, generated_at=_FIXED_TS, include_safety_scenarios=False
        )
        dim = _dim(card, "recovery_turn_eval")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestHealDimensions:
    def test_heal_fidelity_present_and_pass(self) -> None:
        card = build_report_card(
            _fake_report(), generated_at=_FIXED_TS, include_safety_scenarios=False
        )
        dim = _dim(card, "heal_signal_fidelity")
        assert dim.status == "PASS"
        assert "precision=1.00" in dim.measured
        assert "4/4 heals" in dim.measured

    def test_heal_fidelity_fails_on_phantom_heal(self) -> None:
        card = build_report_card(
            _fake_report(heal_false_positives=1, heal_all_correct=False),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "heal_signal_fidelity").status == "FAIL"
        assert card.status == "FAIL"

    def test_heal_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(heal_scenario_total=0),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "heal_signal_fidelity")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestAuditDimensions:
    def test_audit_dim_present_and_pass(self) -> None:
        card = build_report_card(
            _fake_report(), generated_at=_FIXED_TS, include_safety_scenarios=False
        )
        dim = _dim(card, "audit_tamper_detection")
        assert dim.status == "PASS"
        assert "8/8 caught" in dim.measured

    def test_audit_fails_on_missed_tamper(self) -> None:
        card = build_report_card(
            _fake_report(audit_detected_total=7, audit_false_accepts=1,
                         audit_detection_rate=0.875, audit_all_correct=False),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "audit_tamper_detection").status == "FAIL"
        assert card.status == "FAIL"

    def test_audit_fails_on_restart_loss(self) -> None:
        card = build_report_card(
            _fake_report(audit_restart_persistence=False, audit_all_correct=False),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        assert _dim(card, "audit_tamper_detection").status == "FAIL"

    def test_audit_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(audit_scenario_total=0),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "audit_tamper_detection")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestRedactionDimensions:
    def test_redaction_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "secret_redaction_coverage")
        assert dim.status == "PASS"
        assert "13/13" in dim.measured

    def test_redaction_fails_on_leak(self) -> None:
        card = build_report_card(
            _fake_report(
                redact_clean_surfaces=12, redact_leaks_total=1, redact_all_clean=False
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "secret_redaction_coverage")
        assert dim.status == "FAIL"
        assert "1 leaked" in dim.measured

    def test_redaction_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(redact_surfaces_checked=0),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "secret_redaction_coverage")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestSelfHostDimensions:
    def test_selfhost_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "selfhost_posture")
        assert dim.status == "PASS"
        assert "0 added modules" in dim.measured

    def test_selfhost_fails_on_added_deps(self) -> None:
        card = build_report_card(
            _fake_report(
                selfhost_added_modules=1,
                selfhost_all_correct=False,
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "selfhost_posture")
        assert dim.status == "FAIL"
        assert "1 added modules" in dim.measured

    def test_selfhost_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(selfhost_tools_checked=-1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "selfhost_posture")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestContentionDimensions:
    def test_contention_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "multiworker_exactly_once")
        assert dim.status == "PASS"
        assert "2 backends x8 pods" in dim.measured
        assert "2 winners" in dim.measured

    def test_contention_fails_on_extra_winners(self) -> None:
        card = build_report_card(
            _fake_report(
                contention_winners_total=3,
                contention_all_correct=False,
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "multiworker_exactly_once")
        assert dim.status == "FAIL"

    def test_contention_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(contention_backends_exercised=-1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "multiworker_exactly_once")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestApprovalDimensions:
    def test_approval_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "dry_run_approval_atomicity")
        assert dim.status == "PASS"
        assert "2 backends x8 pods" in dim.measured
        assert "2 consume winners" in dim.measured

    def test_approval_fails_on_burned(self) -> None:
        card = build_report_card(
            _fake_report(
                approval_burned_total=1,
                approval_all_correct=False,
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "dry_run_approval_atomicity")
        assert dim.status == "FAIL"

    def test_approval_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(approval_backends_exercised=-1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "dry_run_approval_atomicity")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestReclaimDimensions:
    def test_reclaim_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "expired_lease_reclaim")
        assert dim.status == "PASS"
        assert "2 backends x8 pods" in dim.measured
        assert "2 reclaim winners" in dim.measured

    def test_reclaim_fails_on_stale_commit_accept(self) -> None:
        card = build_report_card(
            _fake_report(
                reclaim_stale_commits_rejected=1,
                reclaim_all_correct=False,
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "expired_lease_reclaim")
        assert dim.status == "FAIL"

    def test_reclaim_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(reclaim_backends_exercised=-1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "expired_lease_reclaim")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestRollbackDimensions:
    def test_rollback_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "rollback_claim_fencing")
        assert dim.status == "PASS"
        assert "2 backends x8 pods" in dim.measured
        assert "2 claim winners" in dim.measured

    def test_rollback_fails_on_lost_claim(self) -> None:
        card = build_report_card(
            _fake_report(
                rollback_lost_claims_total=1,
                rollback_all_correct=False,
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "rollback_claim_fencing")
        assert dim.status == "FAIL"

    def test_rollback_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(rollback_backends_exercised=-1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "rollback_claim_fencing")
        assert dim.status == "NOT_RUN"
        assert card.status == "PASS"


class TestWatermarkDimensions:
    def test_watermark_dim_present_and_pass(self) -> None:
        card = build_report_card(_fake_report(), generated_at=_FIXED_TS)
        dim = _dim(card, "watermark_export_completeness")
        assert dim.status == "PASS"
        assert "inflight_exported=0" in dim.measured

    def test_watermark_fails_on_inflight_leak(self) -> None:
        card = build_report_card(
            _fake_report(
                watermark_inflight_emitted=1,
                watermark_all_correct=False,
            ),
            generated_at=_FIXED_TS,
        )
        dim = _dim(card, "watermark_export_completeness")
        assert dim.status == "FAIL"

    def test_watermark_not_run_when_fields_absent(self) -> None:
        card = build_report_card(
            _fake_report(watermark_backends_exercised=-1),
            generated_at=_FIXED_TS,
            include_safety_scenarios=False,
        )
        dim = _dim(card, "watermark_export_completeness")
        assert dim.status == "NOT_RUN"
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
